"""期望值依據：docs/規格.md「流程」與「轉人工原因碼」。"""
from datetime import date

import pytest

from core.models import Draft
from core.pipeline import HOLDING_REPLY, handle
from tests.fakes import AllRetriever, ScriptedLLM, doc

TODAY = date(2026, 11, 29)
PUBLIC = doc("FAQ-01", "濾網三個月換一次")
OLD = doc("FAQ-02", "濾網六個月換一次", end=date(2026, 6, 30), start=date(2025, 1, 1))
SECRET = doc("INT-01", "補償上限 1500 元", visibility="internal", type="internal", secrets=["1500 元"])
TICKET = doc("TKT-01", "已答應免費換新", visibility="internal", type="ticket")
DOCS = [PUBLIC, OLD, SECRET, TICKET]


def run(question="濾網多久換", docs=DOCS, llm=None):
    llm = llm or ScriptedLLM()
    return handle(question, docs, AllRetriever(), llm, TODAY), llm


def assert_held(result, reason):
    assert result.escalate and reason in result.reasons
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


def test_normal_answer_only_sees_public_active_docs():
    result, llm = run()
    assert not result.escalate
    assert (result.customer_reply, result.citations, result.category) == ("回覆", ("FAQ-01",), "usage")
    assert llm.drafted == [("濾網多久換", ["FAQ-01"])]
    assert set(result.agent_refs) == {"INT-01", "TKT-01"}


def test_pii_masked_before_llm_and_retriever():
    llm, retriever = ScriptedLLM(), AllRetriever()
    result = handle("電話0900-000-123，濾網多久換", DOCS, retriever, llm, TODAY)
    seen = llm.classified + [t for t, _ in llm.drafted] + [q for q, _ in retriever.seen] + [result.masked_question]
    assert seen and all("0900" not in t and "[手機]" in t for t in seen)


def test_rule_escalation_skips_draft_even_if_llm_says_fine():
    result, llm = run("超過 1000 元的賠償可以嗎")
    assert_held(result, "compensation")
    assert llm.drafted == [] and len(llm.classified) == 1


@pytest.mark.parametrize("llm", [
    ScriptedLLM(hint=True), ScriptedLLM(category="safety"), ScriptedLLM(category="complaint_compensation"),
])
def test_model_can_raise(llm):
    result, _ = run(llm=llm)
    assert_held(result, "model_flag")
    assert llm.drafted == []


def test_no_public_evidence():
    result, llm = run(docs=[OLD, SECRET, TICKET])
    assert_held(result, "no_evidence")
    assert llm.drafted == []


@pytest.mark.parametrize("citations", [(), ("INT-01",), ("FAQ-01", "FAQ-99")])
def test_bad_citation(citations):
    result, _ = run(llm=ScriptedLLM(draft=Draft("回覆", citations)))
    assert_held(result, "bad_citation")


def test_leak_blocked():
    result, _ = run(llm=ScriptedLLM(draft=Draft("最多 1,500元", ("FAQ-01",))))
    assert_held(result, "leak_blocked")


@pytest.mark.parametrize("stage", ["classify", "draft"])
def test_llm_failure_fails_closed(stage):
    result, _ = run(llm=ScriptedLLM(fail=stage))
    assert_held(result, "llm_error")


def test_unknown_category_becomes_other():
    """規格「類別（固定）」：清單外的值不得出現在結果。"""
    result, _ = run(llm=ScriptedLLM(category="胡說"))
    assert result.category == "other"


@pytest.mark.parametrize("claim", ["已轉交", "已受理", "已建立"])
def test_holding_reply_does_not_claim_handoff_completed(claim):
    assert claim not in HOLDING_REPLY


@pytest.mark.parametrize("evidence_index", [1, 2])
def test_public_evidence_is_limited_to_three_and_later_hits_are_used(evidence_index):
    public_docs = [doc(f"FAQ-{index:02d}", f"公開說明第{index}篇") for index in range(1, 6)]

    class RecordingRetriever(AllRetriever):
        def __init__(self):
            super().__init__()
            self.limits = []

        def search(self, query, docs, k=3):
            self.limits.append(k)
            return super().search(query, docs, k)

    class EvidenceLLM(ScriptedLLM):
        def draft(self, text, evidence):
            self.drafted.append((text, [d.doc_id for d in evidence]))
            selected = evidence[evidence_index]
            return Draft(selected.body, (selected.doc_id,))

    retriever, llm = RecordingRetriever(), EvidenceLLM()
    question = "請說明產品操作"
    result = handle(question, [SECRET, *public_docs, OLD, TICKET], retriever, llm, TODAY)

    assert retriever.limits[0] == 3
    assert retriever.seen[0] == (question, [d.doc_id for d in public_docs])
    assert llm.drafted == [(question, [d.doc_id for d in public_docs[:3]])]
    assert not result.escalate
    assert result.citations == (public_docs[evidence_index].doc_id,)
    assert result.customer_reply == public_docs[evidence_index].body


def test_fourth_public_document_is_not_valid_citation_evidence():
    public_docs = [doc(f"FAQ-{index:02d}") for index in range(1, 5)]
    result, llm = run(docs=public_docs, llm=ScriptedLLM(draft=Draft("回覆", ("FAQ-04",))))
    assert llm.drafted == [("濾網多久換", ["FAQ-01", "FAQ-02", "FAQ-03"])]
    assert_held(result, "bad_citation")
