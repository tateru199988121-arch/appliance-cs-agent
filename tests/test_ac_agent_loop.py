"""任務47 E1：期望值依任務單手算，假工具不實作產品功能。

E1 未定工具描述格式；本檔採 name、parameters（JSON Schema）、execute、terminal。
核心匯入放 fixture，避免尚缺模組讓 E2/E3 整批無法收集。
"""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest


class ScriptedModel:
    def __init__(self, *actions):
        self.actions = iter(actions)
        self.states = []
        self.roles = []
        self.tool_lists = []

    def next_action(self, role, state, tools):
        self.roles.append(role)
        self.states.append(deepcopy(state))
        self.tool_lists.append(deepcopy(tools))
        return deepcopy(next(self.actions))


class RepeatingModel(ScriptedModel):
    def __init__(self, action):
        super().__init__()
        self.action = action

    def next_action(self, role, state, tools):
        self.roles.append(role)
        self.states.append(deepcopy(state))
        return deepcopy(self.action)


class RaisingModel:
    def next_action(self, role, state, tools):
        raise RuntimeError("離線假模型故障")


def action(tool, args, why="依劇本選工具"):
    return {"tool": tool, "args": args, "why": why}


@pytest.fixture
def run_loop():
    from core.agent_loop import run
    return run


@pytest.fixture
def toolbox():
    search = Mock(return_value=[{"doc_id": "FAQ-TEST", "title": "濾網保養", "body": "請確認濾網。"}])
    finish = Mock(return_value=None)
    tools = [
        {"name": "search_public", "parameters": {
            "type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 300}},
            "required": ["query"], "additionalProperties": False},
         "execute": search, "terminal": False},
        {"name": "finish", "parameters": {
            "type": "object", "properties": {
                "reply": {"type": "string"}, "citations": {"type": "array", "items": {"type": "string"}}},
            "required": ["reply", "citations"], "additionalProperties": False},
         "execute": finish, "terminal": True},
    ]
    return tools, search, finish


def state():
    return {"messages": ["濾網保養"], "fields": {}, "category_zh": "使用方式", "observations": []}


def test_search_then_finish(run_loop, toolbox):
    """依據：E1「結果加入 state[observations]，直到呼叫終止工具」；兩次合法呼叫後 finish，final 原樣保存。"""
    tools, search, _ = toolbox
    final = {"reply": "請確認濾網。", "citations": ["FAQ-TEST"]}
    model = ScriptedModel(action("search_public", {"query": "濾網"}), action("finish", final))
    result = run_loop(model, "agent", state(), tools, 6)
    assert result.stopped == "finish"
    assert result.final == final
    assert len(result.steps) == 2
    assert [s["detail"]["allowed"] for s in result.steps] == [True, True]
    assert search.call_count == 1
    assert model.roles == ["agent", "agent"]
    assert model.states[0]["observations"] == []
    assert "FAQ-TEST" in json.dumps(model.states[1]["observations"], ensure_ascii=False)


def test_disallowed_tools_never_execute_and_two_invalid_stop(run_loop, toolbox):
    """依據：E1「tool 不在該端清單」「累計2次不合格」；私有工具兩次被拒，任何工具皆未執行。"""
    tools, search, finish = toolbox
    forbidden = Mock()
    model = RepeatingModel(action("search_internal", {"query": "濾網"}))
    # 假模型持有函式仍不能把函式帶入授權清單。
    model.search_internal = forbidden
    result = run_loop(model, "customer", state(), tools[:1], 4)
    assert result.stopped == "invalid" and result.final is None
    assert len(result.steps) == len(model.states) == 2
    for step in result.steps:
        assert step["detail"]["allowed"] is False
        assert step["detail"]["reason_zh"] == "不允許的工具"
    forbidden.assert_not_called()
    search.assert_not_called()
    finish.assert_not_called()


@pytest.mark.parametrize("args", [{"query": 123}, {"query": ""}, {"query": "甲" * 301}, [], None])
def test_invalid_args_not_executed(run_loop, toolbox, args):
    """依據：E1「args不是dict或欄位型別、值不符」及query 1～300字；錯誤參數不得執行。"""
    tools, search, _ = toolbox
    result = run_loop(RepeatingModel(action("search_public", args)), "customer", state(), tools[:1], 4)
    assert result.stopped == "invalid"
    assert len(result.steps) == 2
    assert all(s["detail"]["allowed"] is False and s["detail"]["reason_zh"] == "參數不正確"
               for s in result.steps)
    search.assert_not_called()


@pytest.mark.parametrize("model", [RaisingModel(), ScriptedModel("不是dict"), ScriptedModel(None), ScriptedModel([])])
def test_model_error_stops(run_loop, toolbox, model):
    """依據：E1「next_action拋例外或回傳非dict」；均直接llm_error且不執行工具。"""
    tools, search, finish = toolbox
    result = run_loop(model, "agent", state(), tools, 6)
    assert result.stopped == "llm_error" and result.final is None
    search.assert_not_called()
    finish.assert_not_called()


def test_call_budget_stops_at_limit(run_loop, toolbox):
    """依據：E1 run的max_calls停止條件；限三次即只執行三次，不能第4次才檢查。"""
    tools, search, _ = toolbox
    model = RepeatingModel(action("search_public", {"query": "濾網"}))
    result = run_loop(model, "agent", state(), tools, 3)
    assert result.stopped == "max_calls" and result.final is None
    assert len(result.steps) == len(model.states) == search.call_count == 3


@pytest.mark.parametrize("why,expected", [(123, ""), ("聯絡 0912-345-678", "聯絡 [手機]")],
                         ids=["why-not-string", "masked-phone"])
def test_step_shape_mask_and_result_ids(run_loop, toolbox, why, expected):
    """依據：E1「每步記D格式」「args、why經mask」「why非字串改空字串」；手機遮罩且結果只列id。"""
    tools, _, _ = toolbox
    model = ScriptedModel(action("search_public", {"query": "濾網 0912-345-678"}, why))
    result = run_loop(model, "agent", state(), tools, 1)
    assert len(result.steps) == 1
    step = result.steps[0]
    assert set(step) == {"step", "label_zh", "detail", "ms"}
    assert step["step"] == "agent_tool" and step["label_zh"] == "AI 選擇工具"
    assert type(step["ms"]) is int and step["ms"] >= 0
    assert step["detail"] == {"role": "agent", "tool": "search_public",
                              "args": {"query": "濾網 [手機]"}, "why": expected,
                              "allowed": True, "reason_zh": "", "result_ids": ["FAQ-TEST"]}
    assert "0912-345-678" not in json.dumps(result.steps, ensure_ascii=False)
