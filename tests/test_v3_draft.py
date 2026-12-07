"""任務 11：離線可回答性與失效版本數值防線。"""
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from app.service import Assistant
from core.models import Draft
from core.pipeline import HOLDING_REPLY, handle
from llm.offline import OfflineLLM
from retrieval.loader import load_docs
from tests.fakes import AllRetriever, ScriptedLLM, doc

TODAY = date(2026, 11, 29)


@pytest.mark.parametrize("doc_id,positive,negative,fact", [
    ("MAN-01", "AP-300 更換濾網後提示燈如何復歸？", "濾網旁的牆壁出現紫色斑點是什麼原因？", "五秒"),
    ("MAN-04", "DH-12 連續排水需要多大內徑的排水管？", "排水管附近的地磚為何變成綠色？", "十二毫米"),
    ("FAQ-06", "發票抬頭更正要在開立後多久申請？", "發票紙張摸起來黏黏的是什麼化學反應？", "三十個日曆日"),
])
def test_offline_answerability_with_real_documents(doc_id, positive, negative, fact):
    """正例直問文件明載的復歸/管徑/期限，應引用該篇並含原文答案。
    反例僅撞到濾網/排水管/發票，文件未述牆斑/地磚/紙張現象，應空草稿空引用。
    """
    docs = load_docs(Path(__file__).resolve().parents[1] / "data" / "kb")
    evidence = [d for d in docs if d.doc_id == doc_id]
    llm = OfflineLLM()
    answer = llm.draft(positive, evidence)
    assert answer.citations == (doc_id,)
    assert fact in answer.text
    assert llm.draft(negative, evidence) == Draft("", ())
    result = handle(negative, evidence, AllRetriever(), llm, TODAY)
    assert result.reasons == ("bad_citation",)
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


@pytest.mark.parametrize("unit", [
    "天", "日", "個月", "月", "年", "小時", "分鐘", "秒", "元", "公升", "毫升", "公分", "毫米", "公尺", "坪", "%",
])
@pytest.mark.parametrize("field", ["title", "body"])
def test_expired_public_value_is_blocked_in_title_or_body(unit, field):
    """舊公開文件在昨天失效、含 13+指定單位，證據無此值；草稿相同值必須 stale_value。"""
    current = doc("FAQ-01", "目前請洽客服確認")
    old = replace(doc("MAN-OLD", type="manual", end=date(2026, 11, 28)), **{field: f"舊值13{unit}"})
    result = handle("操作詢問", [current, old], AllRetriever(),
                    ScriptedLLM(draft=Draft(f"規定為13{unit}", ("FAQ-01",))), TODAY)
    assert result.reasons == ("stale_value",)
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


@pytest.mark.parametrize("old_value,draft_value", [
    ("１，５００ 元", "1500元"), ("1500元", "１，５００　元"),
    ("３．５ 公升", "3.5公升"), ("１３ ％", "13%"),
])
def test_stale_value_normalizes_width_spaces_and_commas(old_value, draft_value):
    """NFKC、去空白及千分位逗號後，兩側分別相等，故必須攔截。"""
    docs = [doc("FAQ-01", "現行說明"), doc("FAQ-OLD", old_value, end=date(2026, 11, 28))]
    result = handle("操作詢問", docs, AllRetriever(),
                    ScriptedLLM(draft=Draft(draft_value, ("FAQ-01",))), TODAY)
    assert result.reasons == ("stale_value",)
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


@pytest.mark.parametrize("old_value,draft_value", [
    ("13天", "3天"), ("3天", "13天"), ("3天", "3年"),
    ("2026年", "２０２６ 年"), ("1500元", "1500"),
])
def test_stale_value_requires_complete_number_unit_and_ignores_year(old_value, draft_value):
    """3 與 13 不相等；不同單位及缺單位不比；四位數 2026年屬年份，皆不轉人工。"""
    docs = [doc("FAQ-01"), doc("FAQ-OLD", old_value, end=date(2026, 11, 28))]
    result = handle("操作詢問", docs, AllRetriever(),
                    ScriptedLLM(draft=Draft(draft_value, ("FAQ-01",))), TODAY)
    assert not result.escalate
    assert result.customer_reply == draft_value
    assert result.citations == ("FAQ-01",)


@pytest.mark.parametrize("old", [
    doc("OLD", "13天", end=TODAY),
    doc("FUTURE", "13天", start=date(2027, 1, 1)),
    doc("INT", "13天", type="internal", visibility="internal", end=date(2026, 11, 28)),
    doc("TKT", "13天", type="ticket", end=date(2026, 11, 28)),
    doc("PRIVATE", "13天", visibility="internal", end=date(2026, 11, 28)),
])
def test_only_expired_public_faq_manual_are_stale_sources(old):
    """當日到期仍有效、未生效、內部及 ticket 都不是失效公開 faq/manual 來源。"""
    result = handle("操作詢問", [doc("FAQ-01"), old], AllRetriever(),
                    ScriptedLLM(draft=Draft("13天", ("FAQ-01",))), TODAY)
    assert not result.escalate


@pytest.mark.parametrize("field", ["title", "body"])
def test_value_present_in_evidence_is_allowed(field):
    """證據標題或內文也含正規化後的 1500元，雖舊文同值仍可答。"""
    current = replace(doc("FAQ-01"), **{field: "１，５００ 元"})
    old = doc("OLD", "1500元", end=date(2026, 11, 28))
    result = handle("操作詢問", [current, old], AllRetriever(),
                    ScriptedLLM(draft=Draft("1500元", ("FAQ-01",))), TODAY)
    assert not result.escalate
    assert result.citations == ("FAQ-01",)


def test_unretrieved_current_document_does_not_whitelist_old_value():
    """公開有效池有 13天但在第 4 篇，未進本次前三證據；不能豁免舊值。"""
    current = [doc(f"FAQ-{i:02}") for i in range(1, 4)] + [doc("FAQ-04", "13天")]
    old = doc("OLD", "13天", end=date(2026, 11, 28))
    result = handle("操作詢問", current + [old], AllRetriever(),
                    ScriptedLLM(draft=Draft("13天", ("FAQ-01",))), TODAY)
    assert result.reasons == ("stale_value",)


def test_stale_value_combines_with_citation_and_leak_checks():
    """草稿無引用、含 secret 及舊 13天，三個獨立原因皆保留；回覆固定且清空引用。"""
    docs = [doc("FAQ-01"), doc("OLD", "13天", end=date(2026, 11, 28)),
            doc("INT", type="internal", visibility="internal", secrets=["秘密代碼"])]
    result = handle("操作詢問", docs, AllRetriever(),
                    ScriptedLLM(draft=Draft("秘密代碼，13天", ())), TODAY)
    assert set(result.reasons) == {"bad_citation", "leak_blocked", "stale_value"}
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


def test_stale_value_has_chinese_display_reason():
    """草稿 13天只見於失效版，面板應顯示指定中文原因並隱藏草稿引用。"""
    assistant = Assistant.__new__(Assistant)
    assistant.docs = [doc("FAQ-01"), doc("OLD", "13天", end=date(2026, 11, 28))]
    assistant._by_id = {d.doc_id: d for d in assistant.docs}
    assistant.retriever = AllRetriever()
    assistant.llm = ScriptedLLM(draft=Draft("13天", ("FAQ-01",)))
    assistant.as_of = TODAY
    out = assistant.ask("操作詢問")
    assert out["reasons"] == ["stale_value"]
    assert out["reasons_zh"] == ["草稿含失效版本數值"]
    assert out["customer_reply"] == HOLDING_REPLY
    assert out["citations"] == []
