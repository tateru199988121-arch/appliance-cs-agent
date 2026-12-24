"""案件處理卡的模型能力與驗證介面；欄位使用 key 到遮罩值的對照。"""
from typing import Any, Protocol

from core.models import Doc
from core.numbers import number_units
from core.pii import mask


class CaseAssistantLLM(Protocol):
    def case_card(self, question: str, fields: dict[str, str], evidence: list[Doc]) -> dict:
        raise NotImplementedError


def validate_card(result: dict, question: str, fields: dict[str, str], evidence: list[Doc]) -> dict:
    """回傳 summary、causes、steps、dropped；驗證引用、數值並遮罩文字。"""
    if not isinstance(result, dict) or not all(key in result for key in ("summary", "causes", "steps")):
        raise ValueError("處理卡缺少必要欄位")
    by_id = {doc.doc_id: doc for doc in evidence}
    customer_numbers = number_units(question)
    for value in fields.values():
        customer_numbers.update(number_units(value))
    summary = result["summary"]
    if not isinstance(summary, str) or not summary.strip() or not number_units(summary) <= customer_numbers:
        summary = question[:80]
    validated: dict[str, Any] = {"summary": mask(summary), "causes": [], "steps": [], "dropped": 0}
    for section in ("causes", "steps"):
        rows = result[section]
        if not isinstance(rows, list):
            raise ValueError("處理卡項目必須為清單")
        for row in rows:
            if not isinstance(row, dict):
                validated["dropped"] += 1
                continue
            text, citations = row.get("text"), row.get("citations")
            valid = (isinstance(text, str) and bool(text.strip()) and len(text) <= 300
                     and isinstance(citations, list) and bool(citations)
                     and all(isinstance(cid, str) and cid in by_id for cid in citations))
            if valid and isinstance(text, str) and isinstance(citations, list):
                allowed = customer_numbers.copy()
                for cid in citations:
                    allowed.update(number_units(by_id[cid].title))
                    allowed.update(number_units(by_id[cid].body))
                valid = number_units(text) <= allowed
            if not valid or not isinstance(text, str) or not isinstance(citations, list):
                validated["dropped"] += 1
            elif len(validated[section]) < 5:
                validated[section].append({"text": mask(text), "citations": list(citations)})
    return validated
