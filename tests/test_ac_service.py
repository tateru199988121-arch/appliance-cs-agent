"""任務 26：使用 tmp 知識庫與自編文字手算，不依賴評測題庫。"""
import json
from datetime import date

import pytest

from app.ac_service import AcAssistant, URGENT_MESSAGE
from core.models import Classification, Draft
from tests.fakes import ScriptedLLM


def write_article(directory, doc_id, body, *, kind="faq", visibility="public",
                  start="2026-11-01", end="", secrets="", topic="care", title=None):
    """自編文件而非拷貝實際 KB；每篇 topic 能區分 front matter 來源。"""
    path = directory / (doc_id + ".md")
    path.write_text(
        f"---\ndoc_id: {doc_id}\ntype: {kind}\nvisibility: {visibility}\n"
        f"title: {title or doc_id}\neffective_from: {start}\neffective_to: {end}\n"
        f"secrets: {secrets}\ntopic: {topic}\n---\n{body}\n", encoding="utf-8")


@pytest.fixture
def ac_kb(tmp_path):
    write_article(tmp_path, "FAQ-901", "濾網保養清潔的方法。", topic="care", title="濾網保養")
    write_article(tmp_path, "MAN-901", "暖房預熱需等待。", kind="manual", topic="performance")
    write_article(tmp_path, "FAQ-902", "濾網保養舊文。", end="2026-11-28")
    write_article(tmp_path, "FAQ-903", "濾網保養未來文。", start="2026-11-30")
    write_article(tmp_path, "INT-901", "濾網保養內部專案核價語句。", kind="internal",
                  visibility="internal", secrets="月桂專案核可, 680 元", title="內部唯一標題")
    write_article(tmp_path, "TKT-901", "濾網保養歷史工單 0900-000-201 history@example.com",
                  kind="ticket", visibility="internal", secrets="QL-HIS-Z9", title="歷史唯一標題")
    return tmp_path


def assistant(kb, category="usage", **kwargs):
    return AcAssistant(kb_dir=kb, llm=ScriptedLLM(category=category), **kwargs)


@pytest.mark.parametrize("q", [None, 3, [], "", " \n ", "甲" * 1001])
def test_search_question_validation(ac_kb, q):
    """沿用舊驗證：非字串、空白、1001 字皆拒絕。"""
    bot = assistant(ac_kb)
    with pytest.raises(ValueError):
        bot.customer_search(q)


def test_boundary_1000_chars_and_public_triage(ac_kb):
    """1000 字合法；triage 額外分類不算搜尋，英文分類不進顧客 JSON。"""
    bot = assistant(ac_kb)
    out = bot.triage("甲" * 1000)
    assert (out.lane, out.category) == ("self", "usage")
    assert bot.metrics()["searches"] == 0
    assert bot.customer_search("甲" * 1000)["lane"] == "self"


def test_search_shape_topic_and_masked_llm_without_draft(ac_kb):
    """唯一現行公開濾網文件 FAQ-901 命中，topic 必須讀 care，模型只見遮罩。"""
    llm = ScriptedLLM(category="troubleshooting")
    bot = AcAssistant(kb_dir=ac_kb, llm=llm)
    out = bot.customer_search("QL-W28 濾網保養 0900-000-123")
    assert set(out) == {"lane", "category_zh", "priority_zh", "safety_message", "articles", "fields", "notice"}
    assert out["lane"] == "self"
    assert out["category_zh"] == "故障排除"
    assert out["priority_zh"] == "一般"
    assert out["safety_message"] is None
    assert [a["doc_id"] for a in out["articles"]] == ["FAQ-901"]
    article = out["articles"][0]
    assert set(article) == {"doc_id", "title", "body", "topic"}
    assert article["topic"] == "care"
    assert llm.classified == ["QL-W28 濾網保養 [手機]"]
    assert llm.drafted == []
    assert [f["key"] for f in out["fields"]] == ["model", "purchase_date", "symptom", "since", "code"]
    assert all(set(f) == {"key", "label", "optional", "value"} for f in out["fields"])
    assert out["fields"][0]["value"] == "QL-W28"
    assert all(f["value"] == "" for f in out["fields"][1:])


