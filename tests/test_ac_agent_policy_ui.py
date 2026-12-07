"""任務 66：固定流程預設入口、急件與處理過程的驗收契約。"""
import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.ac_service import AcAssistant, URGENT_MESSAGE
from core.models import Classification, Draft
from llm.offline import OfflineLLM
from tests.test_ac_server import json_response, request


PAGE = Path(__file__).resolve().parents[1] / "app" / "ac_agent.html"
QUESTION = "QL-W28 冷氣開了很久都不冷"


def create(bot, question=QUESTION):
    return bot.customer_create_case(question, [], {}, "find_agent")["case_id"]


def run_route(bot, cid, payload):
    handler = request(bot, path=f"/api/agent/cases/{cid}/agent_run", payload=payload)
    handler.do_POST()
    return json_response(handler)


def model():
    return SimpleNamespace(
        classify=Mock(return_value=Classification("troubleshooting")),
        draft=Mock(return_value=Draft("請先確認濾網與設定。", ())),
        next_action=Mock(return_value={"tool": "finish", "args": {
            "reply": "請先確認濾網與設定。", "citations": []}, "why": "已有公開說明"}),
    )


@pytest.mark.parametrize("payload", [{}, {"policy": "fixed"}])
def test_route_defaults_to_fixed_without_agent_decision(payload):
    llm = model()
    bot = AcAssistant(llm=llm)
    cid = create(bot)
    status, data = run_route(bot, cid, payload)
    assert status == 200 and data["stopped"] == "finish"
    assert data["steps"] == [] and data["program_steps"]
    llm.next_action.assert_not_called()
    llm.draft.assert_called_once()
    stats = bot.agent_trace(cid)["last_run"]
    assert stats["policy"] == "fixed" and stats["model_calls"] == 1
    assert stats["elapsed_ms"] >= 0


def test_service_defaults_to_model_route_defaults_to_fixed():
    """驗證服務層與 HTTP 入口各自的預設決策方式。

    2026-12-01 任務 66 雙按鈕：服務預設呼叫 next_action；路由省略 policy 時明確轉送 fixed。
    """
    llm = model()
    bot = AcAssistant(llm=llm)
    bot.agent_run(create(bot))
    llm.next_action.assert_called_once()
    llm.draft.assert_not_called()
    call = Mock(return_value={"ok": True})
    assert run_route(SimpleNamespace(agent_run=call), "case", {}) == (200, {"ok": True})
    call.assert_called_once_with("case", "fixed")


def test_route_model_policy_calls_next_action():
    llm = model()
    bot = AcAssistant(llm=llm)
    cid = create(bot)
    status, data = run_route(bot, cid, {"policy": "model"})
    assert status == 200 and data["stopped"] == "finish"
    llm.next_action.assert_called_once()
    llm.draft.assert_not_called()
    assert data["steps"][0]["step"] == "agent_tool"
    assert bot.agent_trace(cid)["last_run"]["model_calls"] == 1


@pytest.mark.parametrize("policy", ["agent", "", None, True, 1, [], {}])
def test_route_rejects_invalid_policy_before_calling_service(policy):
    call = Mock(return_value={"ok": True})
    status, data = run_route(SimpleNamespace(agent_run=call), "case", {"policy": policy})
    assert status == 400 and "error" in data
    call.assert_not_called()


@pytest.mark.parametrize("policy", ["fixed", "model"])
def test_urgent_policies_append_fixed_reply_trace_without_model(tmp_path, policy):
    llm = model()
    bot = AcAssistant(llm=llm, trace_dir=tmp_path)
    cid = create(bot, "冷氣漏水，水滴到旁邊的插座")
    before = bot.agent_trace(cid)["steps"]
    bot.retriever.search = Mock(side_effect=AssertionError("急件不得查工具"))
    status, result = run_route(bot, cid, {"policy": policy})
    assert status == 200 and result["stopped"] == "urgent"
    assert result["reply"]["text"].startswith(URGENT_MESSAGE)
    assert result["steps"] == result["program_steps"] == []
    llm.next_action.assert_not_called()
    llm.draft.assert_not_called()
    after = bot.agent_trace(cid)
    assert after["steps"][:-1] == before
    step = after["steps"][-1]
    assert set(step) == {"step", "label_zh", "detail", "ms"}
    assert step["step"] == "urgent_fixed" and step["label_zh"] == "急件固定回覆"
    assert step["detail"] == {"notes": result["reply"]["notes"]}
    assert isinstance(step["ms"], int) and step["ms"] >= 0
    assert after["last_run"]["model_calls"] == 0
    ledger = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text().splitlines()]
    assert ledger[-1] == {"case_id": cid, **step}


@pytest.mark.parametrize("backend,expected", [(None, "offline"), (OfflineLLM(), "offline"),
                                            (model(), "model")])
def test_triage_identifies_classifier_and_retains_llm_ok(backend, expected):
    bot = AcAssistant(llm=backend)
    cid = create(bot)
    detail = next(s["detail"] for s in bot.agent_trace(cid)["steps"] if s["step"] == "triage")
    assert detail["classifier"] == expected
    assert detail["llm_ok"] is True


def test_offline_run_summary_has_no_model_calls():
    bot = AcAssistant()
    cid = create(bot)
    bot.agent_run(cid)
    assert bot.agent_trace(cid)["last_run"]["model_calls"] == 0


def test_page_has_fixed_primary_and_agent_secondary_buttons_with_policies():
    source = PAGE.read_text(encoding="utf-8")
    buttons = {match[1]: match[0] for match in re.finditer(
        r'<button\b[^>]*\bid="(agentFixed|agentRun)"[^>]*>[^<]*</button>', source)}
    assert set(buttons) == {"agentFixed", "agentRun"}
    assert 'class="primary"' in buttons["agentFixed"]
    assert "AI 草稿（固定流程・建議）" in buttons["agentFixed"]
    assert "primary" not in buttons["agentRun"]
    assert "讓 AI 選工具（agent 試驗）" in buttons["agentRun"]
    assert source.index(buttons["agentFixed"]) < source.index(buttons["agentRun"])
    assert re.search(r"el\('agentFixed'\).*runAgent\('fixed'\)", source)
    assert re.search(r"el\('agentRun'\).*runAgent\('model'\)", source)
    assert re.search(r"'/agent_run',\s*\{policy\}", source)
    assert "if (!replyEdited)" in source
    assert 'id="agentLastRun"' in source
    assert "上一次：" in source and "model_calls" in source and "模型呼叫" in source


def test_trace_rendering_does_not_prefix_a_second_label():
    source = PAGE.read_text(encoding="utf-8")
    row = re.search(r"row\.textContent\s*=\s*([^;]+);", source)
    assert row and "traceDescription(step)" in row[1]
    assert "step.label_zh" not in row[1]
    assert "程式固定查詢：" in source
    assert "'AI 選擇 ' + detail.tool + '：' + detail.why" in source
    assert "急件固定回覆：不呼叫模型" in source
    assert "分類：離線規則" in source and "分類：模型" in source
