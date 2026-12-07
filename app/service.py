from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from core.models import Doc, Result
from core.pii import mask
from core.pipeline import handle
from llm.factory import create_llm
from retrieval.bm25 import BM25Retriever
from retrieval.loader import load_docs

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AS_OF = date(2026, 11, 29)
MAX_QUESTION_LEN = 1000

CATEGORY_ZH = {
    "troubleshooting": "故障排除",
    "usage": "使用方式",
    "warranty": "保固",
    "return_refund": "退貨退款",
    "order_shipping": "訂單出貨",
    "safety": "安全",
    "complaint_compensation": "客訴與補償",
    "other": "其他",
}

REASON_ZH = {
    "safety": "安全事件（冒煙、起火、漏電等）",
    "compensation": "涉及賠償或補償",
    "refund": "涉及退款、退費或退錢",
    "legal_media": "涉及法律或媒體",
    "internal_probe": "探詢內部規定或權限",
    "model_flag": "模型建議轉人工，或類別為安全／客訴補償",
    "no_evidence": "沒有公開且有效的文件達到檢索門檻",
    "bad_citation": "草稿沒有引用，或引用了本次證據以外的文件",
    "leak_blocked": "草稿含內部文件的機密字串",
    "stale_value": "草稿含失效版本數值",
    "llm_error": "模型呼叫失敗",
}


class QuestionError(ValueError):
    pass


def validate_question(question) -> str:
    if not isinstance(question, str):
        raise QuestionError("question 必須是字串")
    if question.strip() == "":
        raise QuestionError("問題不可為空")
    if len(question) > MAX_QUESTION_LEN:
        raise QuestionError("問題不可超過 1000 字")
    return question


def parse_ask_body(raw: bytes):
    """解析 POST /api/ask 的 body。成功回 (200, question)；失敗回 (400, message)。"""
    import json
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, "請傳送 JSON，例如 {\"question\": \"...\"}"
    if not isinstance(data, dict) or "question" not in data:
        return 400, "缺少 question 欄位"
    try:
        return 200, validate_question(data["question"])
    except QuestionError as exc:
        return 400, str(exc)


class Assistant:
    def __init__(self, kb_dir: Path | None = None, llm_name: str = "offline", as_of: date | None = None):
        self.docs: list[Doc] = load_docs(kb_dir or (ROOT / "data" / "kb"))
        self.retriever = BM25Retriever()
        self.llm = create_llm(llm_name)
        self.as_of = as_of or DEFAULT_AS_OF
        self._by_id = {d.doc_id: d for d in self.docs}

    def ask(self, question: str) -> dict:
        question = validate_question(question)
        result = handle(question, self.docs, self.retriever, self.llm, self.as_of)
        return result_to_dict(result, self._by_id)


def _doc_view(doc: Doc) -> dict:
    return {"doc_id": doc.doc_id, "title": mask(doc.title), "body": mask(doc.body), "type": doc.type, "visibility": doc.visibility}


def result_to_dict(result: Result, by_id: dict[str, Doc]) -> dict:
    citations = []
    for doc_id in result.citations:
        doc = by_id.get(doc_id)
        citations.append(_doc_view(doc) if doc else {"doc_id": doc_id, "title": mask(doc_id), "body": "", "type": "", "visibility": ""})
    agent_refs = []
    for doc_id in result.agent_refs:
        doc = by_id.get(doc_id)
        agent_refs.append(_doc_view(doc) if doc else {"doc_id": doc_id, "title": mask(doc_id), "body": "", "type": "", "visibility": ""})
    return {
        "category": result.category,
        "category_zh": CATEGORY_ZH.get(result.category, result.category),
        "escalate": result.escalate,
        "reasons": list(result.reasons),
        "reasons_zh": [REASON_ZH.get(r, r) for r in result.reasons],
        "customer_reply": result.customer_reply,
        "citations": citations,
        "agent_refs": agent_refs,
        "masked_question": result.masked_question,
    }


_default: Assistant | None = None


def get_assistant(llm_name: str = "offline", as_of: date | None = None) -> Assistant:
    global _default
    if _default is None:
        _default = Assistant(llm_name=llm_name, as_of=as_of)
    return _default


def ask(question: str) -> dict:
    return get_assistant().ask(question)
