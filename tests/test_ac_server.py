"""任務 26 HTTP 手算：直接建 handler、BytesIO 請求，不建立 socket。"""
import json
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import ac_server


def request(bot=None, method="POST", path="/api/customer/search", payload=None,
            raw=None, length=None, hosts=()):
    cls = ac_server.make_handler(bot)
    h = cls.__new__(cls)
    h.path, h.command, h.request_version = path, method, "HTTP/1.1"
    h.requestline = f"{method} {path} HTTP/1.1"
    h.headers = Message()
    for host in hosts:
        h.headers["Host"] = host
    if raw is None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
    h.headers["Content-Length"] = str(len(raw)) if length is None else length
    h.rfile, h.wfile = BytesIO(raw), BytesIO()
    return h


def response(h):
    headers, raw = h.wfile.getvalue().split(b"\r\n\r\n", 1)
    assert f"Content-Length: {len(raw)}".encode() in headers
    assert b"Cache-Control: no-store" in headers
    return int(headers.split(b" ")[1]), headers, raw


def json_response(h):
    status, headers, raw = response(h)
    assert b"Content-Type: application/json; charset=utf-8" in headers
    return status, json.loads(raw)


@pytest.mark.parametrize("path,method,args,payload", [
    ("/api/customer/search", "customer_search", ("濾網",), {"question": "濾網"}),
    ("/api/customer/case", "customer_create_case", ("濾網", ["FAQ-901"], {"model": "不知道"}, "find_agent"),
     {"question": "濾網", "viewed": ["FAQ-901"], "values": {"model": "不知道"}, "via": "find_agent"}),
    ("/api/customer/resolved", "customer_resolved", ("濾網", []), {"question": "濾網", "viewed": []}),
    ("/api/agent/cases/C01/reply", "agent_reply", ("C01", "回覆"), {"text": "回覆"}),
])
def test_post_routes(path, method, args, payload):
    """每個 POST 的 body 欄位按服務介面轉送；不接受前端分類作分流依據。"""
    call = Mock(return_value={"ok": True})
    h = request(SimpleNamespace(**{method: call}), path=path, payload=payload)
    h.do_POST()
    assert json_response(h) == (200, {"ok": True})
    call.assert_called_once_with(*args)


@pytest.mark.parametrize("path,method,args,result", [
    ("/api/agent/cases", "agent_cases", (), []),
    ("/api/agent/cases/C01", "agent_case", ("C01",), {"question": "濾網"}),
    ("/api/agent/metrics", "metrics", (), {"searches": 0}),
])
def test_get_routes(path, method, args, result):
    """三個客服 GET 各自轉送正確方法，case id 從 path 取得。"""
    call = Mock(return_value=result)
    h = request(SimpleNamespace(**{method: call}), method="GET", path=path)
    h.do_GET()
    assert json_response(h) == (200, result)
    call.assert_called_once_with(*args)


@pytest.mark.parametrize("path,constant", [("/", "CUSTOMER"), ("/agent", "AGENT")])
def test_html_routes_from_separate_files(monkeypatch, path, constant):
    """兩頁讀各自檔案，以 fake bytes 驗證路由，不建立 HTML。"""
    page = SimpleNamespace(read_bytes=Mock(return_value=b"<!doctype html><title>AC</title>"))
    monkeypatch.setattr(ac_server, constant, page)
    h = request(method="GET", path=path)
    h.do_GET()
    status, headers, raw = response(h)
    assert status == 200 and b"text/html" in headers and b"<title>AC</title>" in raw
    page.read_bytes.assert_called_once_with()


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("hosts", [(), ("localhost",), ("127.0.0.1:8001",), ("[::1]:9876",),
                                  ("evil.example",), ("localhost.evil",), ("localhost", "evil.example"),
                                  ("127.0.0.1@evil",), ("localhost:abc",)])
def test_host_checks_before_service(method, hosts):
    """允許三種 loopback；任一重複 Host 不合法就 403 且不呼叫服務。"""
    call = Mock(return_value={"ok": True})
    bot = SimpleNamespace(customer_search=call, metrics=call)
    h = request(bot, method=method,
                path="/api/agent/metrics" if method == "GET" else "/api/customer/search",
                payload={"question": "濾網"}, hosts=hosts)
    getattr(h, "do_" + method)()
    allowed = hosts in ((), ("localhost",), ("127.0.0.1:8001",), ("[::1]:9876",))
    assert json_response(h)[0] == (200 if allowed else 403)
    assert call.call_count == int(allowed)