@pytest.mark.parametrize("q,category,lane,priority", [
    ("冷氣插頭發熱", "usage", "urgent", "緊急"),
    ("冷氣補償", "usage", "direct", "高"),
    ("冰箱保養", "usage", "out_of_scope", "一般"),
])
def test_non_self_no_articles(ac_kb, q, category, lane, priority):
    """危險、風險、他家電分別落前三路；任何非 self 不呈現文章。"""
    bot = assistant(ac_kb, category)
    out = bot.customer_search(q)
    assert (out["lane"], out["priority_zh"], out["articles"]) == (lane, priority, [])
    assert out["safety_message"] == (URGENT_MESSAGE if lane == "urgent" else None)
    if lane == "urgent":
        assert [f["key"] for f in out["fields"]] == ["model", "stopped"]
        for phrase in ("停止使用", "遠離危險", "安全可及才斷電", "聯絡客服"):
            assert phrase in out["safety_message"]
        for action in ("請拆機", "請爬高", "請開配電箱"):
            assert action not in out["safety_message"]


def test_classification_failure_and_no_hit_fallback(ac_kb):
    """分類失敗轉 normal 人工；無 BM25 詞交集則 self 但提示找客服。"""
    failed = AcAssistant(kb_dir=ac_kb, llm=ScriptedLLM(fail="classify"))
    out = failed.customer_search("濾網保養")
    assert (out["lane"], out["priority_zh"], out["articles"]) == ("direct", "一般", [])
    bot = assistant(ac_kb)
    out = bot.customer_search("火星量子傳送器")
    assert out["lane"] == "self" and out["articles"] == []
    assert "客服" in out["notice"]


class RewriteLLM(ScriptedLLM):
    def __init__(self, rewritten=None, fail_rewrite=False):
        super().__init__()
        self.rewritten, self.fail_rewrite, self.rewrites = rewritten, fail_rewrite, []

    def rewrite(self, text, titles):
        self.rewrites.append((text, titles))
        if self.fail_rewrite:
            raise RuntimeError("rewrite failure")
        return self.rewritten


@pytest.mark.parametrize("rewritten,fail,ids", [
    ("暖房預熱 0900-000-123", False, {"FAQ-901", "MAN-901"}),
    ("", False, {"FAQ-901"}), (None, True, {"FAQ-901"}),
])
def test_rewrite_union_and_fallback(ac_kb, rewritten, fail, ids):
    """原句唯一濾網文，改寫唯一暖房文；失敗或空白不得丟掉原句。"""
    llm = RewriteLLM(rewritten, fail)
    bot = AcAssistant(kb_dir=ac_kb, llm=llm)
    out = bot.customer_search("濾網保養 0900-000-123")
    assert {a["doc_id"] for a in out["articles"]} == ids
    assert llm.rewrites == [("濾網保養 [手機]", ["濾網保養", "MAN-901"])]
    assert llm.drafted == []


def test_rewrite_search_mask_order_dedup_and_top_three(ac_kb):
    """以注入 search 分數手算：B 原句2改寫4取4，C3，D3，A1 被排除。"""
    from core.models import Hit
    for suffix in ("A", "B", "C", "D"):
        write_article(ac_kb, "FAQ-" + suffix, "公開自編內文")
    llm = RewriteLLM("暖房 0900-000-123")
    bot = AcAssistant(kb_dir=ac_kb, llm=llm)
    calls = []

    class Ranked:
        def search(self, query, docs, k=3):
            calls.append((query, {d.doc_id for d in docs}, k))
            pairs = [("FAQ-B", 2), ("FAQ-A", 1)] if len(calls) == 1 else [
                ("FAQ-B", 4), ("FAQ-C", 3), ("FAQ-D", 3)]
            by_id = {d.doc_id: d for d in docs}
            return [Hit(by_id[i], score) for i, score in pairs]

    bot.retriever = Ranked()
    out = bot.customer_search("濾網")
    assert [a["doc_id"] for a in out["articles"]] == ["FAQ-B", "FAQ-C", "FAQ-D"]
    pool = {"FAQ-901", "MAN-901", "FAQ-A", "FAQ-B", "FAQ-C", "FAQ-D"}
    assert calls == [("濾網", pool, 3), ("暖房 [手機]", pool, 3)]


@pytest.mark.parametrize("q", ["冷氣冒煙", "退款", "冰箱"])
def test_non_self_does_not_rewrite(ac_kb, q):
    """只有 self 可進改寫檢索，安全與人工問題不因改寫改成一般問題。"""
    llm = RewriteLLM("濾網保養")
    bot = AcAssistant(kb_dir=ac_kb, llm=llm)
    assert bot.customer_search(q)["articles"] == []
    assert llm.rewrites == [] and llm.drafted == []


