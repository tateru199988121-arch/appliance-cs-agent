"""冷氣客服服務協調層（Facade）；核心職責已拆分至 case_store/trace_logger/customer_agent/support_agent/kb_workflow。"""
from contextvars import ContextVar
from dataclasses import replace
from datetime import date
from pathlib import Path
import re
from threading import RLock
import time
from typing import Callable
from uuid import uuid4

from app import agent_tools, customer_agent, kb_workflow, support_agent
from app.ac_llm import AcOfflineLLM
from app.ac_privacy import customer_leaked
from app.case_store import InMemoryStore
from app.service import DEFAULT_AS_OF, REASON_ZH, ROOT, validate_question
from app.trace_logger import UNMASKED_KEYS, TraceLogger
from core import permission, pipeline
from core.ac_triage import Triage, fields_for, triage
from core.pii import mask
from core.ports import LLM
from llm.factory import create_llm
from llm.offline import OfflineLLM
from retrieval.bm25 import BM25Retriever
from retrieval.loader import load_docs

URGENT_MESSAGE = "請停止使用、遠離危險，只有安全可及才斷電，並聯絡客服。"
PRIORITY_ZH = {"urgent": "緊急", "high": "高", "normal": "一般"}
FEE_WORDS = ("免費", "退款", "退費", "賠償", "折讓", "到府")
REASONS = {
    **REASON_ZH,
    "smoke_fire": "出現煙火風險",
    "burnt": "出現燒焦氣味",
    "plug_heat": "電源接點或電線過熱",
    "shock": "疑似觸電風險",
    "breaker": "電力保護跳脫",
    "water_power": "水接近電源",
    "unit_loose": "機體或支架可能鬆脫",
    "refrigerant": "冷媒處理風險",
    "injury": "有人受傷",
}