@pytest.mark.parametrize("length", ["abc", "-1", "+1", "1.5", "１２", "10001", "9" * 5000])
def test_length_reject_before_read(length):
    """ASCII 非負整數且 ≤10000；不合法不得先讀 body。"""
    call = Mock()
    h = request(SimpleNamespace(customer_search=call), raw=b"unread", length=length)
    h.do_POST()
    assert json_response(h)[0] == 400
    assert h.rfile.tell() == 0
    call.assert_not_called()


def test_length_exactly_10000():
    """JSON 後補空白到 10000 bytes 仍合法。"""
    call = Mock(return_value={"ok": True})
    raw = json.dumps({"question": "濾網"}).encode().ljust(10000, b" ")
    h = request(SimpleNamespace(customer_search=call), raw=raw)
    h.do_POST()
    assert json_response(h) == (200, {"ok": True})


@pytest.mark.parametrize("raw", [b"", b"broken", b"\xff", b"[]", b"null", b"{}", b'{"question": null}'])
def test_bad_json_or_missing_field(raw):
    """非 UTF-8、非物件或缺問題皆 400 JSON。"""
    h = request(SimpleNamespace(customer_search=Mock(side_effect=ValueError("invalid"))), raw=raw)
    h.do_POST()
    assert json_response(h)[0] == 400


@pytest.mark.parametrize("method,path", [("GET", "/missing"), ("POST", "/missing"),
                                         ("GET", "/api/agent/cases/nope"),
                                         ("POST", "/api/agent/cases/nope/reply")])
def test_unknown_route_or_case_404(method, path):
    """未知路由與 KeyError 案件皆 404 JSON，而非 500。"""
    bot = SimpleNamespace(agent_case=Mock(side_effect=KeyError("nope")),
                          agent_reply=Mock(side_effect=KeyError("nope")))
    h = request(bot, method=method, path=path, payload={"text": "回覆"})
    getattr(h, "do_" + method)()
    assert json_response(h)[0] == 404


@pytest.mark.parametrize("error,status", [(ValueError("invalid"), 400), (RuntimeError("private-marker"), 500)])
def test_service_errors_are_json_and_sanitized(error, status):
    """驗證錯誤為 400，意外錯誤固定 500，不洩露例外內容。"""
    h = request(SimpleNamespace(customer_search=Mock(side_effect=error)), payload={"question": "濾網"})
    h.do_POST()
    actual, payload = json_response(h)
    assert actual == status and set(payload) == {"error"}
    assert b"Traceback" not in h.wfile.getvalue()
    if status == 500:
        assert payload == {"error": "伺服器處理失敗，請稍後再試"}
        assert b"private-marker" not in h.wfile.getvalue()


@pytest.mark.parametrize("failure", ["read", "serialize", "html"])
def test_other_http_failures_sanitized(monkeypatch, failure):
    """body讀取、JSON序列化、HTML讀檔都可能出錯，均固定500且不曝露堆疊。"""
    bot = SimpleNamespace(customer_search=Mock(return_value={"bad": {"private-marker"}}))
    h = request(bot, payload={"question": "濾網"})
    if failure == "read":
        h.rfile = SimpleNamespace(read=Mock(side_effect=OSError("private-marker")))
    if failure == "html":
        monkeypatch.setattr(ac_server, "CUSTOMER", SimpleNamespace(read_bytes=Mock(side_effect=OSError("private-marker"))))
        h.path = "/"
        h.do_GET()
    else:
        h.do_POST()
    assert json_response(h) == (500, {"error": "伺服器處理失敗，請稍後再試"})
    assert b"private-marker" not in h.wfile.getvalue()
    assert b"Traceback" not in h.wfile.getvalue()


@pytest.mark.parametrize("args,port,llm", [([], 8001, "offline"), (["--port", "8765", "--llm", "openai"], 8765, "openai")])
def test_cli_without_binding_or_api(monkeypatch, args, port, llm):
    """HTTPServer 與 AcAssistant 均 mock；只驗證參數與 finally 關閉。"""
    bot = Mock()
    constructor = Mock(return_value=bot)
    server = SimpleNamespace(serve_forever=Mock(side_effect=KeyboardInterrupt), server_close=Mock())
    http = Mock(return_value=server)
    monkeypatch.setattr(ac_server, "AcAssistant", constructor)
    monkeypatch.setattr(ac_server, "ThreadingHTTPServer", http)
    assert ac_server.main(args) == 0
    assert constructor.call_args.kwargs["llm_name"] == llm
    assert http.call_args.args[0] == ("127.0.0.1", port)
    server.serve_forever.assert_called_once_with()
    server.server_close.assert_called_once_with()
