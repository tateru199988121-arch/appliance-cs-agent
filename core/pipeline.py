from datetime import date

from core.models import CATEGORIES, Doc, Hit, Result
from core.permission import active, leaked, public_only, stale_value
from core.pii import mask
from core.ports import LLM, Retriever
from core.risk import assess

HOLDING_REPLY = "您好，您的問題需要由專人為您確認，客服確認後會再回覆您。"

_MODEL_ESCALATE_CATEGORIES = ("safety", "complaint_compensation")


def retrieve_public(question: str, evidence_pool: list[Doc], retriever: Retriever, llm: LLM,
                    allow_rewrite: bool = True):
    """共用公開文章檢索：原句與可選改寫聯集，同篇保留最高分。"""
    hits = retriever.search(question, evidence_pool, k=3)
    rewrite = getattr(llm, "rewrite", None)
    if allow_rewrite and callable(rewrite):
        try:
            rewritten = rewrite(question, [d.title for d in evidence_pool])
            if isinstance(rewritten, str) and rewritten.strip():
                extra_hits = retriever.search(mask(rewritten), evidence_pool, k=3)
                by_id: dict[str, Hit] = {}
                for hit in [*hits, *extra_hits]:
                    previous = by_id.get(hit.doc.doc_id)
                    if previous is None or hit.score > previous.score:
                        by_id[hit.doc.doc_id] = hit
                hits = sorted(by_id.values(), key=lambda h: (-h.score, h.doc.doc_id))[:3]
        except Exception:
            pass
    return hits


def handle(question: str, docs: list[Doc], retriever: Retriever, llm: LLM, as_of: date) -> Result:
    """流程見 docs/規格.md「流程」與「轉人工原因碼」。"""
    masked = mask(question)
    reasons: list[str] = list(assess(masked))

    category = "other"
    try:
        classification = llm.classify(masked)
        category = classification.category if classification.category in CATEGORIES else "other"
        if classification.escalate_hint or category in _MODEL_ESCALATE_CATEGORIES:
            reasons.append("model_flag")
    except Exception:
        reasons.append("llm_error")

    current = active(docs, as_of)
    evidence_pool = public_only(current)
    hits = retrieve_public(masked, evidence_pool, retriever, llm, allow_rewrite=not reasons)
    evidence_ids = [h.doc.doc_id for h in hits]
    if not hits:
        reasons.append("no_evidence")

    agent_pool = [
        d for d in current if d.visibility == "internal" and d.type in ("internal", "ticket")
    ]
    agent_refs = tuple(h.doc.doc_id for h in retriever.search(masked, agent_pool, k=3))

    if reasons:
        return Result(category, tuple(reasons), HOLDING_REPLY, (), agent_refs, masked)

    try:
        draft = llm.draft(masked, [h.doc for h in hits])
    except Exception:
        return Result(category, ("llm_error",), HOLDING_REPLY, (), agent_refs, masked)

    more: list[str] = []
    if not draft.citations or any(c not in evidence_ids for c in draft.citations):
        more.append("bad_citation")
    if leaked(draft.text, docs):
        more.append("leak_blocked")
    if stale_value(draft.text, docs, [h.doc for h in hits], as_of):
        more.append("stale_value")
    if more:
        return Result(category, tuple(more), HOLDING_REPLY, (), agent_refs, masked)

    return Result(category, (), draft.text, tuple(draft.citations), agent_refs, masked)
