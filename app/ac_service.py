"""冷氣客服服務；案件與統計只保存在本機記憶體。"""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import replace
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import re
from threading import RLock
import time
from types import SimpleNamespace
from uuid import uuid4

from app.ac_llm import AcOfflineLLM
from app.ac_privacy import customer_leaked
from app.service import CATEGORY_ZH, DEFAULT_AS_OF, REASON_ZH, ROOT, validate_question
from core import agent_loop, permission, pipeline, warranty
from core.ac_triage import Triage, fields_for, prefill, triage
from core.case_card import validate_card
from core.models import Doc, Draft
from core.pii import mask
from core.ports import LLM
from llm.factory import create_llm
from llm.offline import OfflineLLM
from retrieval.bm25 import BM25Retriever
from retrieval.loader import load_docs

URGENT_MESSAGE = "請停止使用、遠離危險，只有安全可及才斷電，並聯絡客服。"
PRIORITY_ZH = {"urgent": "緊急", "high": "高", "normal": "一般"}
FEE_WORDS = ("免費", "退款", "退費", "賠償", "折讓", "到府")
UNMASKED_KEYS = frozenset({"conversation_id", "case_id"})
REASONS = {**REASON_ZH, "smoke_fire": "出現煙火風險", "burnt": "出現燒焦氣味",
           "plug_heat": "電源接點或電線過熱", "shock": "疑似觸電風險", "breaker": "電力保護跳脫",
           "water_power": "水接近電源", "unit_loose": "機體或支架可能鬆脫", "refrigerant": "冷媒處理風險",
           "injury": "有人受傷"}


