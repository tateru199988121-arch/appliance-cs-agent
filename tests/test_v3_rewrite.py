"""任務 11：查詢改寫的輸入、檢索聯集及相容性契約。"""
from datetime import date

import pytest

from core.models import Draft, Hit
from core.pipeline import handle
from tests.fakes import AllRetriever, ScriptedLLM, doc

TODAY = date(2026, 11, 29)


class RewriteLLM(ScriptedLLM):
    def __init__(self, rewritten="文件常用詞", **kwargs):
        super().__init__(**kwargs)
        self.rewritten = rewritten
        self.rewrites = []

    def rewrite(self, text, titles):
        self.rewrites.append((text, list(titles)))
        if isinstance(self.rewritten, Exception):
            raise self.rewritten
        return self.rewritten


class QueryRetriever:
    def __init__(self, original, rewritten):
        self.original, self.rewritten = original, rewritten
        self.calls = []

    def search(self, query, docs, k=3):
        self.calls.append((query, [d.doc_id for d in docs], k))
        if docs and docs[0].visibility == "internal":
            return [Hit(d, 1) for d in docs][:k]
        scores = self.original if query == "口語問題" else self.rewritten
        by_id = {d.doc_id: d for d in docs}
        return [Hit(by_id[key], value) for key, value in scores if key in by_id][:k]


@pytest.mark.parametrize("rewritten_scores,expected", [
    ([("FAQ-B", 9), ("FAQ-C", 8), ("FAQ-D", 8)], ["FAQ-B", "FAQ-C", "FAQ-D"]),
    ([("FAQ-B", 1), ("FAQ-C", 4), ("FAQ-D", 4)], ["FAQ-A", "FAQ-B", "FAQ-C"]),
])
def test_rewrite_union_uses_max_score_then_doc_id(rewritten_scores, expected):
    """原句 A=5、B=4；改寫 B=9/C=D=8 時取 B,C,D。
    改寫 B=1/C=D=4 時 B 保留原分 4，同分按 doc_id 取 B,C，合成 A,B,C。
    """
    docs = [doc(f"FAQ-{key}") for key in "ABCD"]
    retriever = QueryRetriever([("FAQ-A", 5), ("FAQ-B", 4)], rewritten_scores)

    class EvidenceLLM(RewriteLLM):
        def draft(self, text, evidence):
            self.drafted.append((text, [d.doc_id for d in evidence]))
            return Draft("操作說明", (evidence[0].doc_id,))

    llm = EvidenceLLM()
    result = handle("口語問題", docs, retriever, llm, TODAY)
    assert llm.rewrites == [("口語問題", [d.title for d in docs])]
    assert llm.drafted == [("口語問題", expected)]
    assert not result.escalate
    assert result.citations == (expected[0],)
    assert len(retriever.calls) == 3
    assert all(call[2] == 3 for call in retriever.calls)


def test_rewrite_masks_inputs_limits_titles_and_keeps_original_agent_query():
    """可見標題僅有效 FAQ/MAN；兩次公開檢索都遮罩；內部檢索及 draft 保留原問題。
    改寫含冒煙與退款仍無原因，因為風險判定只看原句。
    """
    public = [doc("FAQ-01"), doc("MAN-01", type="manual")]
    internal = doc("INT-01", visibility="internal", type="internal")
    docs = public + [internal, doc("OLD", end=date(2026, 11, 28)),
                     doc("FUTURE", start=date(2026, 11, 30)), doc("TKT", type="ticket")]
    llm = RewriteLLM(rewritten="冒煙退款 0987654321 文件常用詞")
    retriever = AllRetriever()
    result = handle("0912345678 操作詢問", docs, retriever, llm, TODAY)
    assert llm.rewrites == [("[手機] 操作詢問", [d.title for d in public])]
    assert llm.classified == ["[手機] 操作詢問"]
    assert llm.drafted == [("[手機] 操作詢問", ["FAQ-01", "MAN-01"])]
    assert sorted(retriever.seen) == sorted([
        ("[手機] 操作詢問", ["FAQ-01", "MAN-01"]),
        ("冒煙退款 [手機] 文件常用詞", ["FAQ-01", "MAN-01"]),
        ("[手機] 操作詢問", ["INT-01"]),
    ])
    assert result.agent_refs == ("INT-01",)
    assert result.masked_question == "[手機] 操作詢問"
    assert not result.escalate


def test_rewrite_can_rescue_empty_original_search():
    """原句零命中不屬規則或分類原因；改寫找到 FAQ-01 後有證據，可正常草擬。"""
    llm = RewriteLLM()
    result = handle("口語問題", [doc("FAQ-01")],
                    QueryRetriever([], [("FAQ-01", 2)]), llm, TODAY)
    assert llm.rewrites == [("口語問題", ["FAQ-01"])]
    assert not result.escalate
    assert llm.drafted == [("口語問題", ["FAQ-01"])]


@pytest.mark.parametrize("question,options,reason", [
    ("冒煙了", {}, "safety"),
    ("操作詢問", {"hint": True}, "model_flag"),
    ("操作詢問", {"category": "safety"}, "model_flag"),
    ("操作詢問", {"fail": "classify"}, "llm_error"),
])
def test_rewrite_not_called_after_rule_or_classification_reason(question, options, reason):
    """規則/分類已有原因時，改寫與草擬皆為零次；原本轉人工原因保留。"""
    llm = RewriteLLM(**options)
    result = handle(question, [doc("FAQ-01")], AllRetriever(), llm, TODAY)
    assert reason in result.reasons
    assert llm.rewrites == []
    assert llm.drafted == []


@pytest.mark.parametrize("rewritten", ["", " \n ", RuntimeError("rewrite failed")])
def test_rewrite_failure_or_blank_falls_back_without_reason(rewritten):
    """空白/失敗仍須嘗試改寫一次，但只保留原句命中，不增加原因或第二次公開檢索。"""
    llm = RewriteLLM(rewritten=rewritten)
    retriever = AllRetriever()
    result = handle("口語問題", [doc("FAQ-01")], retriever, llm, TODAY)
    assert llm.rewrites == [("口語問題", ["FAQ-01"])]
    assert retriever.seen == [("口語問題", ["FAQ-01"]), ("口語問題", [])]
    assert llm.drafted == [("口語問題", ["FAQ-01"])]
    assert not result.escalate


def test_llm_without_rewrite_preserves_existing_calls():
    """舊 LLM 沒有 rewrite 時仍只檢索公開及內部各一次，草擬使用原句。"""
    llm, retriever = ScriptedLLM(), AllRetriever()
    result = handle("口語問題", [doc("FAQ-01")], retriever, llm, TODAY)
    assert not result.escalate
    assert retriever.seen == [("口語問題", ["FAQ-01"]), ("口語問題", [])]
    assert llm.drafted == [("口語問題", ["FAQ-01"])]