class AcAssistant:
    URGENT_MESSAGE = URGENT_MESSAGE
    PRIORITY_ZH = PRIORITY_ZH
    FEE_WORDS = FEE_WORDS
    REASONS = REASONS

    def __init__(
        self,
        kb_dir: Path | None = None,
        llm_name: str = "offline",
        as_of: date | None = None,
        llm: LLM | None = None,
        *,
        trace_dir: Path | None = None,
        max_cases: int = 1000,
        max_conversations: int = 1000,
        ttl_seconds: float | None = 86400.0,
        clock: Callable[[], float] = time.monotonic,
        trace_max_bytes: int = 5 * 1024 * 1024,
        trace_backup_count: int = 3,
    ):
        directory = Path(kb_dir) if kb_dir is not None else ROOT / "data" / "kb_ac"
        self.docs = load_docs(directory)
        self._kb_sequence = 0
        self._topics: dict[str, str] = {}
        for path in directory.glob("*.md"):
            header = path.read_text(encoding="utf-8").split("---", 2)[1]
            metadata = dict(line.split(":", 1) for line in header.splitlines() if ":" in line)
            self._topics[path.stem] = metadata.get("topic", "").strip()
        self.as_of = as_of or DEFAULT_AS_OF
        self.llm = llm if llm is not None else create_llm(llm_name)
        if llm is None and llm_name == "offline":
            self.llm = AcOfflineLLM(self.llm)
        self.retriever = BM25Retriever(min_score=0.1)
        self._safe_docs = [replace(d, title=mask(d.title), body=mask(d.body)) for d in self.docs]
        self._public = permission.public_only(permission.active(self._safe_docs, self.as_of))
        self._by_id = {d.doc_id: d for d in self._public}
        self._store = InMemoryStore(
            max_cases=max_cases,
            max_conversations=max_conversations,
            ttl_seconds=ttl_seconds,
            clock=clock,
        )
        self._cases = self._store.cases
        self._conversations = self._store.conversations
        self._conv_locks = self._store.conv_locks
        self._searches = self._self_searches = self._resolved = 0
        self._via = dict.fromkeys(("auto", "find_agent", "unresolved"), 0)
        self._lock = RLock()
        self._trace_dir = Path(trace_dir) if trace_dir is not None else None
        self._trace_logger = TraceLogger(
            self._trace_dir,
            max_bytes=trace_max_bytes,
            backup_count=trace_backup_count,
        )
        self._classification_trace: ContextVar[dict | None] = ContextVar("ac_classification_trace", default=None)

    def _new_id(self) -> str:
        return uuid4().hex

    def _customer_leaked(self, text: str, docs: list) -> bool:
        return customer_leaked(text, docs)

    def _permission_leaked(self, text: str, docs: list) -> bool:
        return permission.leaked(text, docs)

    def _stale_value(self, text: str, docs: list, evidence: list) -> bool:
        return permission.stale_value(text, docs, evidence, self.as_of)

    def triage(self, q: str) -> Triage:
        return self._triage_text(mask(validate_question(q)))

    def _is_offline_llm(self) -> bool:
        return isinstance(self.llm, (AcOfflineLLM, OfflineLLM))

    def _triage_text(self, question: str) -> Triage:
        try:
            classification = self.llm.classify(question)
        except Exception:
            classification = None
        status = self._classification_trace.get()
        if status is not None:
            status["llm_ok"] = classification is not None
        return triage(question, classification)

    def _trace_step(self, name: str, label: str, detail: dict, started: float) -> dict:
        return TraceLogger.make_step(name, label, detail, started)

    def _append_trace(self, case_id: str, step: dict) -> None:
        """在案件鎖內統一清理並寫入，保持記憶體與輪替流水帳的步驟順序。"""
        cleaned = TraceLogger.sanitize_step(step, self.docs, self._customer_leaked)
        case = self._cases[case_id]
        if cleaned["step"] == "card":
            case["steps"] = [row for row in case["steps"] if row["step"] != "card"]
        case["steps"].append(cleaned)
        self._trace_logger.write_line(case_id, cleaned)

    def _customer_text(self, text: str, *, key: str | None = None) -> str:
        if self._customer_leaked(text, self.docs):
            return ""
        return text if key in UNMASKED_KEYS else mask(text)

    def _has_english_words(self, text: str) -> bool:
        doc_ids = {doc.doc_id for doc in self.docs}
        return any(
            re.search(r"[A-Za-z]{3,}", token)
            and not token.startswith("QL-")
            and token not in doc_ids
            for token in re.findall(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", text)
        )

    def _customer_clean(self, value, *, key=None):
        if isinstance(value, str):
            return self._customer_text(value, key=key)
        if isinstance(value, list):
            return [self._customer_clean(item) for item in value]
        if isinstance(value, dict):
            return {self._customer_text(k): self._customer_clean(v, key=k) for k, v in value.items()}
        return value

    def _agent_tools(self, role, public_evidence, terminal, suggest=None):
        return agent_tools.build_agent_tools(self, role, public_evidence, terminal, suggest)

    def _article(self, doc, topics=None):
        if topics is None:
            with self._lock:
                topics = self._topics
        return {
            "doc_id": doc.doc_id,
            "title": mask(doc.title),
            "body": mask(doc.body),
            "topic": mask(topics.get(doc.doc_id, "")),
        }

    def _fields(self, route, values):
        return [
            {"key": f.key, "label": f.label, "optional": f.optional, "value": values.get(f.key, "")}
            for f in fields_for(route.category, route.lane)
        ]

    def _customer_articles(self, question, route):
        with self._lock:
            public, topics = self._public, self._topics
            confidential = list(self.docs)
        articles, scored = [], []
        blocked = 0
        if route.lane == "self":
            hits = pipeline.retrieve_public(mask(question), public, self.retriever, self.llm)
            for hit in hits[:3]:
                article = self._article(hit.doc, topics)
                if not any(self._customer_leaked(value, confidential) for value in article.values()):
                    articles.append(article)
                    scored.append({"doc_id": article["doc_id"], "title": article["title"], "score": round(hit.score, 3)})
                else:
                    blocked += 1
        return articles, scored, blocked

    def _validate_viewed(self, viewed):
        with self._lock:
            by_id = self._by_id
        if not isinstance(viewed, list) or any(not isinstance(i, str) or i not in by_id for i in viewed):
            raise ValueError("看過的文章必須是公開有效文章清單")

    # 顧客端公開介面
    def customer_chat(self, conversation_id: str | None, message: str, values: dict | None = None) -> dict:
        return customer_agent.customer_chat(self, conversation_id, message, values)

    def customer_search(self, q: str) -> dict:
        return customer_agent.customer_search(self, q)

    def customer_create_case(
        self, q: str, viewed: list[str], values: dict, via: str, conversation_id: str | None = None
    ) -> dict:
        return customer_agent.customer_create_case(self, q, viewed, values, via, conversation_id)

    def customer_resolved(self, q: str, viewed: list[str]) -> dict:
        return customer_agent.customer_resolved(self, q, viewed)

    def customer_status(self, case_id: str) -> dict:
        return customer_agent.customer_status(self, case_id)

    def customer_supplement(self, case_id: str, values: dict) -> dict:
        return customer_agent.customer_supplement(self, case_id, values)

    # 客服端公開介面
    def agent_cases(self) -> list[dict]:
        return support_agent.agent_cases(self)

    def agent_case(self, case_id: str) -> dict:
        return support_agent.agent_case(self, case_id)

    def _guard_reply(self, draft, public, confidential, *, urgent: bool = False) -> dict:
        return support_agent.guard_reply(self, draft, public, confidential, urgent=urgent)

    def agent_run(self, case_id: str, policy: str = "model") -> dict:
        return support_agent.agent_run(self, case_id, policy=policy)

    def agent_card(self, case_id: str) -> dict:
        return support_agent.agent_card(self, case_id)

    def agent_reply(self, case_id: str, text: str) -> dict:
        return support_agent.agent_reply(self, case_id, text)

    def agent_ask(self, case_id: str, keys: list[str], note: str = "") -> dict:
        return support_agent.agent_ask(self, case_id, keys, note)

    def agent_followup(self, case_id: str) -> dict:
        return support_agent.agent_followup(self, case_id)

    def agent_efficiency(self) -> dict:
        return support_agent.agent_efficiency(self)

    def agent_trace(self, case_id: str) -> dict:
        return support_agent.agent_trace(self, case_id)

    # 結案知識文章工作流
    def agent_kb_draft(self, case_id: str) -> dict:
        return kb_workflow.kb_draft(self, case_id)

    def agent_kb_publish(self, case_id: str, title: str, body: str) -> dict:
        return kb_workflow.kb_publish(self, case_id, title, body)

    def agent_kb_reject(self, case_id: str) -> dict:
        return kb_workflow.kb_reject(self, case_id)

    def metrics(self) -> dict:
        with self._lock:
            cases = [c for _, c in self._store.all_cases()]
            return {
                "searches": self._searches,
                "resolved": self._resolved,
                "cases": len(cases),
                "urgent_cases": sum(c["route"].priority == "urgent" for c in cases),
                "via": dict(self._via),
                "self_resolve_rate": self._resolved / self._self_searches if self._self_searches else None,
            }