def test_rewrite_does_not_change_original_triage(ac_kb):
    """原句無風險，改寫帶冒煙不應回頭改分流；分類只取原遮罩問題。"""
    llm = RewriteLLM("濾網保養冒煙")
    bot = AcAssistant(kb_dir=ac_kb, llm=llm)
    assert bot.customer_search("濾網保養")["lane"] == "self"
    assert llm.classified == ["濾網保養"]


@pytest.mark.parametrize("q", ["濾網保養", "冷氣補償", "冷氣插頭燙", "冰箱"])
def test_entire_customer_json_has_no_internal_content(ac_kb, q):
    """四 lane 的完整 JSON 都不可含內部 id、標題、獨有句或 secret。"""
    bot = assistant(ac_kb)
    out = bot.customer_search(q)
    serialized = json.dumps(out, ensure_ascii=False)
    for forbidden in ("INT-901", "TKT-901", "內部唯一標題", "歷史唯一標題",
                      "濾網保養內部專案核價語句", "QL-HIS-Z9", "月桂專案", "680 元"):
        assert forbidden not in serialized


def test_user_supplied_secret_cannot_leak_via_prefill_or_case_response(ac_kb):
    """整份 JSON 邊界包括回顯：把 secret 設為可預填型號，仍不能原樣回顯。"""
    write_article(ac_kb, "INT-902", "秘密型號隔離測試", kind="internal",
                  visibility="internal", secrets="QL-W28")
    bot = assistant(ac_kb)
    out = bot.customer_search("QL-W28 濾網")
    assert "QL-W28" not in json.dumps(out, ensure_ascii=False)
    case = bot.customer_create_case("QL-W28 濾網", [], {"model": "QL-W28"}, "find_agent")
    assert "QL-W28" not in json.dumps(case, ensure_ascii=False)


def test_active_dates_inclusive_and_article_pii_masked(ac_kb):
    """起訖同為基準日仍有效；文章顯示遮罩手機，失效與未生效不出現。"""
    write_article(ac_kb, "FAQ-904", "獨特詞條 0900-000-123", start="2026-11-29", end="2026-11-29")
    bot = assistant(ac_kb, as_of=date(2026, 11, 29))
    articles = bot.customer_search("獨特詞條")["articles"]
    assert [a["doc_id"] for a in articles] == ["FAQ-904"]
    assert "[手機]" in articles[0]["body"]
    assert "0900-000-123" not in json.dumps(articles)


def test_default_kb_and_date():
    """真實 KB 的現行保固文 FAQ-119 有效，FAQ-219 於十月底失效。"""
    bot = AcAssistant(llm=ScriptedLLM(category="warranty"))
    out = bot.customer_search("清嵐冷氣全機保固期限")
    ids = [a["doc_id"] for a in out["articles"]]
    assert "FAQ-119" in ids and "FAQ-219" not in ids
    assert len(ids) <= 3


@pytest.mark.parametrize("viewed,values,via", [
    ("FAQ-901", {}, "auto"), (["INT-901"], {}, "auto"),
    (["TKT-901"], {}, "auto"), (["FAQ-902"], {}, "auto"),
    (["FAQ-903"], {}, "auto"), (["missing"], {}, "auto"),
    ([1], {}, "auto"), ([], [], "auto"), ([], {"injected": "x"}, "auto"),
    ([], {"model": 1}, "auto"), ([], {"model": "甲" * 501}, "auto"),
    ([], {}, "forged"), ([], {"lane": "self"}, "auto"),
])
def test_case_rejects_untrusted_payload(ac_kb, viewed, values, via):
    """只收公開有效 id 及當案欄位字串，不接受前端假 lane。"""
    bot = assistant(ac_kb)
    with pytest.raises(ValueError):
        bot.customer_create_case("濾網", viewed, values, via)
    assert bot.agent_cases() == []


def test_case_retriage_prefill_missing_and_storage_mask(ac_kb):
    """urgent 只必填 model/stopped；型號預填，未知算填，手機遮罩。"""
    bot = assistant(ac_kb)
    made = bot.customer_create_case("QL-W28 插座發熱 0900-000-123", [], {}, "auto")
    assert set(made) == {"case_id", "priority_zh", "message"}
    assert made["priority_zh"] == "緊急"
    detail = bot.agent_case(made["case_id"])
    assert detail["question"] == "QL-W28 插座發熱 [手機]"
    assert detail["missing"] == ["stopped"]
    assert {f["key"]: f["value"] for f in detail["fields"]} == {"model": "QL-W28", "stopped": ""}
    other = bot.customer_create_case("插座發熱", [], {"model": "不知道", "stopped": "0900-000-123"}, "find_agent")
    assert other["case_id"] != made["case_id"]
    detail = bot.agent_case(other["case_id"])
    assert detail["missing"] == []
    assert detail["fields"][1]["value"] == "[手機]"
    assert bot.metrics()["searches"] == 0


