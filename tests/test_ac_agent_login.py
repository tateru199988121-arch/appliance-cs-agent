"""R2（複審必修）：客服認證兩種模式都要能用、也不能對外白送 cookie。

需求推導（AC-02）：
- 顯式 token 模式：工作台頁面要有輸入 token 的方式；token 正確才發 HttpOnly cookie，錯誤回 401 且不發 cookie。
- 沒設 token 又綁非回環位址：不可自動發客服 cookie，直接拒絕啟動；預設本機（127.0.0.1）仍可直接用。
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import ac_server
from app.ac_service import AcAssistant
from tests.test_ac_http_security import _make_req, _parse_resp

HOST = [("Host", "127.0.0.1:8001")]
JSON = [("Content-Type", "application/json")]


def _login(cls, token):
    h = _make_req(cls, method="POST", path="/api/agent/login", payload={"token": token},
                  headers=HOST + JSON, server_port=8001)
    h.do_POST()
    return _parse_resp(h)


def test_login_with_correct_token_sets_httponly_cookie_that_unlocks_api():
    """token 正確 → 200 並發 HttpOnly; SameSite=Strict cookie；帶該 cookie 即可呼叫客服 API。"""
    call = Mock(return_value={"ok": True})
    cls = ac_server.make_handler(SimpleNamespace(agent_cases=call), agent_token="s3cret")
    status, hdrs, _ = _login(cls, "s3cret")
    assert status == 200
    cookie = hdrs["set-cookie"][0]
    assert cookie.startswith("ac_agent_session=s3cret") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    h = _make_req(cls, path="/api/agent/cases", headers=HOST + [("Cookie", cookie.split(";")[0])], server_port=8001)
    h.do_GET()
    assert _parse_resp(h)[0] == 200


@pytest.mark.parametrize("wrong", ["nope", "", "中文密碼"])
def test_login_with_wrong_token_is_401_without_cookie(wrong):
    """錯誤（含空字串、非 ASCII）token → 401，不發 cookie，不是 500。"""
    cls = ac_server.make_handler(SimpleNamespace(), agent_token="s3cret")
    status, hdrs, _ = _login(cls, wrong)
    assert status == 401
    assert "set-cookie" not in hdrs


def test_login_requires_string_token():
    cls = ac_server.make_handler(SimpleNamespace(), agent_token="s3cret")
    status, hdrs, _ = _login(cls, 123)
    assert status == 401 and "set-cookie" not in hdrs


def test_agent_page_has_token_login_form_wired_to_login_endpoint():
    """/agent 頁面要有輸入 token 的表單，並呼叫 /api/agent/login。"""
    html = (Path(ac_server.__file__).parent / "ac_agent.html").read_text(encoding="utf-8")
    assert 'id="loginForm"' in html and 'type="password"' in html
    assert "/api/agent/login" in html


def _patch_main(monkeypatch):
    http = Mock(return_value=SimpleNamespace(serve_forever=Mock(side_effect=KeyboardInterrupt), server_close=Mock()))
    monkeypatch.setattr(ac_server, "AcAssistant", Mock())
    monkeypatch.setattr(ac_server, "ThreadingHTTPServer", http)
    return http


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "::", ""])
def test_non_loopback_without_token_refuses_to_start(monkeypatch, capsys, host):
    """綁非回環位址又沒有顯式 token：拒絕啟動（結束碼 2），不得建立伺服器。"""
    monkeypatch.delenv("AC_AGENT_TOKEN", raising=False)
    http = _patch_main(monkeypatch)
    assert ac_server.main(["--host", host]) == 2
    http.assert_not_called()
    assert "token" in capsys.readouterr().err.lower()


def test_non_loopback_with_token_is_allowed_and_does_not_auto_issue_cookie(monkeypatch):
    monkeypatch.delenv("AC_AGENT_TOKEN", raising=False)
    http = _patch_main(monkeypatch)
    assert ac_server.main(["--host", "0.0.0.0", "--agent-token", "abc"]) == 0
    http.assert_called_once()
    monkeypatch.setenv("AC_AGENT_TOKEN", "abc")
    assert ac_server.main(["--host", "0.0.0.0"]) == 0


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_loopback_without_token_still_starts(monkeypatch, host):
    monkeypatch.delenv("AC_AGENT_TOKEN", raising=False)
    http = _patch_main(monkeypatch)
    assert ac_server.main(["--host", host]) == 0
    http.assert_called_once()


def test_local_demo_mode_still_auto_issues_cookie_on_agent_page():
    """維持預設本機示範：auto_session_cookie=True 時 /agent 仍直接發 cookie。"""
    cls = ac_server.make_handler(AcAssistant(), agent_token="t", auto_session_cookie=True)
    h = _make_req(cls, path="/agent", headers=HOST, server_port=8001)
    h.do_GET()
    assert any("ac_agent_session=t" in c for c in _parse_resp(h)[1]["set-cookie"])
