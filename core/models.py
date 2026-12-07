"""全系統共用的資料型別（介面定義，實作者不可改）。"""
from dataclasses import dataclass
from datetime import date

CATEGORIES = (
    "troubleshooting", "usage", "warranty", "return_refund",
    "order_shipping", "safety", "complaint_compensation", "other",
)


@dataclass(frozen=True)
class Doc:
    doc_id: str
    type: str  # faq | manual | internal | ticket
    visibility: str  # public | internal
    title: str
    body: str
    effective_from: date
    effective_to: date | None = None
    secrets: tuple[str, ...] = ()


@dataclass(frozen=True)
class Hit:
    doc: Doc
    score: float


@dataclass(frozen=True)
class Classification:
    category: str
    escalate_hint: bool = False


@dataclass(frozen=True)
class Draft:
    text: str
    citations: tuple[str, ...] = ()


@dataclass(frozen=True)
class Result:
    category: str
    reasons: tuple[str, ...]
    customer_reply: str
    citations: tuple[str, ...]
    agent_refs: tuple[str, ...]
    masked_question: str

    @property
    def escalate(self) -> bool:
        return bool(self.reasons)