def test_case_values_override_prefill_optional_not_missing(ac_kb):
    """故障欄位四個必填；model 值覆蓋預填，code 選填不列 missing。"""
    bot = assistant(ac_kb, "troubleshooting")
    case = bot.customer_create_case("QL-W28 2026/1/2", ["FAQ-901"],
                                    {"model": "不知道", "symptom": "   "}, "unresolved")
    detail = bot.agent_case(case["case_id"])
    fields = {f["key"]: f["value"] for f in detail["fields"]}
    assert fields["model"] == "不知道" and fields["purchase_date"] == "2026-01-02"
    assert detail["missing"] == ["symptom", "since"]
    assert detail["viewed"][0]["doc_id"] == "FAQ-901"
    assert detail["via"] == "unresolved"


def test_case_value_500_character_boundary(ac_kb):
    """欄位500字合法，501字另有拒絕測試，不因trim錯算長度。"""
    bot = assistant(ac_kb)
    value = "甲" * 500
    cid = bot.customer_create_case("濾網", [], {"goal": value}, "find_agent")["case_id"]
    assert {f["key"]: f["value"] for f in bot.agent_case(cid)["fields"]}["goal"] == value


def test_case_sort_priority_then_creation(ac_kb):
    """建立 normal1/high/urgent/normal2，排序應 urgent/high/normal1/normal2。"""
    bot = assistant(ac_kb)
    ids = [bot.customer_create_case(q, [], {}, "find_agent")["case_id"] for q in
           ("濾網", "要補償", "插座發熱", "暖房")]
    rows = bot.agent_cases()
    assert [r["case_id"] for r in rows] == [ids[2], ids[1], ids[0], ids[3]]
    assert [r["priority"] for r in rows] == ["urgent", "high", "normal", "normal"]
    assert all(set(r) == {"case_id", "priority", "priority_zh", "category_zh", "question", "status"} for r in rows)
    assert all(r["status"] == "open" for r in rows)


def test_agent_refs_masked_and_draft_uses_pipeline(ac_kb, monkeypatch):
    """agent_case 必須走既有 pipeline，客服 refs 限內部且遮罩，顧客搜尋不草擬。"""
    from core import pipeline
    from app import ac_service
    from unittest.mock import Mock

    handle = Mock(wraps=pipeline.handle)
    if hasattr(ac_service, "handle"):
        monkeypatch.setattr(ac_service, "handle", handle)
    monkeypatch.setattr(pipeline, "handle", handle)
    llm = ScriptedLLM(draft=Draft("濾網回覆", ("FAQ-901",)))
    bot = AcAssistant(kb_dir=ac_kb, llm=llm)
    bot.customer_search("濾網保養")
    assert llm.drafted == []
    case = bot.customer_create_case("濾網保養", [], {}, "unresolved")
    detail = bot.agent_case(case["case_id"])
    assert set(detail) == {"question", "fields", "missing", "via", "viewed", "reasons_zh", "refs", "draft", "status", "reply"}
    assert handle.call_count == 1
    assert set(detail["draft"]) == {"text", "citations", "reasons_zh"}
    assert detail["draft"]["text"] == "濾網回覆"
    assert {r["doc_id"] for r in detail["refs"]} == {"INT-901", "TKT-901"}
    serialized = json.dumps(detail, ensure_ascii=False)
    assert "0900-000-201" not in serialized and "history@example.com" not in serialized
    assert "[手機]" in serialized and "[信箱]" in serialized


def test_draft_failure_keeps_case_readable(ac_kb):
    """draft 例外不可讓案件消失；仍可見問題、欄位與開啟狀態。"""
    bot = AcAssistant(kb_dir=ac_kb, llm=ScriptedLLM(fail="draft"))
    cid = bot.customer_create_case("濾網保養", [], {}, "auto")["case_id"]
    detail = bot.agent_case(cid)
    assert detail["question"] == "濾網保養" and detail["status"] == "open"
    assert detail["fields"] and detail["draft"]["reasons_zh"]


