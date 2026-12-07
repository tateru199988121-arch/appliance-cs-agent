"""任務 52：依主管實跑問題，以照劇本模型驗證工具結果與回覆品質。"""
from unittest.mock import Mock

import pytest

from app.ac_service import AcAssistant
from llm.openai_client import OpenAILLM
from tests.test_ac_agent_loop import action
from tests.test_ac_card import article
from tests.test_ac_customer_chat import DAY, FALLBACK, RecordingModel


QUESTION = "QL-W28 冷氣開了很久都不冷"
QUERY = {"query": "冷氣不冷"}
REPLY = {"reply": "請先確認濾網。", "citations": ["FAQ-114"]}


def make_bot(tmp_path, model):
    article(tmp_path, "FAQ-114", body="冷氣不冷時請先確認濾網。", title="冷氣不冷處理")
    article(tmp_path, "INT-101", "internal", "冷氣案件須先核對派工規定。", title="客服處理規定")
    return AcAssistant(kb_dir=tmp_path, as_of=DAY, llm=model)


def create_case(bot):
    return bot.customer_create_case(QUESTION, [], {}, "find_agent")["case_id"]


@pytest.mark.parametrize("repeated", [["since", "symptom"], ["symptom", "since", "since"]])
def test_suggest_records_result_and_rejects_same_fields(tmp_path, repeated):
    """依據：本任務單「主管實跑問題」第 1 點；成功結果可見，同組欄位不得再次執行。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由固定結果加成功建議及 rejected 的完整 observations 斷言保留
    """
    model = RecordingModel(
        action("suggest_ask", {"keys": ["since", "symptom"]}),
        action("suggest_ask", {"keys": repeated}),
        action("search_internal", QUERY), action("search_public", QUERY), action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create_case(bot))
    expected = {"tool": "suggest_ask", "args": {"keys": ["since", "symptom"]},
                "result": {"recorded": ["symptom", "since"]}}
    prefetched = model.states[0]["observations"]
    assert [item["tool"] for item in prefetched] == ["search_public", "search_internal"]
    assert all(set(item) == {"tool", "args", "result"} for item in prefetched)
    assert model.states[0]["suggested_keys"] == []
    assert model.states[1]["observations"] == prefetched + [expected]
    assert model.states[1]["suggested_keys"] == ["symptom", "since"]
    assert model.states[2]["observations"] == prefetched + [expected, {
        "tool": "suggest_ask", "args": {"keys": repeated}, "rejected": "重複建議"}]
    assert result["suggest_ask"] == ["symptom", "since"]
    assert result["steps"][1]["detail"]["allowed"] is False
    assert result["steps"][1]["detail"]["reason_zh"] == "重複建議"
    assert result["stopped"] == "finish"


def test_different_suggestion_groups_and_run_state_are_independent(tmp_path):
    """依據：本任務單「主管實跑問題」第 1 點；僅擋相同組合，已建議欄位逐次累積且每輪重置。

    2026-12-01 任務 55 加「finish 前須查公開文章」後劇本多一步，為守 6 次上限改為三組建議（仍含一次重複）。
    """
    script = [action("suggest_ask", {"keys": keys})
              for keys in (["since"], ["symptom"], ["since"])]
    script += [action("search_public", QUERY), action("search_internal", QUERY),
               action("finish", {"reply": "", "citations": []})]
    model = RecordingModel(*(script + script))
    bot = make_bot(tmp_path, model)
    case_id = create_case(bot)
    for _ in range(2):
        result = bot.agent_run(case_id)
        assert [step["detail"]["allowed"] for step in result["steps"]] == [True, True, False, True, True, True]
        assert result["steps"][2]["detail"]["reason_zh"] == "重複建議"
    assert model.states[2]["suggested_keys"] == ["symptom", "since"]
    assert model.states[6]["suggested_keys"] == []


def test_finish_waits_for_internal_search_and_preserves_trace_reason(tmp_path):
    """依據：本任務單「主管實跑問題」第 2 點；內規已由程式查詢，補查公開後可直接完成。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由 test_finish_defense_rejects_without_successful_search[search_internal-尚未查內部規定] 與本測試的固定查詢及 trace 斷言保留
    """
    model = RecordingModel(action("search_public", QUERY), action("finish", REPLY),
                           action("search_internal", QUERY), action("finish", REPLY))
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
        "search_public", "search_internal", "search_public"]
    assert bot.agent_trace(case_id)["steps"][-4:] == result["program_steps"] + result["steps"]


