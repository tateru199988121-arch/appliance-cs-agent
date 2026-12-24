"""AC-02：HTTP 安全標頭、嚴格 Host/port 驗證、Origin/Content-Type 防 CSRF、客服認證與 /health 測試。"""
from email.message import Message
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import ac_server, server as v3_server
from app.ac_service import AcAssistant


def _make_req(handler_cls, method="GET", path="/", payload=None, headers=None, server_port=8001):
    h = handler_cls.__new__(handler_cls)
    h.path = path
    h.command = method
    h.request_version = "HTTP/1.1"
    h.requestline = f"{method} {path} HTTP/1.1"
    h.server = SimpleNamespace(server_port=server_port) if server_port is not None else None
    h.headers = Message()
    for k, v in (headers or []):
        h.headers[k] = v
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
    if payload is not None and "Content-Length" not in h.headers:
        h.headers["Content-Length"] = str(len(raw))
    h.rfile = BytesIO(raw)
    h.wfile = BytesIO()
    return h


def _parse_resp(h):
    raw_headers, body = h.wfile.getvalue().split(b"\r\n\r\n", 1)
    lines = raw_headers.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ")[1])
    hdrs = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            hdrs.setdefault(k.strip().lower(), []).append(v.strip())
    return status, hdrs, body


def test_security_headers_present_on_ac_and_v3_responses():
    """需求推導（AC-02）：
    所有 HTTP 回應必須附帶基本安全標頭：X-Content-Type-Options: nosniff、
    X-Frame-Options: SAMEORIGIN（允許 /shop 同源 iframe 內嵌）、Referrer-Policy 與 Content-Security-Policy。
    """
    bot = AcAssistant()
    h = _make_req(
        ac_server.make_handler(bot),
        method="GET",
        path="/health",
        headers=[("Host", "127.0.0.1:8001")],
        server_port=8001,
    )
    h.do_GET()
    status, hdrs, body = _parse_resp(h)
    assert status == 200
    assert json.loads(body) == {"status": "ok"}
    assert hdrs.get("x-content-type-options") == ["nosniff"]
    assert hdrs.get("x-frame-options") == ["SAMEORIGIN"]
    assert "referrer-policy" in hdrs
    csp = hdrs.get("content-security-policy", [""])[0]
    assert "default-src 'self'" in csp and "frame-ancestors 'self'" in csp

    # v3 server 同樣須具備安全標頭
    h_v3 = _make_req(
        v3_server.make_handler(SimpleNamespace(ask=Mock())),
        method="GET",
        path="/",
        headers=[("Host", "127.0.0.1:8000")],
        server_port=8000,
    )
    h_v3.do_GET()
    status_v3, hdrs_v3, _ = _parse_resp(h_v3)
    assert status_v3 == 200
    assert hdrs_v3.get("x-content-type-options") == ["nosniff"]
    assert hdrs_v3.get("x-frame-options") == ["SAMEORIGIN"]


@pytest.mark.parametrize("hosts,expected", [
    ([], 403),                                      # 缺少 Host 必須拒絕
    ([("Host", "127.0.0.1:9999")], 403),            # 跨埠必須拒絕
    ([("Host", "localhost:9999")], 403),            # 跨埠必須拒絕
    ([("Host", "127.0.0.1")], 403),                 # 省略非標準埠必須拒絕
    ([("Host", "127.0.0.1:8001"), ("Host", "127.0.0.1:8001")], 403),  # 重複 Host 必須拒絕
    ([("Host", "127.0.0.1:8001")], 200),            # 精準吻合本機實際埠放行
    ([("Host", "localhost:8001")], 200),            # localhost 精準吻合實際埠放行
    ([("Host", "[::1]:8001")], 200),                # IPv6 loopback 精準吻合放行
])
def test_strict_host_rejects_missing_or_wrong_port(hosts, expected):
    """需求推導（AC-02）：
    真實伺服器連線時（有 server_port）必須強制 len(hosts) == 1 且埠號精準比對本機實際監聽埠，
    缺 Host 或跨埠一律 403。
    """
    call = Mock(return_value={"ok": True})
    bot = SimpleNamespace(customer_search=call)
    cls = ac_server.make_handler(bot)
    headers = [*hosts, ("Content-Type", "application/json")]
    h = _make_req(cls, method="POST", path="/api/customer/search", payload={"question": "濾網"}, headers=headers, server_port=8001)
    h.do_POST()
    status, _, _ = _parse_resp(h)
    assert status == expected
    assert call.call_count == (1 if expected == 200 else 0)


@pytest.mark.parametrize("origin,expected", [
    ("https://evil.example", 403),
    ("http://127.0.0.1:9999", 403),
    ("null", 403),
    ("http://127.0.0.1:8001", 200),
    ("http://localhost:8001", 200),
])
def test_post_origin_validation_blocks_csrf(origin, expected):
    """需求推導（AC-02）：
    所有 POST 請求若含跨站、跨埠或 null Origin，必須回 403 阻止 CSRF；同源 Origin 才放行。
    """
    call = Mock(return_value={"ok": True})
    bot = SimpleNamespace(customer_search=call)
    cls = ac_server.make_handler(bot)
    headers = [
        ("Host", "127.0.0.1:8001"),
        ("Origin", origin),
        ("Content-Type", "application/json"),
    ]
    h = _make_req(cls, method="POST", path="/api/customer/search", payload={"question": "濾網"}, headers=headers, server_port=8001)
    h.do_POST()
    status, _, _ = _parse_resp(h)
    assert status == expected
    assert call.call_count == (1 if expected == 200 else 0)


