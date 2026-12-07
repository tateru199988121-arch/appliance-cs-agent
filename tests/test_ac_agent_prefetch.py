"""任務 57：固定檢索與被拒動作回饋，使用離線假模型驗收。"""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.ac_llm import AcOfflineLLM
from app.ac_service import AcAssistant, URGENT_MESSAGE
from core import agent_loop
from llm.offline import OfflineLLM
from llm.openai_client import OpenAILLM
from tests.test_ac_agent_loop import action
from tests.test_ac_card import article
from tests.test_ac_customer_chat import DAY, RecordingModel


QUESTION = "QL-W28 冷氣不冷，聯絡 0912-345-678"
SEARCHES = ["search_public", "search_internal", "search_tickets"]
REPLY = {"reply": "請先確認濾網。", "citations": ["FAQ-PUBLIC"]}


def make_bot(tmp_path, model, *, ticket=True):
    article(tmp_path, "FAQ-PUBLIC", body="冷氣不冷時請確認濾網。", title="冷氣不冷處理")
    article(tmp_path, "INT-RULE", "internal", "冷氣不冷案件應核對處理規定。", title="冷氣處理規定")
    if ticket:
        article(tmp_path, "TKT-CASE", "ticket", "冷氣不冷的舊案件曾確認濾網。", title="冷氣舊案")
    return AcAssistant(kb_dir=tmp_path, as_of=DAY, llm=model, trace_dir=tmp_path / "trace")


def create(bot, question=QUESTION, values=None):
    return bot.customer_create_case(question, [], values or {}, "find_agent")["case_id"]