def test_internal_search_is_required_for_each_run(tmp_path):
    """依據：本任務單「主管實跑問題」第 2 點；每次執行須重新查詢，不沿用前次內規結果。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由兩次 program_steps 的三類查詢與各次初始 observations 斷言保留
    """
    model = RecordingModel(action("search_internal", QUERY), action("search_public", QUERY),
                           action("finish", REPLY), action("search_public", QUERY),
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


def test_rejected_finish_still_consumes_six_call_budget(tmp_path, monkeypatch):
    """依據：本任務單「主管實跑問題」第 2 點；固定查詢後一次完成，查詢結果遺失時拒絕仍計額度。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由本測試的公開查詢結果遺失情境與 test_prefetch_does_not_consume_six_model_calls_and_allows_extra_queries 保留
    """
    from core import agent_loop

    model = RecordingModel(action("finish", REPLY),
                           *(action("search_public", QUERY) for _ in range(6)))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create_case(bot))
    assert result["stopped"] == "finish"
    assert len(model.states) == len(result["steps"]) == 1
    assert result["steps"][0]["detail"]["allowed"] is True
    assert result["steps"][0]["detail"]["reason_zh"] == ""
    assert result["reply"]["text"] == REPLY["reply"]

    run = agent_loop.run

    def lose_public_prefetch(llm, role, state, tools, max_calls):
        state["observations"] = [item for item in state["observations"]
                                 if item["tool"] != "search_public"]
        return run(llm, role, state, tools, max_calls)

    monkeypatch.setattr(agent_loop, "run", lose_public_prefetch)
    model = RecordingModel(action("finish", REPLY),
                           *(action("search_public", QUERY) for _ in range(6)))
    bot.llm = model
    result = bot.agent_run(create_case(bot))
    assert result["stopped"] == "max_calls"
    assert len(model.states) == len(result["steps"]) == 6
    assert [step["detail"]["allowed"] for step in result["steps"]] == [False] + [True] * 5
    assert result["steps"][0]["detail"]["reason_zh"] == "尚未查公開文章"
    assert model.states[1]["observations"][-1] == {
        "tool": "finish", "args": REPLY, "rejected": "尚未查公開文章"}
    assert result["reply"]["text"] == ""


@pytest.mark.parametrize("text", ["若有These異常，請找客服。", "請先check濾網。", "請確認ABC狀況。",
                                  "請確認FAQ-114These狀況。"])
def test_customer_english_words_use_fallback(tmp_path, text):
    """依據：本任務單「主管實跑問題」第 3 點；三個以上英文字母由程式擋下並改備案。"""
    model = RecordingModel(action("search_public", QUERY),
                           action("answer", {"text": text, "citations": ["FAQ-114"]}))
    bot = make_bot(tmp_path, model)
    result = bot.customer_chat(None, QUESTION)
    assert result["text"] == FALLBACK
    assert [item["doc_id"] for item in result["articles"]] == ["FAQ-114"]
    steps = bot._conversations[result["conversation_id"]]["steps"]
    assert steps[-1]["detail"]["allowed"] is False
    assert "含英文字詞" in steps[-1]["detail"]["reason_zh"]


@pytest.mark.parametrize("text", ["請依 QL-W28 的 FAQ-114 確認濾網。",
                                  "請依QL-ABC28與FAQ-114確認濾網。", "請確認AB燈號。"])
def test_customer_model_document_ids_and_short_letters_are_allowed(tmp_path, text):
    """依據：本任務單「主管實跑問題」第 3 點；型號、文件代號與未滿三字母不誤擋。"""
    model = RecordingModel(action("search_public", QUERY),
                           action("answer", {"text": text, "citations": ["FAQ-114"]}))
    result = make_bot(tmp_path, model).customer_chat(None, QUESTION)
    assert result["text"] == text


@pytest.mark.parametrize("text,warning", [("若有These異常，請找客服。", True),
                                         ("請依QL-ABC28的FAQ-114確認濾網。", False)])
def test_agent_english_warning_keeps_draft(tmp_path, text, warning):
    """依據：本任務單「主管實跑問題」第 3 點；客服保留含英文草稿並提醒，代號不提醒。"""
    model = RecordingModel(action("search_internal", QUERY), action("search_public", QUERY),
                           action("finish", {"reply": text, "citations": ["FAQ-114"]}))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create_case(bot))
    assert result["stopped"] == "finish"
    assert result["reply"]["text"] == text
    assert ("含英文字詞，請確認" in result["reply"]["notes"]) is warning


def test_next_action_prompt_includes_quality_rules():
    """依據：本任務單「主管實跑問題」第 1、2、3 點；真模型提示詞也說明結果、內規與用語。"""
    model = OpenAILLM(Mock(), "假模型")
    model._request = Mock(return_value={})
    model.next_action("agent", {}, [])
    prompt = model._request.call_args.args[0]
    assert "每個工具的結果都在 observations" in prompt
    assert "不要重複呼叫已經成功的工具" in prompt
    assert "客服端在 finish 前要查內部規定" in prompt
    assert "所有文字只用繁體中文，不夾英文單字（型號、代碼除外）" in prompt