@pytest.mark.parametrize("content_type,expected", [
    (None, 415),
    ("text/plain", 415),
    ("application/x-www-form-urlencoded", 415),
    ("multipart/form-data; boundary=abc", 415),
    ("application/json", 200),
    ("application/json; charset=utf-8", 200),
])
def test_post_content_type_requires_json(content_type, expected):
    """需求推導（AC-02）：
    瀏覽器簡單表單 POST 可送出 text/plain 或 application/x-www-form-urlencoded 繞過 CORS preflight；
    真實伺服器連線下，POST 必須強制 Content-Type 為 application/json，否則回 415 拒絕。
    """
    call = Mock(return_value={"ok": True})
    bot = SimpleNamespace(customer_search=call)
    cls = ac_server.make_handler(bot)
    headers = [("Host", "127.0.0.1:8001")]
    if content_type is not None:
        headers.append(("Content-Type", content_type))
    h = _make_req(cls, method="POST", path="/api/customer/search", payload={"question": "濾網"}, headers=headers, server_port=8001)
    h.do_POST()
    status, _, _ = _parse_resp(h)
    assert status == expected
    assert call.call_count == (1 if expected == 200 else 0)


@pytest.mark.parametrize("method,path,payload", [
    ("GET", "/api/agent/cases", None),
    ("GET", "/api/agent/metrics", None),
    ("POST", "/api/agent/cases/C01/reply", {"text": "回覆"}),
    ("POST", "/api/agent/cases/C01/kb/publish", {"title": "標題", "body": "內文"}),
])
def test_agent_endpoints_require_authentication_when_token_configured(method, path, payload):
    """需求推導（AC-02）：
    客服端 /api/agent/* 與顧客端 API 必須授權隔離。當設定 agent_token 時，
    未帶有效憑證或憑證錯誤皆須回 401 且不得呼叫服務；帶正確 Bearer token 或 session cookie 才回 200。
    """
    call = Mock(return_value={"ok": True})
    bot = SimpleNamespace(agent_cases=call, metrics=call, agent_reply=call, agent_kb_publish=call)
    cls = ac_server.make_handler(bot, agent_token="demo-secret-token")
    base_headers = [("Host", "127.0.0.1:8001")]
    if method == "POST":
        base_headers.append(("Content-Type", "application/json"))

    # 1. 無憑證 -> 401
    h_unauth = _make_req(cls, method=method, path=path, payload=payload, headers=base_headers, server_port=8001)
    getattr(h_unauth, f"do_{method}")()
    assert _parse_resp(h_unauth)[0] == 401
    call.assert_not_called()

    # 2. 錯誤 token -> 401
    h_wrong = _make_req(
        cls, method=method, path=path, payload=payload,
        headers=[*base_headers, ("Authorization", "Bearer wrong-token")],
        server_port=8001,
    )
    getattr(h_wrong, f"do_{method}")()
    assert _parse_resp(h_wrong)[0] == 401
    call.assert_not_called()

    # 3. 正確 Bearer token -> 200
    h_bearer = _make_req(
        cls, method=method, path=path, payload=payload,
        headers=[*base_headers, ("Authorization", "Bearer demo-secret-token")],
        server_port=8001,
    )
    getattr(h_bearer, f"do_{method}")()
    assert _parse_resp(h_bearer)[0] == 200
    assert call.call_count == 1

    # 4. 正確 Cookie -> 200
    h_cookie = _make_req(
        cls, method=method, path=path, payload=payload,
        headers=[*base_headers, ("Cookie", "ac_agent_session=demo-secret-token")],
        server_port=8001,
    )
    getattr(h_cookie, f"do_{method}")()
    assert _parse_resp(h_cookie)[0] == 200
    assert call.call_count == 2


def test_agent_page_issues_httponly_samesite_cookie_in_local_demo_mode():
    """需求推導（AC-02）：
    本機示範模式（auto_session_cookie=True）開啟 /agent 時下發 HttpOnly; SameSite=Strict session cookie，
    讓面試示範無需手動登入即可操作工作台，但跨站請求無法夾帶此 cookie。
    顯式金鑰模式（auto_session_cookie=False）則不得在 GET /agent 自動發放 cookie。
    """
    bot = AcAssistant()
    cls_demo = ac_server.make_handler(bot, agent_token="auto-tok", auto_session_cookie=True)
    h = _make_req(cls_demo, method="GET", path="/agent", headers=[("Host", "127.0.0.1:8001")], server_port=8001)
    h.do_GET()
    status, hdrs, _ = _parse_resp(h)
    assert status == 200
    cookies = hdrs.get("set-cookie", [])
    assert any("ac_agent_session=auto-tok" in c and "HttpOnly" in c and "SameSite=Strict" in c for c in cookies)

    cls_explicit = ac_server.make_handler(bot, agent_token="explicit-tok", auto_session_cookie=False)
    h2 = _make_req(cls_explicit, method="GET", path="/agent", headers=[("Host", "127.0.0.1:8001")], server_port=8001)
    h2.do_GET()
    status2, hdrs2, _ = _parse_resp(h2)
    assert status2 == 200
    assert "set-cookie" not in hdrs2