def test_prefetch_writes_three_trace_steps_separate_from_agent_steps(tmp_path):
    model = RecordingModel(action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    case_id = create(bot)
    before = bot.agent_trace(case_id)["steps"]
    result = bot.agent_run(case_id)
    assert result["stopped"] == "finish"
    assert result["reply"]["text"] == REPLY["reply"]
    assert [s["detail"]["tool"] for s in result["program_steps"]] == SEARCHES
    assert [s["detail"]["result_ids"] for s in result["program_steps"]] == [
        ["FAQ-PUBLIC"], ["INT-RULE"], ["TKT-CASE"]]
    for step in result["program_steps"]:
        assert set(step) == {"step", "label_zh", "detail", "ms"}
        assert step["step"] == "program_tool" and step["label_zh"] == "程式固定查詢"
        assert set(step["detail"]) == {"tool", "args", "result_ids"}
        assert type(step["ms"]) is int and step["ms"] >= 0
    assert [s["detail"]["tool"] for s in result["steps"]] == ["finish"]
    assert all(s["step"] == "agent_tool" for s in result["steps"])
    assert bot.agent_trace(case_id)["steps"] == before + result["program_steps"] + result["steps"]
    ledger = [json.loads(line) for line in (tmp_path / "trace/trace.jsonl").read_text().splitlines()]
    assert [{k: v for k, v in row.items() if k != "case_id"} for row in ledger[-4:]] == (
        result["program_steps"] + result["steps"])
    assert "0912-345-678" not in json.dumps([result, model.states, ledger], ensure_ascii=False)


def test_prefetch_does_not_consume_six_model_calls_and_allows_extra_queries(tmp_path):
    model = RecordingModel(repeat=action("search_public", {"query": "模型補查濾網"}))
    bot = make_bot(tmp_path, model)
    case_id = create(bot)
    bot.retriever.search = Mock(wraps=bot.retriever.search)
    result = bot.agent_run(case_id)
    assert result["stopped"] == "max_calls"
    assert len(result["program_steps"]) == 3
    assert len(result["steps"]) == len(model.states) == 6
    assert bot.retriever.search.call_count == 9
    assert all(s["detail"]["allowed"] for s in result["steps"])
    assert all(s["detail"]["args"] == {"query": "模型補查濾網"} for s in result["steps"])
    assert set(SEARCHES) <= {t["name"] for t in model.tool_lists[0]}


def test_first_model_state_contains_three_prefetch_results(tmp_path):
    model = RecordingModel(action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create(bot))
    observations = model.states[0]["observations"]
    assert [item["tool"] for item in observations] == SEARCHES
    assert [item["result"][0]["doc_id"] for item in observations] == [
        "FAQ-PUBLIC", "INT-RULE", "TKT-CASE"]
    assert all(set(item) == {"tool", "args", "result"} for item in observations)
    assert [item["args"] for item in observations] == [
        step["detail"]["args"] for step in result["program_steps"]]


@pytest.mark.parametrize("symptom", ["冷氣不冷", "冷氣不冷" * 100], ids=["short-query", "over-300-chars"])
def test_prefetch_query_matches_agent_card_including_nonempty_fields(tmp_path, symptom):
    model = RecordingModel(action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    case_id = create(bot, values={"purchase_date": "2025-01-10", "symptom": symptom,
                                 "since": "   "})
    bot.retriever.search = Mock(wraps=bot.retriever.search)
    bot.agent_card(case_id)
    card_queries = [call.args[0] for call in bot.retriever.search.call_args_list]
    bot.retriever.search.reset_mock()
    result = bot.agent_run(case_id)
    program_queries = [call.args[0] for call in bot.retriever.search.call_args_list]
    assert program_queries == card_queries
    assert len(program_queries) == 3
    assert all(query == "QL-W28 冷氣不冷，聯絡 [手機] QL-W28 2025-01-10 " + symptom
               for query in program_queries)
    assert all(step["detail"]["args"] == {"query": card_queries[0]}
               for step in result["program_steps"])


def test_no_ticket_documents_only_prefetches_public_and_internal(tmp_path):
    model = RecordingModel(action("finish", REPLY))
    bot = make_bot(tmp_path, model, ticket=False)
    result = bot.agent_run(create(bot))
    assert result["stopped"] == "finish"
    assert [s["detail"]["tool"] for s in result["program_steps"]] == SEARCHES[:2]
    assert [item["tool"] for item in model.states[0]["observations"]] == SEARCHES[:2]


def test_customer_sees_rejection_with_masked_args_in_next_state(tmp_path):
    args = {"query": "冷氣不冷 0912-345-678"}
    model = RecordingModel(action("search_internal", args),
                           action("search_public", {"query": "冷氣不冷"}),
                           action("answer", {"text": REPLY["reply"], "citations": REPLY["citations"]}))
    bot = make_bot(tmp_path, model)
    result = bot.customer_chat(None, QUESTION)
    assert model.states[1]["observations"] == [{
        "tool": "search_internal", "args": {"query": "冷氣不冷 [手機]"}, "rejected": "不允許的工具"}]
    assert result["type"] == "answer" and result["text"] == REPLY["reply"]


@pytest.mark.parametrize("bad_tool,bad_args", [
    ("search_public", {"query": ""}),
    ("check_warranty", {"purchase_date": "2025-13-01"}),
])
def test_customer_fallback_handles_rejected_search_or_warranty(tmp_path, bad_tool, bad_args):
    model = RecordingModel(action(bad_tool, bad_args), action("search_public", {"query": "冷氣不冷"}),
                           action("answer", {"text": "可以免費處理。", "citations": ["FAQ-PUBLIC"]}))
    bot = make_bot(tmp_path, model)
    result = bot.customer_chat(None, QUESTION)
    assert model.states[1]["observations"] == [{
        "tool": bad_tool, "args": bad_args, "rejected": "參數不正確"}]
    assert result["type"] == "answer"
    assert result["text"] == "請參考下方文章；若沒解決，隨時找客服。"
    assert [doc["doc_id"] for doc in result["articles"]] == ["FAQ-PUBLIC"]


def test_agent_sees_duplicate_suggestion_reason_in_next_state(tmp_path):
    args = {"keys": ["since", "symptom"]}
    model = RecordingModel(action("suggest_ask", args), action("suggest_ask", args),
                           action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create(bot))
    assert model.states[2]["observations"][-1] == {
        "tool": "suggest_ask", "args": args, "rejected": "重複建議"}
    assert result["steps"][1]["detail"]["reason_zh"] == "重複建議"
    assert result["steps"][1]["detail"]["allowed"] is False
    assert result["stopped"] == "finish"


@pytest.mark.parametrize("missing,reason", [("search_public", "尚未查公開文章"),
                                           ("search_internal", "尚未查內部規定")])
def test_finish_defense_rejects_without_successful_search(tmp_path, monkeypatch, missing, reason):
    model = RecordingModel(action("finish", REPLY), action(missing, {"query": "冷氣不冷"}),
                           action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    run = agent_loop.run

    def lose_prefetch(llm, role, state, tools, max_calls):
        state["observations"] = [item for item in state["observations"] if item["tool"] != missing]
        state["observations"].append({"tool": missing, "args": {"query": ""}, "rejected": "參數不正確"})
        return run(llm, role, state, tools, max_calls)

    monkeypatch.setattr(agent_loop, "run", lose_prefetch)
    result = bot.agent_run(create(bot))
    assert result["stopped"] == "finish"
    assert result["steps"][0]["detail"]["reason_zh"] == reason
    assert model.states[1]["observations"][-1] == {"tool": "finish", "args": REPLY, "rejected": reason}


def test_urgent_case_skips_model_and_prefetch(tmp_path):
    """急件使用固定安全回覆，略過模型與固定查詢。

    2026-12-01 任務 66 雙按鈕：trace 僅追加 urgent_fixed，保留零模型呼叫與零查詢驗證。
    """
    model = RecordingModel(repeat=action("search_public", {"query": "冷氣"}))
    bot = make_bot(tmp_path, model)
    case_id = create(bot, "冷氣漏水，水滴到旁邊的插座")
    before = bot.agent_trace(case_id)
    bot.retriever.search = Mock(wraps=bot.retriever.search)
    result = bot.agent_run(case_id)
    assert result["stopped"] == "urgent"
    assert result["reply"]["text"] == URGENT_MESSAGE + "客服會盡快與您聯繫確認狀況。"
    assert result["program_steps"] == result["steps"] == []
    assert model.states == []
    bot.retriever.search.assert_not_called()
    after = bot.agent_trace(case_id)
    assert after["steps"][:-1] == before["steps"]
    assert after["steps"][-1]["step"] == "urgent_fixed"
    assert not any(step["step"] in {"program_tool", "agent_tool"} for step in after["steps"])


def test_offline_agent_uses_prefetch_then_suggests_and_finishes(tmp_path):
    bot = make_bot(tmp_path, AcOfflineLLM(OfflineLLM()))
    result = bot.agent_run(create(bot))
    assert [s["detail"]["tool"] for s in result["steps"]] == ["suggest_ask", "finish"]
    assert result["stopped"] == "finish"
    assert result["reply"]["citations"] == ["FAQ-PUBLIC"]


def test_offline_decisions_ignore_rejected_searches():
    model = AcOfflineLLM(OfflineLLM())
    state = {"messages": ["冷氣不冷"], "fields": {"model": "QL-W28"},
             "observations": [{"tool": "search_public", "args": {"query": ""}, "rejected": "參數不正確"}]}
    for role in ("customer", "agent"):
        assert model.next_action(role, deepcopy(state), [])["tool"] == "search_public"


def test_prompt_explains_rejected_observations():
    model = OpenAILLM(Mock(), "假模型")
    model._request = Mock(return_value={})
    model.next_action("agent", {}, [])
    assert "observations 裡 rejected 表示上一個動作被程式擋下，請依理由改做別的事，不要重送同樣動作" in (
        model._request.call_args.args[0])


def test_agent_panel_handles_program_tool_steps():
    """面板呈現固定查詢工具與結果，並維持淡色樣式。

    2026-12-01 任務 66 雙按鈕：驗證「程式固定查詢：」新格式，列文字不得重複拼接標籤。
    """
    source = (Path(__file__).resolve().parents[1] / "app/ac_agent.html").read_text(encoding="utf-8")
    assert "case 'program_tool':" in source
    assert "'程式固定查詢：' + detail.tool + ' → 取得 '" in source
    assert "if (step.step === 'program_tool') row.className = 'muted'" in source
    row = next(line for line in source.splitlines() if "row.textContent =" in line)
    assert "traceDescription(step)" in row
    assert "step.label_zh" not in row
