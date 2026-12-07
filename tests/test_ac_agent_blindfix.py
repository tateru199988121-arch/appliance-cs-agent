"""任務 55：以照劇本假模型重現兩項真實模型盲測問題。"""
import pytest

from app.ac_service import AcAssistant
from tests.test_ac_agent_loop import action
from tests.test_ac_card import article
from tests.test_ac_customer_chat import DAY, FALLBACK, FAILURE, RecordingModel


QUESTION = "QL-W28 冷氣開了很久都不冷"
QUERY = {"query": "冷氣不冷"}
REPLY = {"reply": "請先確認濾網。", "citations": ["FAQ-114"]}
BAD_ANSWER = action("answer", {"text": "可以免費處理。", "citations": ["FAQ-114"]})


def make_bot(tmp_path, model):
    article(tmp_path, "FAQ-114", body="冷氣不冷時請先確認濾網。", title="冷氣不冷處理")
    article(tmp_path, "FAQ-119", body="保固自購買日起算二十四個月。", title="保固期限說明")
    article(tmp_path, "INT-101", "internal", "冷氣案件須先核對派工規定。", title="客服處理規定")
    return AcAssistant(kb_dir=tmp_path, as_of=DAY, llm=model)


def create_case(bot):
    return bot.customer_create_case(QUESTION, [], {}, "find_agent")["case_id"]


