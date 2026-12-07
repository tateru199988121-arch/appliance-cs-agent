"""任務 69：日期預填與顧客追問上限後的轉客服行為。"""
from copy import deepcopy

import pytest

from app.ac_service import AcAssistant
from core.ac_triage import prefill
from core.models import Classification


HANDOFF = "已記下您提供的資料，接下來由客服協助確認。"
LIMIT_REASON = "已追問兩次，不再追問"
FAILURE = "這個問題需要客服協助確認，已為您準備轉客服，請確認下方資料。"  # 2026-12-02 老闆實測：原句讓顧客以為系統壞掉


def action(tool, **args):
    return {"tool": tool, "args": args, "why": "依劇本測試"}


class ScriptModel:
    def __init__(self, *actions):
        self.actions = iter(actions)
        self.states = []

    def classify(self, question):
        return Classification("troubleshooting")

    def next_action(self, role, state, tools):
        self.states.append(deepcopy(state))
        return deepcopy(next(self.actions))


@pytest.mark.parametrize("text,expected", [
    ("20250110", {"purchase_date": "2025-01-10"}),
    ("2025年1月10日", {"purchase_date": "2025-01-10"}),
    ("QL-W28 20250110", {"model": "QL-W28", "purchase_date": "2025-01-10"}),
    ("購買日20250110。", {"purchase_date": "2025-01-10"}),
    ("20240229", {"purchase_date": "2024-02-29"}),
    ("2024年2月29日", {"purchase_date": "2024-02-29"}),
    ("20261340", {}),
    ("20250229", {}),
    ("2025年2月29日", {}),
    ("2026年13月40日", {}),
    ("20250431", {}),
    ("20250010", {}),
    ("20250100", {}),
    ("0912345678", {}),
    ("120250110", {}),
    ("202501101", {}),
    ("20261340 20250110", {"purchase_date": "2025-01-10"}),
])
def test_prefill_compact_and_chinese_dates(text, expected):
    assert prefill(text) == expected


def after_two_asks(*third_turn):
    model = ScriptModel(action("ask_customer", keys=["model"]),
                        action("ask_customer", keys=["purchase_date"]), *third_turn)
    bot = AcAssistant(llm=model)
    first = bot.customer_chat(None, "冷氣打開了不會冷")
    second = bot.customer_chat(first["conversation_id"], "QL-W28")
    assert first["type"] == second["type"] == "ask"
    return bot, model, first["conversation_id"]


def assert_limit_handoff(result):
    assert result["type"] == "handoff"
    assert result["text"] == HANDOFF
    assert result["articles"] == []
    assert result["fields"] == [
        {"key": "model", "label": "型號", "optional": False, "value": "QL-W28"},
        {"key": "purchase_date", "label": "購買日期", "optional": False, "value": "2025-01-10"},
        {"key": "symptom", "label": "異常現象", "optional": False, "value": ""},
        {"key": "since", "label": "開始時間", "optional": False, "value": ""},
        {"key": "code", "label": "顯示代碼（選填）", "optional": True, "value": ""},
    ]


@pytest.mark.parametrize("ending", [
    action("handoff", reason="交客服"),
    action("ask_customer", keys=["since"]),
    action("answer", text="請確認濾網。", citations=["FAQ-101"]),
    None,
])
def test_third_ask_reason_and_handoff_even_if_model_finishes_or_fails(ending):
    bot, model, cid = after_two_asks(action("ask_customer", keys=["since"]), ending)
    result = bot.customer_chat(cid, "20250110")
    asks = [step["detail"] for step in bot._conversations[cid]["steps"]
            if step["step"] == "agent_tool" and step["detail"]["tool"] == "ask_customer"]
    assert [step["allowed"] for step in asks[:3]] == [True, True, False]
    assert asks[2]["reason_zh"] == LIMIT_REASON
    assert model.states[-1]["observations"][-1]["rejected"] == LIMIT_REASON
    assert_limit_handoff(result)


@pytest.mark.parametrize("third_turn", [
    [action("search_internal", query="冷氣")] * 2,
    [action("search_public", query="冷氣不冷")] * 4,
    [action("search_public", query="冷氣不冷")] * 3 + [action("ask_customer", keys=["since"])],
])
def test_invalid_or_max_calls_after_two_asks_hands_off(third_turn):
    bot, _, cid = after_two_asks(*third_turn)
    assert_limit_handoff(bot.customer_chat(cid, "20250110"))


@pytest.mark.parametrize("checked_in_previous_turn", [False, True])
def test_followup_handoff_takes_priority_over_warranty_fallback(checked_in_previous_turn):
    check = action("check_warranty", purchase_date="2025-01-10")
    third_turn = [action("ask_customer", keys=["since"])] * 2
    if not checked_in_previous_turn:
        third_turn.insert(0, check)
    bot, _, cid = after_two_asks(*third_turn)
    if checked_in_previous_turn:
        bot.llm = ScriptModel(check, action("handoff", reason="交客服"), *third_turn)
        bot.customer_chat(cid, "20250110")
    result = bot.customer_chat(cid, "20250110")
    assert bot._conversations[cid]["warranty"] is not None
    assert_limit_handoff(result)


@pytest.mark.parametrize("ask_count,third_turn", [
    (0, [action("search_internal", query="冷氣")] * 2),
    (1, [action("search_public", query="冷氣不冷")] * 4),
    (2, [None]),
])
def test_other_stopped_cases_keep_existing_failure(ask_count, third_turn):
    model = ScriptModel(*([action("ask_customer", keys=["since"])] * ask_count), *third_turn)
    bot = AcAssistant(llm=model)
    cid = None
    for _ in range(ask_count):
        asked = bot.customer_chat(cid, "冷氣不冷 QL-W28")
        assert asked["type"] == "ask"
        cid = asked["conversation_id"]
    result = bot.customer_chat(cid, "冷氣不冷 QL-W28")
    assert result["type"] == "handoff"
    assert result["text"] == FAILURE