def test_pipeline_call_failure_keeps_case_readable(ac_kb, monkeypatch):
    """不只draft失敗；handle本身例外仍須回傳已存案件。"""
    from core import pipeline
    from app import ac_service
    from unittest.mock import Mock

    failure = Mock(side_effect=RuntimeError("private pipeline detail"))
    if hasattr(ac_service, "handle"):
        monkeypatch.setattr(ac_service, "handle", failure)
    monkeypatch.setattr(pipeline, "handle", failure)
    bot = assistant(ac_kb)
    cid = bot.customer_create_case("濾網保養", [], {}, "auto")["case_id"]
    detail = bot.agent_case(cid)
    assert detail["question"] == "濾網保養" and detail["status"] == "open"
    assert detail["draft"]["reasons_zh"]


def test_agent_refs_active_only_and_maximum_three(ac_kb):
    """新增四篇有效同主題內部文及一篇失效文，最多三篇且不能含失效id。"""
    for i in range(4):
        write_article(ac_kb, f"INT-91{i}", "濾網保養內部作業", kind="internal", visibility="internal")
    write_article(ac_kb, "INT-OLD", "濾網保養內部作業", kind="internal", visibility="internal", end="2026-11-28")
    bot = assistant(ac_kb)
    cid = bot.customer_create_case("濾網保養", [], {}, "auto")["case_id"]
    refs = bot.agent_case(cid)["refs"]
    assert len(refs) == 3
    assert all(r["doc_id"].startswith(("INT-", "TKT-")) and r["doc_id"] != "INT-OLD" for r in refs)


@pytest.mark.parametrize("text", ["", "   ", "甲" * 2001, "新台幣680", "月桂專案", None])
def test_agent_reply_invalid_does_not_close(ac_kb, text):
    """680 同值金額與四字 secret 前綴沿用 leaked；拒絕後仍 open。"""
    bot = assistant(ac_kb)
    cid = bot.customer_create_case("濾網", [], {}, "auto")["case_id"]
    with pytest.raises(ValueError):
        bot.agent_reply(cid, text)
    assert bot.agent_case(cid)["status"] == "open"


def test_reply_mask_close_and_length_boundary(ac_kb):
    """2000 字可回覆；寫入前遮罩，已 closed 不可再回。"""
    bot = assistant(ac_kb)
    cid = bot.customer_create_case("濾網", [], {}, "auto")["case_id"]
    text = "0900-000-123" + "甲" * (2000 - len("0900-000-123"))
    bot.agent_reply(cid, text)
    detail = bot.agent_case(cid)
    assert detail["status"] == "closed" and detail["reply"].startswith("[手機]")
    assert "0900-000-123" not in detail["reply"]
    with pytest.raises(ValueError):
        bot.agent_reply(cid, "再次回覆")


def test_unknown_case_keyerror(ac_kb):
    """不存在案件查閱與回覆皆 KeyError。"""
    bot = assistant(ac_kb)
    with pytest.raises(KeyError):
        bot.agent_case("missing")
    with pytest.raises(KeyError):
        bot.agent_reply("missing", "你好")


@pytest.mark.parametrize("q", ["冷氣冒煙", "冷氣退款"])
def test_resolved_refuses_urgent_direct(ac_kb, q):
    """安全與退款不可由前端聲稱已自解。"""
    bot = assistant(ac_kb)
    with pytest.raises(ValueError):
        bot.customer_resolved(q, [])


@pytest.mark.parametrize("viewed", ["FAQ-901", ["INT-901"], ["FAQ-902"], ["FAQ-903"], ["unknown"]])
def test_resolved_validates_viewed(ac_kb, viewed):
    """解決回報的 viewed 與建案共用公開有效限制。"""
    bot = assistant(ac_kb)
    with pytest.raises(ValueError):
        bot.customer_resolved("濾網", viewed)


def test_metrics_hand_calculated(ac_kb):
    """四次搜尋中 self 兩次、急件與人工各一；解決一次，所以 1/2 而非 1/4。"""
    bot = assistant(ac_kb)
    assert bot.metrics() == {"searches": 0, "resolved": 0, "cases": 0, "urgent_cases": 0,
                             "via": {"auto": 0, "find_agent": 0, "unresolved": 0}, "self_resolve_rate": None}
    for q in ("濾網", "暖房", "冷氣冒煙", "退款"):
        bot.customer_search(q)
    assert bot.customer_resolved("濾網", ["FAQ-901"]) == {"ok": True}
    for q, via in (("冷氣冒煙", "auto"), ("退款", "find_agent"), ("濾網", "unresolved")):
        bot.customer_create_case(q, [], {}, via)
    assert bot.metrics() == {"searches": 4, "resolved": 1, "cases": 3, "urgent_cases": 1,
                             "via": {"auto": 1, "find_agent": 1, "unresolved": 1}, "self_resolve_rate": 0.5}