class AcAssistant:
    def __init__(self, kb_dir: Path | None = None, llm_name: str = "offline",
                 as_of: date | None = None, llm: LLM | None = None, *,
                 trace_dir: Path | None = None):
        directory = Path(kb_dir) if kb_dir is not None else ROOT / "data" / "kb_ac"
        self.docs = load_docs(directory)
        self._kb_sequence = 0
        self._topics = {}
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
        self._cases = {}
        self._conversations = {}
        self._searches = self._self_searches = self._resolved = 0
        self._via = dict.fromkeys(("auto", "find_agent", "unresolved"), 0)
        self._lock = RLock()
        self._trace_dir = Path(trace_dir) if trace_dir is not None else None
        self._classification_trace = ContextVar("ac_classification_trace", default=None)

    def triage(self, q: str) -> Triage:
        return self._triage_text(mask(validate_question(q)))

    def _is_offline_llm(self):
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

    def _trace_step(self, name, label, detail, started):
        return {"step": name, "label_zh": label, "detail": detail,
                "ms": max(0, round((time.perf_counter() - started) * 1000))}

    def _append_trace(self, case_id, step):
        """在案件鎖內統一清理並寫入，保持記憶體與流水帳的步驟順序。"""
        confidential = [replace(doc, doc_id="", title=mask(doc.title), body=mask(doc.body))
                        for doc in self.docs]

        def clean(value, key=None):
            if isinstance(value, str):
                if key not in UNMASKED_KEYS:
                    value = mask(value)
                return "" if customer_leaked(value, confidential) else value
            if isinstance(value, list):
                return [clean(item) for item in value]
            if isinstance(value, dict):
                return {key: clean(item, key=key) for key, item in value.items()}
            return value

        step = clean(step)
        case = self._cases[case_id]
        if step["step"] == "card":
            case["steps"] = [row for row in case["steps"] if row["step"] != "card"]
        case["steps"].append(step)
        if self._trace_dir is not None:
            self._trace_dir.mkdir(parents=True, exist_ok=True)
            with (self._trace_dir / "trace.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"case_id": case_id, **step}, ensure_ascii=False) + "\n")

    def agent_trace(self, case_id: str) -> dict:
        with self._lock:
            case = self._cases[case_id]
            trace = {"case_id": case_id, "steps": deepcopy(case["steps"])}
            if "last_run" in case:
                trace["last_run"] = dict(case["last_run"])
            return trace

    def _customer_text(self, text, *, key=None):
        if customer_leaked(text, self.docs):
            return ""
        return text if key in UNMASKED_KEYS else mask(text)

    def _has_english_words(self, text):
        doc_ids = {doc.doc_id for doc in self.docs}
        return any(re.search(r"[A-Za-z]{3,}", token) and
                   not token.startswith("QL-") and token not in doc_ids
                   for token in re.findall(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", text))

    def _customer_clean(self, value, *, key=None):
        if isinstance(value, str):
            return self._customer_text(value, key=key)
        if isinstance(value, list):
            return [self._customer_clean(item) for item in value]
        if isinstance(value, dict):
            return {self._customer_text(key): self._customer_clean(item, key=key)
                    for key, item in value.items()}
        return value

    def _agent_tools(self, role, public_evidence, terminal, suggest=None):
        def tool(name, properties, execute, terminal=False):
            return {"name": name, "parameters": {
                "type": "object", "properties": properties,
                "required": list(properties), "additionalProperties": False},
                "execute": execute, "terminal": terminal}

        query_schema = {"query": {"type": "string", "minLength": 1, "maxLength": 300}}
        keys_schema = {"keys": {"type": "array", "items": {"type": "string"}}}
        citations_schema = {"type": "array", "items": {"type": "string"}}

        def search(args, kind, limit):
            if role == "customer" and customer_leaked(args["query"], self.docs):
                raise ValueError("參數不正確")
            active = permission.active(self._safe_docs, self.as_of)
            pool = (permission.public_only(active) if kind == "public" else
                    [d for d in active if d.visibility == "internal" and d.type == kind])
            docs = [replace(hit.doc, title=mask(hit.doc.title), body=mask(hit.doc.body))
                    for hit in self.retriever.search(mask(args["query"]), pool, k=limit)]
            if kind == "public":
                docs = [d for d in docs if not any(customer_leaked(value, self.docs)
                        for value in (d.doc_id, d.title, d.body))]
                public_evidence.update({d.doc_id: d for d in docs})
            return [{"doc_id": d.doc_id, "title": d.title, "body": d.body} for d in docs]

        def check_warranty(args):
            result = warranty.check(args["purchase_date"], self.as_of)
            if "doc_id" in result:
                doc = next((d for d in permission.public_only(permission.active(self._safe_docs, self.as_of))
                            if d.doc_id == result["doc_id"]), None)
                if doc is not None:
                    public_evidence[doc.doc_id] = replace(doc, title=mask(doc.title), body=mask(doc.body))
            return result

        tools = [tool("search_public", query_schema, lambda args: search(args, "public", 3)),
                 tool("check_warranty", {"purchase_date": {"type": "string"}}, check_warranty)]
        if role == "customer":
            tools.extend([
                tool("ask_customer", keys_schema, lambda args: terminal("ask_customer", args), True),
                tool("answer", {"text": {"type": "string"}, "citations": citations_schema},
                     lambda args: terminal("answer", args), True),
                tool("handoff", {"reason": {"type": "string"}},
                     lambda args: terminal("handoff", args), True)])
        elif role == "agent":
            tools.extend([
                tool("search_internal", query_schema, lambda args: search(args, "internal", 3)),
                tool("search_tickets", query_schema, lambda args: search(args, "ticket", 2)),
                tool("suggest_ask", keys_schema, suggest),
                tool("finish", {"reply": {"type": "string"}, "citations": citations_schema},
                     lambda args: terminal("finish", args), True)])
        else:
            raise ValueError("不支援的角色")
        return tools

    def customer_chat(self, conversation_id: str | None, message: str, values: dict | None = None) -> dict:
        message = mask(validate_question(message))
        with self._lock:
            if conversation_id is None:
                conversation = {"messages": [], "values": {}, "asked": [], "asked_keys": [],
                                "ask_count": 0, "route": None, "public": {}, "steps": [],
                                "warranty": None}
                conversation_id = uuid4().hex
            else:
                conversation = self._conversations[conversation_id]
            if (len(conversation["messages"]) >= 6 or (values is not None and
                    (not isinstance(values, dict) or any(
                        key not in conversation["asked"] or not isinstance(value, str) or len(value) > 500
                        for key, value in values.items())))):
                raise ValueError("對話最多六輪，補充值須為上一輪詢問欄位且至多 500 字")
            self._conversations[conversation_id] = conversation
            conversation["messages"].append(message)
            conversation["values"].update({k: mask(v) for k, v in (values or {}).items()})
            question = "\n".join(conversation["messages"] + list(conversation["values"].values()))
            started = time.perf_counter()
            route = self._triage_text(question)
            previous = conversation["route"]
            ranks = {"normal": 0, "high": 1, "urgent": 2}
            if previous is not None and ranks[previous.priority] > ranks[route.priority]:
                route = previous
            elif previous is not None:
                route = replace(route, reasons=tuple(dict.fromkeys(previous.reasons + route.reasons)))
            conversation["route"] = route
            conversation["steps"].append(self._trace_step("gate", "安全閘門", {
                "lane": route.lane, "priority_zh": PRIORITY_ZH[route.priority],
                "category_zh": CATEGORY_ZH[route.category],
                "reasons_zh": [REASONS.get(reason, "需要客服確認") for reason in route.reasons]}, started))
            known = prefill(question)
            known.update(conversation["values"])
            fields = self._fields(route, known)
            conversation["asked"] = []
            result = {"conversation_id": conversation_id, "type": "handoff", "text": "",
                      "articles": [], "fields": fields, "safety_message": None}
            if route.lane == "urgent":
                result.update(text=URGENT_MESSAGE, safety_message=URGENT_MESSAGE)
            elif route.lane == "direct":
                result["text"] = "這個問題需要客服協助確認。"
            elif route.lane == "out_of_scope":
                result.update(type="answer", text="這裡提供冷氣的協助，其他家電請洽原品牌客服。", fields=[])
            else:
                state = {"messages": self._customer_clean(conversation["messages"]),
                         "fields": self._customer_clean({f["key"]: f["value"] for f in fields}),
                         "category_zh": CATEGORY_ZH[route.category], "observations": [],
                         "asked_keys": list(conversation["asked_keys"])}
                answer_reason = ""
                followup_limited = False

                def terminal(name, args):
                    nonlocal answer_reason, followup_limited
                    if name == "ask_customer":
                        if conversation["ask_count"] >= 2:
                            followup_limited = True
                            raise agent_loop.ToolRejected("已追問兩次，不再追問")
                        keys = args["keys"]
                        available = {f["key"] for f in fields if not f["value"].strip()}
                        if (not keys or len(set(keys)) != len(keys) or
                                any(key not in available for key in keys)):
                            raise ValueError("參數不正確")
                        asked = [dict(f) for f in fields if f["key"] in keys]
                        conversation["ask_count"] += 1
                        conversation["asked"] = [f["key"] for f in asked]
                        conversation["asked_keys"] = list(dict.fromkeys(conversation["asked_keys"] + keys))
                        result.update(type="ask", text="為了協助您，請提供：" +
                                      "、".join(f["label"] for f in asked) + "。", fields=asked)
                    elif name == "answer":
                        text, citations = args["text"], args["citations"]
                        evidence = list(conversation["public"].values())
                        if not text.strip() or len(text) > 500:
                            answer_reason = "回答須非空且至多 500 字"
                        elif not citations or any(cid not in conversation["public"] for cid in citations):
                            answer_reason = "引用不符"
                        elif customer_leaked(text, self.docs):
                            answer_reason = "含內部資料"
                        elif permission.stale_value(text, self.docs, evidence, self.as_of):
                            answer_reason = "含舊版數值"
                        elif any(word in text for word in FEE_WORDS):
                            answer_reason = "不可承諾費用、賠償或到府"
                        elif self._has_english_words(text):
                            answer_reason = "含英文字詞，請確認"
                        if answer_reason:
                            public = [item["result"] for item in state["observations"]
                                      if item["tool"] == "search_public" and "result" in item]
                            ids = [d["doc_id"] for d in public[-1]] if public else []
                            result.update(type="answer" if ids else "handoff", fields=[] if ids else fields,
                                          text="請參考下方文章；若沒解決，隨時找客服。" if ids else
                                          "沒有找到合適的說明，請找客服協助。")
                        else:
                            ids = list(dict.fromkeys(citations))
                            result.update(type="answer", text=mask(text), fields=[])
                        result["articles"] = [self._article(conversation["public"][cid]) for cid in ids]
                    else:
                        result["text"] = "已為您準備轉客服，請確認下方資料。"

                tools = self._agent_tools("customer", conversation["public"], terminal)
                run = agent_loop.run(self.llm, "customer", state, tools, max_calls=4)
                if answer_reason:
                    run.steps[-1]["detail"].update(allowed=False, reason_zh=answer_reason)
                    observation = state["observations"][-1]
                    observation.pop("result")
                    observation["rejected"] = answer_reason
                conversation["steps"].extend(run.steps)
                followup_handoff = (followup_limited or
                                    (run.stopped in ("invalid", "max_calls") and conversation["ask_count"] >= 2))
                if followup_handoff:
                    result.update(type="handoff", text="已記下您提供的資料，接下來由客服協助確認。",
                                  articles=[], fields=fields)
                elif run.stopped != "finish":
                    result.update(type="handoff", text="這個問題需要客服協助確認，已為您準備轉客服，請確認下方資料。",
                                  articles=[], fields=fields)
                for item in state["observations"]:
                    if (item["tool"] == "check_warranty" and "result" in item
                            and "error" not in item["result"]):
                        conversation["warranty"] = item["result"]
                checked = conversation["warranty"]
                if not followup_handoff and (answer_reason or run.stopped != "finish") and checked is not None:
                    status = "在" if checked["within"] else "已超過"
                    result.update(type="answer", fields=[], text=(
                        f"依購買日 {checked['purchase_date']} 計算，保固到 {checked['last_day']}，"
                        f"目前{status}期限；在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。"
                        "請參考下方文章；若沒解決，隨時找客服。"))
                    if not any(item["doc_id"] == "FAQ-119" for item in result["articles"]):
                        doc = conversation["public"].get("FAQ-119")
                        if doc is not None:
                            result["articles"].append(self._article(doc))
            return self._customer_clean(result)

    def _article(self, doc, topics=None):
        if topics is None:
            with self._lock:
                topics = self._topics
        return {"doc_id": doc.doc_id, "title": mask(doc.title), "body": mask(doc.body),
                "topic": mask(topics.get(doc.doc_id, ""))}

    def _fields(self, route, values):
        return [{"key": f.key, "label": f.label, "optional": f.optional, "value": values.get(f.key, "")}
                for f in fields_for(route.category, route.lane)]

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
                if not any(customer_leaked(value, confidential) for value in article.values()):
                    articles.append(article)
                    scored.append({"doc_id": article["doc_id"], "title": article["title"],
                                   "score": round(hit.score, 3)})
                else:
                    blocked += 1
        return articles, scored, blocked

    def customer_search(self, q: str) -> dict:
        route = self.triage(q)
        articles, _, _ = self._customer_articles(q, route)
        values = {key: self._customer_text(value) for key, value in prefill(mask(q)).items()}
        notices = {"urgent": "請先確保安全，再找客服交接急件。", "direct": "這個問題需要客服協助確認。",
                   "out_of_scope": "這裡提供冷氣的協助，其他家電請洽原品牌客服。"}
        notice = notices.get(route.lane, "請參考下方文章；若沒解決，隨時找客服。" if articles else "沒有找到合適的說明，請找客服協助。")
        out = {"lane": route.lane, "category_zh": CATEGORY_ZH[route.category],
               "priority_zh": PRIORITY_ZH[route.priority], "safety_message": URGENT_MESSAGE if route.lane == "urgent" else None,
               "articles": articles, "fields": self._fields(route, values), "notice": notice}
        with self._lock:
            self._searches += 1
            self._self_searches += route.lane == "self"
        return out

    def _validate_viewed(self, viewed):
        with self._lock:
            by_id = self._by_id
        if not isinstance(viewed, list) or any(not isinstance(i, str) or i not in by_id for i in viewed):
            raise ValueError("看過的文章必須是公開有效文章清單")

    def customer_create_case(self, q: str, viewed: list[str], values: dict, via: str,
                             conversation_id: str | None = None) -> dict:
        with self._lock:
            conversation_steps = (deepcopy(self._conversations[conversation_id]["steps"])
                                  if conversation_id is not None else [])
        started = time.perf_counter()
        question = mask(validate_question(q))
        steps = [self._trace_step("mask", "遮罩個資",
                                  {"masked_question": question, "changed": question != q}, started)]
        started = time.perf_counter()
        classification_status = {"llm_ok": False}
        token = self._classification_trace.set(classification_status)
        try:
            route = self.triage(question)
        finally:
            self._classification_trace.reset(token)
        steps.append(self._trace_step("triage", "規則分流", {
            "lane": route.lane, "priority_zh": PRIORITY_ZH[route.priority],
            "category_zh": CATEGORY_ZH[route.category],
            "reasons_zh": [REASONS.get(reason, "需要客服確認") for reason in route.reasons],
            "llm_ok": classification_status["llm_ok"],
            "classifier": "offline" if self._is_offline_llm() else "model"}, started))
        self._validate_viewed(viewed)
        keys = {f.key for f in fields_for(route.category, route.lane)}
        if not isinstance(via, str) or via not in self._via:
            raise ValueError("轉接來源無效")
        if not isinstance(values, dict) or any(k not in keys or not isinstance(v, str) or len(v) > 500 for k, v in values.items()):
            raise ValueError("請確認案件欄位與內容，每欄最多 500 字")
        started = time.perf_counter()
        _, articles, blocked = self._customer_articles(question, route)
        skip_reasons = {"urgent": "急件不做自助檢索，直接轉人工", "direct": "需客服處理，不做自助檢索",
                        "out_of_scope": "不是冷氣問題，不檢索"}
        steps.append(self._trace_step("retrieve", "公開文章檢索", {
            "skipped": route.lane != "self", "reason_zh": skip_reasons.get(route.lane, ""),
            "articles": articles, "blocked": blocked}, started))
        started = time.perf_counter()
        merged = prefill(question)
        prefilled = [f.key for f in fields_for(route.category, route.lane) if f.key in merged]
        merged.update({k: mask(v) for k, v in values.items()})
        fields = self._fields(route, merged)
        case_id = uuid4().hex
        case = {"route": route, "question": question, "fields": fields,
                "missing": [f["key"] for f in fields if not f["optional"] and not f["value"].strip()],
                "via": via, "viewed": list(viewed), "status": "open", "reply": "", "version": 0, "steps": []}
        steps.append(self._trace_step("fields", "欄位預填", {
            "prefilled": prefilled, "missing": list(case["missing"])}, started))
        with self._lock:
            self._cases[case_id] = case
            self._via[via] += 1
            for step in conversation_steps + steps:
                self._append_trace(case_id, step)
        return {"case_id": case_id, "priority_zh": PRIORITY_ZH[route.priority], "message": "案件已送交客服，請保留案件編號。"}

    def customer_resolved(self, q: str, viewed: list[str]) -> dict:
        route = self.triage(q)
        self._validate_viewed(viewed)
        if route.lane in ("urgent", "direct"):
            raise ValueError("這個問題仍需要客服協助")
        with self._lock:
            self._resolved += 1
        return {"ok": True}

    def agent_cases(self) -> list[dict]:
        with self._lock:
            rows = [{"case_id": cid, "priority": c["route"].priority, "priority_zh": PRIORITY_ZH[c["route"].priority],
                     "category_zh": CATEGORY_ZH[c["route"].category], "question": c["question"], "status": c["status"]}
                    for cid, c in self._cases.items()]
        return sorted(rows, key=lambda r: ("urgent", "high", "normal").index(r["priority"]))

    def agent_case(self, case_id: str) -> dict:
        with self._lock:
            case = deepcopy(self._cases[case_id])
            safe_docs, by_id, topics = self._safe_docs, self._by_id, self._topics
        pool = [d for d in permission.active(safe_docs, self.as_of) if d.visibility == "internal" and d.type in ("internal", "ticket")]
        refs = [self._article(h.doc, topics) for h in self.retriever.search(mask(case["question"]), pool, k=3)]
        try:
            result = pipeline.handle(case["question"], safe_docs, self.retriever, self.llm, self.as_of)
            draft = {"text": mask(result.customer_reply), "citations": list(result.citations),
                     "reasons_zh": [REASONS.get(r, "需要客服確認") for r in result.reasons]}
        except Exception:
            draft = {"text": "", "citations": [], "reasons_zh": ["AI 建議回覆產生失敗，請由客服撰寫。"]}
        return {"question": case["question"], "fields": [dict(f) for f in case["fields"]], "missing": list(case["missing"]),
                "via": case["via"], "viewed": [self._article(by_id[i], topics) for i in case["viewed"]],
                "reasons_zh": [REASONS.get(r, "需要客服確認") for r in case["route"].reasons],
                "refs": refs, "draft": draft, "status": case["status"], "reply": case["reply"]}

    def _guard_reply(self, draft, public, confidential, *, urgent=False):
        reply = {"text": "", "citations": [], "notes": []}
        if urgent:
            reply.update(text=URGENT_MESSAGE + "客服會盡快與您聯繫確認狀況。", notes=["急件使用固定安全回覆"])
            return reply
        if (not isinstance(draft, Draft) or not isinstance(draft.text, str)
                or not isinstance(draft.citations, (tuple, list))
                or any(not isinstance(cid, str) for cid in draft.citations)):
            raise ValueError("草稿型別錯誤")
        public_ids = {d.doc_id for d in public}
        if not draft.citations:
            reply["notes"].append("公開資料沒有說明，請由客服撰寫")
        elif any(cid not in public_ids for cid in draft.citations):
            reply["notes"].append("引用不符，請由客服撰寫")
        if permission.leaked(draft.text, confidential) or customer_leaked(draft.text, confidential):
            reply["notes"].append("含內部資料，請由客服撰寫")
        if permission.stale_value(draft.text, confidential, public, self.as_of):
            reply["notes"].append("含舊版數值，請由客服撰寫")
        if not reply["notes"]:
            reply.update(text=mask(draft.text), citations=list(draft.citations))
            if any(word in reply["text"] for word in FEE_WORDS):
                reply["notes"].append("提到費用、賠償或到府，送出前請確認權限")
        return reply

    def agent_run(self, case_id: str, policy: str = "model") -> dict:
        if policy not in ("model", "fixed"):
            raise ValueError("不支援的決策方式")
        started = time.perf_counter()
        model_calls = 0

        def call_model(method, *args):
            nonlocal model_calls
            if not self._is_offline_llm():
                model_calls += 1
            return method(*args)

        def complete():
            with self._lock:
                self._cases[case_id]["last_run"] = {
                    "policy": policy, "elapsed_ms": max(0, round((time.perf_counter() - started) * 1000)),
                    "model_calls": model_calls}
            return result

        with self._lock:
            case = deepcopy(self._cases[case_id])
            confidential = list(self.docs)
        result = {"reply": {"text": "", "citations": [],
                            "notes": ["AI 未完成，請參考處理卡或自行撰寫"]},
                  "suggest_ask": [], "stopped": "", "steps": [], "program_steps": []}
        if case["route"].lane == "urgent":
            result.update(reply=self._guard_reply(None, [], confidential, urgent=True), stopped="urgent")
            step = self._trace_step("urgent_fixed", "急件固定回覆", {
                "notes": list(result["reply"]["notes"])}, started)
            with self._lock:
                self._append_trace(case_id, step)
            return complete()
        fields = {f["key"]: mask(f["value"]) for f in case["fields"]}
        state = {"messages": [mask(case["question"])], "fields": fields,
                 "category_zh": CATEGORY_ZH[case["route"].category], "observations": [],
                 "missing": list(case["missing"]), "asked_keys": [], "suggested_keys": [], "citable_ids": [],
                 "has_tickets": any(d.visibility == "internal" and d.type == "ticket"
                                    for d in permission.active(self._safe_docs, self.as_of))}
        public = {}

        def suggest(args):
            if any(key not in fields for key in args["keys"]):
                raise ValueError("參數不正確")
            keys = set(args["keys"])
            if any(item["tool"] == "suggest_ask" and "result" in item and set(item["args"]["keys"]) == keys
                   for item in state["observations"]):
                raise agent_loop.ToolRejected("重複建議")
            selected = set(state["suggested_keys"]) | keys
            result["suggest_ask"] = [key for key in fields if key in selected]
            state["suggested_keys"] = list(result["suggest_ask"])
            return {"recorded": [key for key in fields if key in keys]}

        def finish(name, args):
            if not any(item["tool"] == "search_public" and "result" in item for item in state["observations"]):
                raise agent_loop.ToolRejected("尚未查公開文章")
            if not any(item["tool"] == "search_internal" and "result" in item for item in state["observations"]):
                raise agent_loop.ToolRejected("尚未查內部規定")
            invalid_ids = list(dict.fromkeys(cid for cid in args["citations"] if cid not in state["citable_ids"]))
            if invalid_ids:
                raise agent_loop.ToolRejected("回覆只能引用公開文章：請移除 " + "、".join(invalid_ids))
            result["reply"] = self._guard_reply(Draft(args["reply"], tuple(args["citations"])),
                                                list(public.values()), confidential)
            if self._has_english_words(args["reply"]):
                result["reply"]["notes"].append("含英文字詞，請確認")

        tools = self._agent_tools("agent", public, finish, suggest)
        for tool in tools:
            if tool["name"] in ("search_public", "check_warranty"):
                def collect_public(args, execute=tool["execute"]):
                    found = execute(args)
                    state["citable_ids"] = list(public)
                    return found

                tool["execute"] = collect_public
        by_name = {tool["name"]: tool for tool in tools}
        query = " ".join([mask(case["question"])] + [v for v in fields.values() if v.strip()])
        searches = ["search_public", "search_internal"]
        if state["has_tickets"]:
            searches.append("search_tickets")
        def program_call(name, args):
            started = time.perf_counter()
            found = by_name[name]["execute"](args)
            state["observations"].append({"tool": name, "args": dict(args), "result": found})
            ids = ([doc["doc_id"] for doc in found] if isinstance(found, list) else
                   [found["doc_id"]] if "doc_id" in found else [])
            step = self._trace_step("program_tool", "程式固定查詢", {
                "tool": name, "args": args, "result_ids": ids}, started)
            with self._lock:
                self._append_trace(case_id, step)
                result["program_steps"].append(deepcopy(self._cases[case_id]["steps"][-1]))
            return found

        for name in searches:
            program_call(name, {"query": query})
        if policy == "fixed":
            checked = None
            if case["route"].category == "warranty" and fields.get("purchase_date", "").strip():
                checked = program_call("check_warranty", {"purchase_date": fields["purchase_date"]})
            if state["missing"]:
                program_call("suggest_ask", {"keys": list(state["missing"])})
            result["stopped"] = "finish"
            if not public:
                result["reply"] = {"text": "", "citations": [],
                                   "notes": ["沒有可引用的公開資料，請由客服撰寫"]}
                return complete()
            try:
                draft = call_model(self.llm.draft, mask(case["question"]), list(public.values()))
                if (not isinstance(draft, Draft) or not isinstance(draft.text, str)
                        or not isinstance(draft.citations, (tuple, list))
                        or any(not isinstance(cid, str) for cid in draft.citations)):
                    raise ValueError("草稿型別錯誤")
                text = draft.text
                citations = list(draft.citations)
                if checked and "last_day" in checked:
                    status = "在" if checked["within"] else "已超過"
                    text = (f"依購買日 {checked['purchase_date']} 計算，保固到 {checked['last_day']}，"
                            f"目前{status}期限；在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。" + text)
                    citations.append("FAQ-119")
                citations = list(dict.fromkeys(cid for cid in citations if cid in state["citable_ids"]))
                finish("finish", {"reply": text, "citations": citations})
            except Exception:
                result.update(reply={"text": "", "citations": [], "notes": ["草稿產生失敗，請由客服撰寫"]},
                              stopped="llm_error")
            return complete()
        run_model = SimpleNamespace(next_action=lambda *args: call_model(self.llm.next_action, *args))
        run = agent_loop.run(run_model, "agent", state, tools, max_calls=6)
        result["stopped"] = run.stopped
        with self._lock:
            for step in run.steps:
                self._append_trace(case_id, step)
                result["steps"].append(deepcopy(self._cases[case_id]["steps"][-1]))
        return complete()

    def agent_card(self, case_id: str) -> dict:
        started = time.perf_counter()
        with self._lock:
            case = self._cases[case_id]
            if "card" in case:
                return deepcopy(case["card"])
            case = deepcopy(case)
            safe_docs = self._safe_docs
            confidential = list(self.docs)
        question = mask(case["question"])
        fields = {f["key"]: mask(f["value"]) for f in case["fields"]}
        query = " ".join([question] + [v for v in fields.values() if v.strip()])
        active = permission.active(safe_docs, self.as_of)
        public = permission.public_only(active)
        internal = [d for d in active if d.visibility == "internal" and d.type == "internal"]
        tickets = [d for d in active if d.visibility == "internal" and d.type == "ticket"]
        public = [h.doc for h in self.retriever.search(query, public, k=3)]
        evidence = public + [h.doc for h in self.retriever.search(query, internal, k=3)]
        if tickets:
            evidence += [h.doc for h in self.retriever.search(query, tickets, k=2)]
        with ThreadPoolExecutor(max_workers=2) as executor:
            card_future = executor.submit(self.llm.case_card, question, fields, evidence) if evidence else None
            draft_future = (executor.submit(self.llm.draft, question, public)
                            if public and case["route"].lane != "urgent" else None)
            result = {"summary": question[:80], "causes": [], "steps": [], "dropped": 0, "error": ""}
            if evidence:
                try:
                    result.update(validate_card(card_future.result(), question, fields, evidence))
                except Exception:
                    result["error"] = "AI 整理失敗，請直接查看資料"
            reply = {"text": "", "citations": [], "notes": []}
            if case["route"].lane == "urgent":
                reply = self._guard_reply(None, public, confidential, urgent=True)
            elif not public:
                reply["notes"] = ["沒有可引用的公開資料，請由客服撰寫"]
            else:
                try:
                    reply = self._guard_reply(draft_future.result(), public, confidential)
                except Exception:
                    reply["notes"] = ["草稿產生失敗，請由客服撰寫"]
        result["reply"] = reply
        used = set(reply["citations"])
        for row in result["causes"] + result["steps"]:
            used.update(row["citations"])
        kinds = {"faq": "公開文章", "manual": "公開文章", "internal": "內部規定", "ticket": "舊案件（僅供參考）"}
        by_id = {d.doc_id: d for d in evidence}
        result["sources"] = [{"doc_id": cid, "title": mask(by_id[cid].title),
                              "body": mask(by_id[cid].body), "kind": kinds[by_id[cid].type]}
                             for cid in sorted(used)]
        with self._lock:
            current = self._cases[case_id]
            if (current["version"] == case["version"] and not result["error"]
                    and not any("產生失敗" in note for note in reply["notes"])):
                current["card"] = deepcopy(result)
                current["last_draft"] = reply["text"]
            self._append_trace(case_id, self._trace_step("card", "AI 處理卡", {
                "evidence": {"public": [d.doc_id for d in evidence if d.type in ("faq", "manual")],
                             "internal": [d.doc_id for d in evidence if d.type == "internal"],
                             "ticket": [d.doc_id for d in evidence if d.type == "ticket"]},
                "card_ok": not result["error"], "dropped": result["dropped"],
                "draft_called": draft_future is not None, "notes": reply["notes"]}, started))
        return result

    def agent_reply(self, case_id: str, text: str) -> dict:
        with self._lock:
            case = self._cases[case_id]
            if case["status"] == "closed" or not isinstance(text, str) or not text.strip() or len(text) > 2000 or permission.leaked(text, self.docs) or customer_leaked(text, self.docs):
                raise ValueError("回覆不可空白、超過 2000 字或包含機密；已結案無法再回覆")
            draft = case.get("last_draft", "")
            if draft.strip():
                case["draft_usage"] = "unchanged" if text.strip() == draft.strip() else "edited"
            case.update(reply=mask(text), status="closed", version=case["version"] + 1)
        return {"ok": True}

    def agent_ask(self, case_id: str, keys: list[str], note: str = "") -> dict:
        with self._lock:
            case = self._cases[case_id]
            available = {f["key"] for f in case["fields"]}
            if (case["status"] == "closed" or not isinstance(keys, list) or not keys
                    or any(not isinstance(k, str) or k not in available for k in keys)
                    or len(set(keys)) != len(keys) or not isinstance(note, str) or len(note) > 300
                    or permission.leaked(note, self.docs) or customer_leaked(note, self.docs)):
                raise ValueError("請選擇要補充的資料，備註最多 300 字且不可含內部資料；已結案無法追問")
            asked = [f for f in case["fields"] if f["key"] in keys]
            message = "為了協助您，請補充：" + "、".join(f["label"] for f in asked) + "。"
            if note:
                message += "\n" + mask(note)
            case.update(status="waiting", asked=[f["key"] for f in asked],
                        ask_message=message, version=case["version"] + 1)
            return {"message": message}

    def customer_status(self, case_id: str) -> dict:
        with self._lock:
            case = self._cases[case_id]
            status = case["status"]
            result = {"case_id": case_id, "status": status,
                      "status_zh": {"open": "客服處理中", "waiting": "等您補充資料", "closed": "已回覆"}[status],
                      "message": case.get("ask_message", "") if status == "waiting" else "",
                      "fields": [dict(f) for f in case["fields"] if f["key"] in case.get("asked", [])] if status == "waiting" else [],
                      "reply": case["reply"] if status == "closed" else "",
                      "safety_message": URGENT_MESSAGE if case["route"].priority == "urgent" and status != "closed" else None}
            return self._customer_clean(result)

    def customer_supplement(self, case_id: str, values: dict) -> dict:
        started = time.perf_counter()
        with self._lock:
            case = self._cases[case_id]
            if (case["status"] != "waiting" or not isinstance(values, dict) or not values
                    or any(k not in case.get("asked", []) or not isinstance(v, str) or len(v) > 500 for k, v in values.items())
                    or not any(v.strip() for v in values.values())):
                raise ValueError("請填寫客服詢問的資料，每欄最多 500 字；目前須為等待補充狀態")
            supplied = {k: mask(v) for k, v in values.items() if v.strip()}
            version = case["version"]
            question = case["question"]
        question = question + "\n" + "\n".join(supplied.values())
        route = self.triage(question) if len(question) <= 1000 else self._triage_text(question)
        with self._lock:
            case = self._cases[case_id]
            if case["version"] != version or case["status"] != "waiting":
                raise ValueError("案件已更新，請重新查詢後再補充")
            for field in case["fields"]:
                if field["key"] in supplied:
                    field["value"] = supplied[field["key"]]
            case["missing"] = [f["key"] for f in case["fields"] if not f["optional"] and not f["value"].strip()]
            ranks = {"normal": 0, "high": 1, "urgent": 2}
            old = case["route"]
            if ranks[route.priority] > ranks[old.priority]:
                case["route"] = replace(old, lane=route.lane, priority=route.priority,
                                        reasons=tuple(dict.fromkeys(old.reasons + route.reasons)))
            case.update(status="open", rounds=case.get("rounds", 0) + 1, version=version + 1)
            case.pop("card", None)
            self._append_trace(case_id, self._trace_step("supplement", "顧客補充", {
                "round": case["rounds"], "keys": list(supplied),
                "priority_changed": case["route"].priority != old.priority}, started))
            return self.customer_status(case_id)

    def agent_followup(self, case_id: str) -> dict:
        with self._lock:
            case = self._cases[case_id]
            rounds = case.get("rounds", 0)
            return {"rounds": rounds, "asked": list(case.get("asked", [])),
                    "message": case.get("ask_message", ""), "supplemented": rounds > 0}

    def agent_efficiency(self) -> dict:
        with self._lock:
            cases = list(self._cases.values())
            rounds = sum(c.get("rounds", 0) for c in cases)
            return {"closed_cases": sum(c["status"] == "closed" for c in cases),
                    "ask_rounds": rounds, "rounds_per_case": rounds / len(cases) if cases else None,
                    "drafts_used_unchanged": sum(c.get("draft_usage") == "unchanged" for c in cases),
                    "drafts_edited": sum(c.get("draft_usage") == "edited" for c in cases)}

    def _kb_case(self, case_id, pending=False):
        case = self._cases[case_id]
        if (case["status"] != "closed" or case["route"].priority == "urgent"
                or (pending and case.get("kb_status", "none") != "pending")):
            raise ValueError("僅非急件的已結案案件可整理知識文章；操作須為待審狀態")
        return case

    def agent_kb_draft(self, case_id: str) -> dict:
        with self._lock:
            case = self._kb_case(case_id)
            if "kb_draft" not in case:
                fields = {"title": mask(case["question"])[:40], "body": mask(case["reply"]),
                          "topic": CATEGORY_ZH[case["route"].category]}
                case["kb_draft"] = {key: self._customer_text(value) for key, value in fields.items()}
                case["kb_status"] = "pending"
            return {**case["kb_draft"], "kb_status": case["kb_status"], "doc_id": case.get("doc_id")}

    def agent_kb_publish(self, case_id: str, title: str, body: str) -> dict:
        with self._lock:
            case = self._kb_case(case_id, pending=True)
            identifiers = [case_id] + [f["value"] for f in case["fields"]
                                       if f["key"] == "order_no" and f["value"].strip()]
            for value, limit in ((title, 80), (body, 2000)):
                if (not isinstance(value, str) or not value.strip() or len(value) > limit
                        or mask(value) != value or any(identifier in value for identifier in identifiers)
                        or permission.leaked(value, self.docs)
                        or customer_leaked(value, self.docs)
                        or permission.stale_value(value, self.docs, [], self.as_of)):
                    raise ValueError("文章內容無效，請移除個資、個案內容、機密與舊版數值")
            sequence = self._kb_sequence + 1
            doc_id = f"FAQ-C{sequence:03d}"
            while any(d.doc_id == doc_id for d in self.docs):
                sequence += 1
                doc_id = f"FAQ-C{sequence:03d}"
            doc = Doc(doc_id, "faq", "public", title, body, self.as_of)
            self.docs = [*self.docs, doc]
            self._safe_docs = [*self._safe_docs, doc]
            self._public = [*self._public, doc]
            self._by_id = {**self._by_id, doc_id: doc}
            self._topics = {**self._topics, doc_id: CATEGORY_ZH[case["route"].category]}
            self._kb_sequence = sequence
            case.update(kb_status="published", doc_id=doc_id)
            return {"doc_id": doc_id}

    def agent_kb_reject(self, case_id: str) -> dict:
        with self._lock:
            case = self._kb_case(case_id, pending=True)
            case["kb_status"] = "rejected"
            return {"ok": True}

    def metrics(self) -> dict:
        with self._lock:
            return {"searches": self._searches, "resolved": self._resolved, "cases": len(self._cases),
                    "urgent_cases": sum(c["route"].priority == "urgent" for c in self._cases.values()),
                    "via": dict(self._via), "self_resolve_rate": self._resolved / self._self_searches if self._self_searches else None}
