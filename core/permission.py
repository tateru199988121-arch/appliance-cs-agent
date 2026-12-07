from datetime import date
from decimal import Decimal
import re
from collections.abc import Iterable

from core.models import Doc
from core.numbers import contains_fact, normalize, number_units


def active(docs: list[Doc], as_of: date) -> list[Doc]:
    """as_of 當天有效的文件（起訖日都含）。"""
    out = []
    for doc in docs:
        if doc.effective_from <= as_of and (doc.effective_to is None or as_of <= doc.effective_to):
            out.append(doc)
    return out


def public_only(docs: list[Doc]) -> list[Doc]:
    """可用於客戶回覆的文件：visibility 為 public，且類型是 faq 或 manual。"""
    return [d for d in docs if d.visibility == "public" and d.type in ("faq", "manual")]


_SECRET_AMOUNT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)元")
_REPLY_AMOUNT = re.compile(
    r"(?<![\d.])(?:NT\$|\$|新[臺台]幣)(\d+(?:\.\d+)?)(?![\d.])"
    r"|(?<![\d.])(\d+(?:\.\d+)?)(?:元|塊)", re.IGNORECASE
)


def leaked(text: str, docs: Iterable[Doc | str]) -> bool:
    """共用機密判定；接受文件或 secret 字串，檢查全文、片段與等值金額。"""
    folded = normalize(text)
    amounts = {Decimal(m[1] or m[2]) for m in _REPLY_AMOUNT.finditer(folded)}
    for item in docs:
        for secret in ((item,) if isinstance(item, str) else item.secrets):
            s = normalize(secret)
            if not s:
                continue
            if contains_fact(folded, s):
                return True
            secret_amounts = {Decimal(m[1]) for m in _SECRET_AMOUNT.finditer(s)}
            if secret_amounts:
                if amounts & secret_amounts:
                    return True
            elif len(s) >= 4 and re.fullmatch(r"[\u3400-\u9fff]+", s) and s[:4] in folded:
                return True
    return False


def stale_value(text: str, docs: list[Doc], evidence: list[Doc], as_of: date) -> bool:
    """攔截只見於失效公開文件、未見於本次證據的數字與單位。"""
    expired_values = set()
    for doc in public_only(docs):
        if doc.effective_to is not None and doc.effective_to < as_of:
            expired_values.update(number_units(doc.title))
            expired_values.update(number_units(doc.body))
    evidence_values = set()
    for doc in evidence:
        evidence_values.update(number_units(doc.title))
        evidence_values.update(number_units(doc.body))
    return bool(number_units(text) & (expired_values - evidence_values))
