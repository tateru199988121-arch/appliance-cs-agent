"""結案案件整理為公開知識文章（草稿、審核、上架與退回）工作流。"""
from app.service import CATEGORY_ZH
from core.models import Doc
from core.pii import mask


def _kb_case(assistant, case_id: str, *, pending: bool = False) -> dict:
    case = assistant._store.get_case(case_id)
    if (
        case["status"] != "closed"
        or case["route"].priority == "urgent"
        or (pending and case.get("kb_status", "none") != "pending")
    ):
        raise ValueError("僅非急件的已結案案件可整理知識文章；操作須為待審狀態")
    return case


def kb_draft(assistant, case_id: str) -> dict:
    with assistant._lock:
        case = _kb_case(assistant, case_id)
        if "kb_draft" not in case:
            fields = {
                "title": mask(case["question"])[:40],
                "body": mask(case["reply"]),
                "topic": CATEGORY_ZH[case["route"].category],
            }
            case["kb_draft"] = {key: assistant._customer_text(value) for key, value in fields.items()}
            case["kb_status"] = "pending"
        return {**case["kb_draft"], "kb_status": case["kb_status"], "doc_id": case.get("doc_id")}


def kb_publish(assistant, case_id: str, title: str, body: str) -> dict:
    with assistant._lock:
        case = _kb_case(assistant, case_id, pending=True)
        identifiers = [case_id] + [
            f["value"] for f in case["fields"] if f["key"] == "order_no" and f["value"].strip()
        ]
        for value, limit in ((title, 80), (body, 2000)):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > limit
                or mask(value) != value
                or any(identifier in value for identifier in identifiers)
                or assistant._permission_leaked(value, assistant.docs)
                or assistant._customer_leaked(value, assistant.docs)
                or assistant._stale_value(value, assistant.docs, [])
            ):
                raise ValueError("文章內容無效，請移除個資、個案內容、機密與舊版數值")
        sequence = assistant._kb_sequence + 1
        doc_id = f"FAQ-C{sequence:03d}"
        while any(d.doc_id == doc_id for d in assistant.docs):
            sequence += 1
            doc_id = f"FAQ-C{sequence:03d}"
        doc = Doc(doc_id, "faq", "public", title, body, assistant.as_of)
        assistant.docs = [*assistant.docs, doc]
        assistant._safe_docs = [*assistant._safe_docs, doc]
        assistant._public = [*assistant._public, doc]
        assistant._by_id = {**assistant._by_id, doc_id: doc}
        assistant._topics = {**assistant._topics, doc_id: CATEGORY_ZH[case["route"].category]}
        assistant._kb_sequence = sequence
        case.update(kb_status="published", doc_id=doc_id)
        return {"doc_id": doc_id}


def kb_reject(assistant, case_id: str) -> dict:
    with assistant._lock:
        case = _kb_case(assistant, case_id, pending=True)
        case["kb_status"] = "rejected"
        return {"ok": True}
