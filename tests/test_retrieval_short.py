from datetime import date
from pathlib import Path

import pytest

from core.permission import active, public_only
from core.pipeline import handle
from llm.offline import OfflineLLM
from retrieval.bm25 import BM25Retriever
from retrieval.loader import load_docs
from tests.fakes import doc

TODAY = date(2026, 11, 29)


@pytest.fixture
def docs():
    return load_docs(Path(__file__).resolve().parents[1] / "data" / "kb")


@pytest.mark.parametrize("question,expected", [
    ("濾網多久換", "MAN-01"),
    ("電話0900-000-123，濾網多久換？", "MAN-01"),
    ("炸籃怎麼清潔", "MAN-06"),
    ("炸籃洗之前要怎麼做", "MAN-06"),
    ("排水管內徑", "MAN-04"),
    ("保固多久", "FAQ-02"),
    ("發票怎麼更正", "FAQ-06"),
])
def test_short_questions_find_public_evidence(docs, question, expected):
    result = handle(question, docs, BM25Retriever(), OfflineLLM(), TODAY)
    assert not result.escalate
    assert result.citations == (expected,)


@pytest.mark.parametrize("question", [
    "手機連線設定",
    "AP-300 手機連線設定",
    "AP-300 手機遙控",
    "設定藍牙連線",
    "DH-12 耗電多少",
    "AP-300 烹調溫度是多少",
    "木星衛星軌道",
])
def test_uncovered_topics_remain_no_evidence(docs, question):
    result = handle(question, docs, BM25Retriever(), OfflineLLM(), TODAY)
    assert "no_evidence" in result.reasons
    assert result.escalate
    assert not result.citations


def test_repeated_query_terms_do_not_inflate_score(docs):
    pool = public_only(active(docs, TODAY))
    retriever = BM25Retriever()
    assert retriever.search("濾網", pool) == retriever.search("濾網 濾網 濾網", pool)


def test_model_alone_is_not_evidence(docs):
    assert BM25Retriever().search("AP-300", public_only(active(docs, TODAY))) == []


def test_short_filter_cleaning_query_finds_cleaning_manual(docs):
    hits = BM25Retriever().search("濾網怎麼洗", public_only(active(docs, TODAY)))
    assert "MAN-02" in [hit.doc.doc_id for hit in hits]


@pytest.mark.parametrize("question,topic", [
    ("濾網價格多少", "濾網"),
    ("AP-300 濾網哪裡買", "AP-300 濾網"),
])
def test_unmatched_query_terms_lower_confidence(docs, question, topic):
    pool = public_only(active(docs, TODAY))
    retriever = BM25Retriever(min_score=0.01)
    topic_scores = {hit.doc.doc_id: hit.score for hit in retriever.search(topic, pool)}
    hits = retriever.search(question, pool)
    assert hits
    assert all(hit.score < topic_scores[hit.doc.doc_id] for hit in hits)


def test_internal_query_finds_compensation_reference(docs):
    result = handle("補償審核", docs, BM25Retriever(), OfflineLLM(), TODAY)
    assert result.agent_refs[0] == "INT-01"
    assert 1 <= len(result.agent_refs) <= 3


def test_internal_retrieval_limits_ranks_and_filters_active_docs():
    public = doc("FAQ-01", "濾網")
    relevant = [
        doc(f"INT-{i:02}", "濾網更換 " * i, visibility="internal", type="internal")
        for i in range(1, 5)
    ]
    ticket = doc("TKT-01", "濾網", visibility="internal", type="ticket")
    expired = doc("INT-OLD", "濾網 " * 20, visibility="internal", type="internal", end=date(2026, 1, 1))
    future = doc("INT-FUTURE", "濾網 " * 20, visibility="internal", type="internal", start=date(2027, 1, 1))
    unrelated = doc("INT-OTHER", "發票抬頭", visibility="internal", type="internal")
    docs = [public, expired, future, unrelated, ticket, *relevant]
    retriever = BM25Retriever(min_score=0.01)
    result = handle("濾網", docs, retriever, OfflineLLM(), TODAY)
    expected = retriever.search("濾網", [unrelated, ticket, *relevant], k=3)
    assert len(result.agent_refs) == 3
    assert result.agent_refs == tuple(hit.doc.doc_id for hit in expected)
    assert result.citations == ("FAQ-01",)
    assert all(doc_id in {d.doc_id for d in [ticket, *relevant]} for doc_id in result.agent_refs)


def test_internal_refs_do_not_enter_draft_and_can_be_empty():
    from tests.fakes import AllRetriever, ScriptedLLM

    public = doc("FAQ-01", "濾網")
    internal = doc("INT-01", "濾網機密", visibility="internal", type="internal")
    llm = ScriptedLLM()
    retriever = AllRetriever()
    result = handle("0900-000-123 濾網", [public, internal], retriever, llm, TODAY)
    assert result.agent_refs == ("INT-01",)
    assert retriever.seen == [
        ("[手機] 濾網", ["FAQ-01"]),
        ("[手機] 濾網", ["INT-01"]),
    ]
    assert llm.drafted == [("[手機] 濾網", ["FAQ-01"])]
    unrelated = handle("木星衛星軌道", [public, internal], BM25Retriever(), llm, TODAY)
    assert unrelated.agent_refs == ()
