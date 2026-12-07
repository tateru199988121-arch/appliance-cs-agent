"""任務 51：兩端 agent 入口、對話編號與頁面隔離的靜態契約。"""
import re
from pathlib import Path

import pytest


APP = Path(__file__).resolve().parents[1] / "app"


def customer_payload(path):
    source = (APP / "ac_customer.html").read_text(encoding="utf-8")
    match = re.search(r"post\(['\"]" + re.escape(path) + r"['\"],\s*\{([^}]+)\}", source)
    assert match, f"缺少 {path} 的 POST 資料"
    return match.group(1)


def test_customer_chat_sends_and_retains_conversation_id():
    payload = customer_payload("/api/customer/chat")
    assert re.search(r"\bconversation_id\s*:\s*conversationId\b", payload)
    assert re.search(r"\bmessage\b", payload)
    assert re.search(r"\bvalues\s*:", payload)
    source = (APP / "ac_customer.html").read_text(encoding="utf-8")
    assert re.search(r"conversationId\s*=\s*result\.conversation_id", source)


def test_customer_case_includes_conversation_id():
    assert re.search(r"\bconversation_id\s*:\s*conversationId\b", customer_payload("/api/customer/case"))


def test_customer_page_keeps_agent_data_isolated():
    source = (APP / "ac_customer.html").read_text(encoding="utf-8").lower()
    assert "/api/agent" not in source
    assert "trace" not in source


def test_agent_run_button_and_post_route():
    """客服處理按鈕須連接案件 agent_run POST 入口。

    2026-12-01 任務 66 雙按鈕：固定流程主按鈕與 agent 按鈕分別帶 fixed、model 呼叫相同入口。
    """
    source = (APP / "ac_agent.html").read_text(encoding="utf-8")
    fixed = re.search(r'<button\b[^>]*\bid="agentFixed"[^>]*>[^<]*固定流程[^<]*</button>', source)
    assert fixed and 'class="primary"' in fixed[0]
    assert re.search(r'<button\b[^>]*\bid="agentRun"[^>]*>[^<]*agent[^<]*</button>', source)
    assert re.search(r"el\('agentFixed'\)\.addEventListener\('click',\s*\(\) => runAgent\('fixed'\)\)", source)
    assert re.search(r"el\('agentRun'\)\.addEventListener\('click',\s*\(\) => runAgent\('model'\)\)", source)
    run_agent = re.search(r"async function runAgent\(policy[^\n]*\n(.*?)\n  }", source, re.DOTALL)
    assert run_agent
    assert re.search(r"api\('/api/agent/cases/'\s*\+\s*encodeURIComponent\(id\)\s*\+\s*'/agent_run',\s*\{policy\}\)", run_agent[1])
    assert "method:'POST'" in source


@pytest.mark.parametrize("name", ["ac_customer.html", "ac_agent.html"])
def test_agent_pages_do_not_use_dynamic_html(name):
    assert "innerhtml" not in (APP / name).read_text(encoding="utf-8").lower()