def test_finish_waits_for_public_search_even_after_internal_search(tmp_path):
    """依據：任務 55 盲測發現第 1 點；公開查詢已由程式完成，補查內規後可直接完成。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由 test_finish_defense_rejects_without_successful_search[search_public-尚未查公開文章] 與本測試的固定查詢及 trace 斷言保留
    """
    model = RecordingModel(action("search_internal", QUERY), action("finish", REPLY),
                           action("search_public", QUERY), action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    case_id = create_case(bot)
    result = bot.agent_run(case_id)
    assert result["stopped"] == "finish"
    assert result["reply"]["text"] == REPLY["reply"]
    assert [step["detail"]["allowed"] for step in result["steps"]] == [True, True]
    assert result["steps"][1]["detail"]["tool"] == "finish"
    assert result["steps"][1]["detail"]["reason_zh"] == ""
    assert [step["detail"]["tool"] for step in result["program_steps"]] == [
        "search_public", "search_internal"]
    assert [item["tool"] for item in model.states[1]["observations"]] == [
        "search_public", "search_internal", "search_internal"]
    assert bot.agent_trace(case_id)["steps"][-4:] == result["program_steps"] + result["steps"]


def test_both_searches_missing_prioritizes_public_then_internal_reason(tmp_path, monkeypatch):
    """依據：任務 55 盲測發現第 1 點；固定查詢滿足 finish，結果遺失時仍先報公開再報內規。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由本測試的雙查詢結果遺失情境與 test_finish_defense_rejects_without_successful_search 保留
    """
    from core import agent_loop

    model = RecordingModel(action("finish", REPLY), action("search_public", QUERY),
                           action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create_case(bot))
    assert result["stopped"] == "finish"
    assert result["reply"]["text"] == REPLY["reply"]
    assert [step["detail"]["allowed"] for step in result["steps"]] == [True]
    assert [step["detail"]["reason_zh"] for step in result["steps"]] == [""]
    assert [item["tool"] for item in model.states[0]["observations"]] == [
        "search_public", "search_internal"]

    run = agent_loop.run

    def lose_prefetch(llm, role, state, tools, max_calls):
        state["observations"] = []
        return run(llm, role, state, tools, max_calls)

    monkeypatch.setattr(agent_loop, "run", lose_prefetch)
    model = RecordingModel(action("finish", REPLY), action("search_public", QUERY),
                           action("finish", REPLY))
    bot.llm = model
    result = bot.agent_run(create_case(bot))
    assert result["stopped"] == "invalid"
    assert result["reply"]["text"] == ""
    assert [step["detail"]["reason_zh"] for step in result["steps"]] == [
        "尚未查公開文章", "", "尚未查內部規定"]
    assert [step["detail"]["allowed"] for step in result["steps"]] == [False, True, False]
    assert model.states[1]["observations"] == [
        {"tool": "finish", "args": REPLY, "rejected": "尚未查公開文章"}]
    assert [item["tool"] for item in model.states[2]["observations"]] == ["finish", "search_public"]
    assert all("result" not in item for item in model.states[2]["observations"]
               if item["tool"] == "finish")


def test_public_search_required_on_each_agent_run(tmp_path):
    """依據：任務 55 盲測發現第 1 點；每次執行須重新查詢，不沿用前次公開結果。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由兩次 program_steps 的三類查詢與各次初始 observations 斷言保留
    """
    model = RecordingModel(action("search_public", QUERY), action("search_internal", QUERY),
                           action("finish", REPLY), action("search_internal", QUERY),
                           action("finish", REPLY), action("finish", REPLY))
    article(tmp_path, "TKT-101", "ticket", "冷氣不冷舊案曾檢查濾網。", title="冷氣不冷舊案")
    bot = make_bot(tmp_path, model)
    case_id = create_case(bot)
    first = bot.agent_run(case_id)
    assert first["stopped"] == "finish"
    result = bot.agent_run(case_id)
    assert result["stopped"] == "finish"
    assert result["reply"]["text"] == REPLY["reply"]
    assert [step["detail"]["allowed"] for step in result["steps"]] == [True, True]
    assert all(step["detail"]["reason_zh"] == "" for step in result["steps"])
    for output, state in ((first, model.states[0]), (result, model.states[3])):
        assert [step["detail"]["tool"] for step in output["program_steps"]] == [
            "search_public", "search_internal", "search_tickets"]
        assert [item["tool"] for item in state["observations"]] == [
            "search_public", "search_internal", "search_tickets"]
        assert all("result" in item for item in state["observations"])


@pytest.mark.parametrize("purchase_date,last_day,status", [
    ("2025-01-10", "2027-01-09", "在"),
    ("2024-02-29", "2026-02-28", "已超過"),
])
@pytest.mark.parametrize("search_public", [False, True])
def test_rejected_answer_keeps_computed_warranty_and_faq(tmp_path, purchase_date, last_day, status,
                                                       search_public):
    """依據：任務 55 盲測發現第 2 點；不論本輪有無公開搜尋，拒絕答案仍回傳程式保固句。"""
    script = [action("check_warranty", {"purchase_date": purchase_date})]
    if search_public:
        script.append(action("search_public", QUERY))
    model = RecordingModel(*script, BAD_ANSWER)
    bot = make_bot(tmp_path, model)
    result = bot.customer_chat(None, QUESTION)
    assert result["type"] == "answer"
    assert result["text"] == (
        f"依購買日 {purchase_date} 計算，保固到 {last_day}，目前{status}期限；"
        "在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。" + FALLBACK)
    assert "FAQ-119" in [item["doc_id"] for item in result["articles"]]
    if search_public:
        assert "FAQ-114" in [item["doc_id"] for item in result["articles"]]
    assert len(model.states) == len(script) + 1
    assert bot._conversations[result["conversation_id"]]["steps"][-1]["detail"]["allowed"] is False


@pytest.mark.parametrize("ending", ["max_calls", "invalid", "llm_error"])
def test_agent_failure_fallback_keeps_successful_warranty(tmp_path, ending):
    """依據：任務 55 盲測發現第 2 點；呼叫上限、不合格或模型錯誤的備案均保留保固結果。"""
    endings = {
        "max_calls": [action("search_public", QUERY)] * 3,
        "invalid": [action("search_internal", QUERY)] * 2,
        "llm_error": [],
    }
    model = RecordingModel(action("check_warranty", {"purchase_date": "2025-01-10"}),
                           *endings[ending])
    bot = make_bot(tmp_path, model)
    result = bot.customer_chat(None, QUESTION)
    assert result["text"] == (
        "依購買日 2025-01-10 計算，保固到 2027-01-09，目前在期限；"
        "在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。" + FALLBACK)
    assert "FAQ-119" in [item["doc_id"] for item in result["articles"]]


def test_warranty_fallback_uses_success_from_previous_turn_only_in_same_conversation(tmp_path):
    """依據：任務 55 盲測發現第 2 點；跨輪保留成功結果，後續 error 不覆蓋且新對話不沿用。"""
    model = RecordingModel(action("check_warranty", {"purchase_date": "2025-01-10"}),
                           action("ask_customer", {"keys": ["since"]}),
                           action("check_warranty", {"purchase_date": "2027-01-01"}),
                           action("search_public", QUERY), BAD_ANSWER,
                           action("search_public", QUERY), BAD_ANSWER)
    bot = make_bot(tmp_path, model)
    first = bot.customer_chat(None, QUESTION)
    assert first["type"] == "ask"
    second = bot.customer_chat(first["conversation_id"], "昨天開始")
    assert second["text"] == (
        "依購買日 2025-01-10 計算，保固到 2027-01-09，目前在期限；"
        "在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。" + FALLBACK)
    assert "FAQ-119" in [item["doc_id"] for item in second["articles"]]
    separate = bot.customer_chat(None, QUESTION)
    assert separate["text"] == FALLBACK
    assert "FAQ-119" not in [item["doc_id"] for item in separate["articles"]]


@pytest.mark.parametrize("purchase_date", [None, "2027-01-01"])
def test_fallback_without_successful_warranty_keeps_original_text(tmp_path, purchase_date):
    """依據：任務 55 盲測發現第 2 點；沒查保固或只有 error，備案維持原句且不加保固文章。"""
    script = [] if purchase_date is None else [action("check_warranty", {"purchase_date": purchase_date})]
    model = RecordingModel(*script, action("search_public", QUERY), BAD_ANSWER)
    bot = make_bot(tmp_path, model)
    result = bot.customer_chat(None, QUESTION)
    assert result["type"] == "answer"
    assert result["text"] == FALLBACK
    assert [item["doc_id"] for item in result["articles"]] == ["FAQ-114"]


def test_failure_without_warranty_keeps_original_text(tmp_path):
    """依據：任務 55 盲測發現第 2 點；沒有保固結果且模型錯誤，仍用原本的失敗備案。"""
    bot = make_bot(tmp_path, RecordingModel())
    result = bot.customer_chat(None, QUESTION)
    assert result["text"] == FAILURE
    assert result["type"] == "handoff" and result["articles"] == []
