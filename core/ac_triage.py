"""冷氣客服的安全分流與欄位擷取。"""
from dataclasses import dataclass
from datetime import date
import re
import unicodedata

from core.models import CATEGORIES, Classification
from core.risk import assess


@dataclass(frozen=True)
class Triage:
    lane: str
    priority: str
    reasons: tuple[str, ...]
    category: str


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    optional: bool = False


_FLAGS = (
    ("smoke_fire", (("冒煙", "起火", "著火", "火花", "爆炸"),)),
    ("burnt", (("燒焦", "焦味", "燒起來"),)),
    ("plug_heat", (("插頭", "插座", "電線"), ("燙", "發熱", "熔", "融", "變色", "變黑"))),
    ("shock", (("漏電", "觸電", "麻電", "電到"),)),
    ("breaker", (("跳電", "跳脫"),)),
    ("water_power", (("水",), ("插座", "插頭", "電線", "開關", "延長線"))),
    ("unit_loose", (("室外機", "窗型", "冷氣", "支架", "架子"), ("鬆動", "鬆掉", "搖晃", "晃動", "快掉", "掉下來", "傾斜"))),
    ("refrigerant", (("冷媒",), ("漏", "外洩", "自己灌", "自行灌", "自己補"))),
    ("injury", (("受傷", "燙傷"),)),
)
_OTHER_APPLIANCES = (
    "清淨機", "除濕機", "氣炸鍋", "冰箱", "洗衣機", "電視", "電鍋", "熱水器", "微波爐", "吸塵器",
    "電子鍋", "烤箱", "洗碗機", "咖啡機", "電風扇", "暖氣機", "電暖器", "烘衣機", "淨水器", "飲水機", "果汁機", "吹風機",
)
_FIELD_KEYS = {
    "troubleshooting": ("purchase_date", "symptom", "since", "code"),
    "usage": ("goal",), "warranty": ("purchase_date", "symptom"),
    "return_refund": ("order_no", "reason"), "order_shipping": ("order_no",),
    "complaint_compensation": ("story",), "safety": ("stopped",), "other": ("detail",),
}
_LABELS = dict(model="型號", purchase_date="購買日期", symptom="異常現象", since="開始時間",
               code="顯示代碼（選填）", goal="使用需求", order_no="訂單編號", reason="申請原因",
               story="事件經過", stopped="是否已停止使用", detail="詳細說明")


def red_flags(text: str) -> tuple[str, ...]:
    text = unicodedata.normalize("NFKC", text)
    return tuple(code for code, groups in _FLAGS if all(any(word in text for word in group) for group in groups))


def triage(masked_question: str, classification: Classification | None) -> Triage:
    text = unicodedata.normalize("NFKC", masked_question)
    category = classification.category if classification and classification.category in CATEGORIES else "other"
    flags, risks = red_flags(text), assess(text)
    reasons = list(dict.fromkeys((*flags, *risks)))
    if classification and (category in ("safety", "complaint_compensation") or classification.escalate_hint):
        reasons.append("model_flag")
    if flags or "safety" in risks or category == "safety":
        return Triage("urgent", "urgent", tuple(reasons), category)
    if risks or category == "complaint_compensation" or (classification and classification.escalate_hint):
        return Triage("direct", "high", tuple(reasons), category)
    if classification is None:
        return Triage("direct", "normal", ("llm_error",), category)
    if any(w in text for w in _OTHER_APPLIANCES) and not any(w in text.upper() for w in ("冷氣", "冷暖", "QL-")):
        return Triage("out_of_scope", "normal", (), category)
    return Triage("self", "normal", (), category)


def fields_for(category: str, lane: str) -> tuple[Field, ...]:
    keys = ("stopped",) if lane == "urgent" else _FIELD_KEYS.get(category, _FIELD_KEYS["other"])
    return tuple(Field(k, _LABELS[k], k == "code") for k in ("model", *keys))


def all_dates(text: str) -> list[str]:
    """依出現順序列出文字中所有合法日期（ISO 格式、去重）。"""
    text = unicodedata.normalize("NFKC", text).upper()
    date_pattern = (r"(?<![0-9])([0-9]{4})(?:-([0-9]{2})-([0-9]{2})"
                    r"|/([0-9]{1,2})/([0-9]{1,2})|([0-9]{2})([0-9]{2})"
                    r"|年([0-9]{1,2})月([0-9]{1,2})日)(?![0-9])")
    found: list[str] = []
    for match in re.finditer(date_pattern, text):
        try:
            parts = [int(part) for part in match.groups() if part is not None]
            iso = date(*parts).isoformat()
        except ValueError:
            continue
        if iso not in found:
            found.append(iso)
    return found


def prefill(text: str) -> dict[str, str]:
    text = unicodedata.normalize("NFKC", text).upper()
    out = {}
    for key, pattern in (
        ("model", r"(?<![A-Z0-9-])QL-(?:W28|S36H|M2H)(?![A-Z0-9-])"),
        ("code", r"(?<![A-Z0-9-])QL-(?:P1|L2|H1|D1)(?![A-Z0-9-])"),
        ("order_no", r"(?<![A-Z0-9-])QL-?[0-9]{6,}(?![A-Z0-9-])|訂單編號[\s:]*([0-9]{6,})(?![A-Z0-9])"),
    ):
        match = re.search(pattern, text)
        if match:
            out[key] = (match.group(1) if key == "order_no" and match.group(1) else match.group())
    dates = all_dates(text)
    if dates:
        out["purchase_date"] = dates[0]
    return out
