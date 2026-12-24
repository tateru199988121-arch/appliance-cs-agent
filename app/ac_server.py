"""冷氣客服本機 HTTP 入口。"""
import argparse
import hmac
import ipaddress
from http.cookies import SimpleCookie
import json
import logging
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlparse

from app.ac_service import AcAssistant
from app.http_hardening import HardenedThreadingHTTPServer as ThreadingHTTPServer
from app.server import LocalHTTPHandler
from app.service import ROOT
from core.pii import mask

logger = logging.getLogger(__name__)
AGENT_SESSION_COOKIE = "ac_agent_session"

HOST = "127.0.0.1"
CUSTOMER = Path(__file__).resolve().parent / "ac_customer.html"
AGENT = Path(__file__).resolve().parent / "ac_agent.html"
SHOP = Path(__file__).resolve().parent / "ac_shop.html"
CHAT_JS = Path(__file__).resolve().parent / "ac_chat.js"


def _token_matches(candidate, expected: str) -> bool:
    if not isinstance(candidate, str):
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def make_handler(
    assistant: AcAssistant,
    *,
    agent_token: str | None = None,
    auto_session_cookie: bool = False,
    strict_host: bool = False,
    allowed_port: int | None = None,
):
    class Handler(LocalHTTPHandler):
        def _service(self, method, *args):
            try:
                result = method(*args)
            except KeyError:
                self._json(404, {"error": "找不到案件"})
                return
            except ValueError:
                self._json(400, {"error": "資料無效，請確認欄位與內容"})
                return
            self._json(200, result)

        def _extract_agent_credential(self) -> str | None:
            auth = self.headers.get("Authorization", "").strip()
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            header_token = self.headers.get("X-Agent-Token", "").strip()
            if header_token:
                return header_token
            cookie_header = self.headers.get("Cookie", "")
            if cookie_header:
                jar = SimpleCookie()
                try:
                    jar.load(cookie_header)
                except Exception:
                    return None
                morsel = jar.get(AGENT_SESSION_COOKIE)
                if morsel is not None:
                    return morsel.value
            return None

        def _check_agent_auth(self) -> bool:
            if not agent_token:
                return True
            candidate = self._extract_agent_credential()
            if candidate is None or not _token_matches(candidate, agent_token):
                self._json(
                    401,
                    {"error": "需要客服授權憑證"},
                    extra_headers=[("WWW-Authenticate", "Bearer")],
                )
                return False
            return True

        def _login(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1000:
                    raise ValueError
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                candidate = data["token"] if isinstance(data, dict) else None
            except (ValueError, KeyError, UnicodeDecodeError):
                candidate = None
            if not agent_token or not _token_matches(candidate, agent_token):
                self._json(401, {"error": "授權憑證錯誤"})
                return
            self._json(200, {"ok": True}, extra_headers=[(
                "Set-Cookie",
                f"{AGENT_SESSION_COOKIE}={agent_token}; HttpOnly; SameSite=Strict; Path=/api/agent",
            )])

        def do_GET(self):
            try:
                if not self._check_host():
                    return
                path = urlparse(self.path).path
                if path == "/health":
                    self._json(200, {"status": "ok"})
                    return
                if path == "/":
                    self._send(200, CUSTOMER.read_bytes(), "text/html; charset=utf-8")
                    return
                if path == "/agent":
                    extra = None
                    if agent_token and auto_session_cookie:
                        extra = [(
                            "Set-Cookie",
                            f"{AGENT_SESSION_COOKIE}={agent_token}; HttpOnly; SameSite=Strict; Path=/api/agent",
                        )]
                    self._send(200, AGENT.read_bytes(), "text/html; charset=utf-8", extra_headers=extra)
                    return
                if path == "/shop":
                    self._send(200, SHOP.read_bytes(), "text/html; charset=utf-8")
                    return
                if path == "/ac_chat.js":
                    self._send(200, CHAT_JS.read_bytes(), "text/javascript; charset=utf-8")
                    return
                if path.startswith("/api/agent/"):
                    if not self._check_agent_auth():
                        return
                if path == "/api/agent/cases":
                    self._service(assistant.agent_cases)
                elif path == "/api/agent/metrics":
                    self._service(assistant.metrics)
                elif path == "/api/agent/efficiency":
                    self._service(assistant.agent_efficiency)
                elif match := re.fullmatch(r"/api/agent/cases/([^/]+)/followup", path):
                    self._service(assistant.agent_followup, match[1])
                elif match := re.fullmatch(r"/api/agent/cases/([^/]+)/kb", path):
                    self._service(assistant.agent_kb_draft, match[1])
                elif match := re.fullmatch(r"/api/agent/cases/([^/]+)/card", path):
                    self._service(assistant.agent_card, match[1])
                elif match := re.fullmatch(r"/api/agent/cases/([^/]+)/trace", path):
                    self._service(assistant.agent_trace, match[1])
                elif match := re.fullmatch(r"/api/agent/cases/([^/]+)", path):
                    self._service(assistant.agent_case, match[1])
                else:
                    self._json(404, {"error": "找不到頁面"})
            except Exception as exc:
                logger.error(json.dumps({
                    "event": "http_500", "method": getattr(self, "command", "GET"),
                    "path": urlparse(getattr(self, "path", "")).path,
                    "error_type": type(exc).__name__, "message": mask(str(exc)),
                }, ensure_ascii=False))
                self._json(500, {"error": "伺服器處理失敗，請稍後再試"})

        def do_POST(self):
            try:
                if not self._check_host():
                    return
                if not self._check_origin():
                    return
                if not self._check_json_content_type():
                    return
                path = urlparse(self.path).path
                if path == "/api/agent/login":
                    self._login()
                    return
                if path.startswith("/api/agent/"):
                    if not self._check_agent_auth():
                        return
                match = re.fullmatch(r"/api/agent/cases/([^/]+)/(reply|ask|agent_run|kb/publish|kb/reject)", path)
                routes = {"/api/customer/status": ("customer_status", ("case_id",)),
                          "/api/customer/chat": ("customer_chat", ("message",)),
                          "/api/customer/supplement": ("customer_supplement", ("case_id", "values")),
                          "/api/customer/search": ("customer_search", ("question",)),
                          "/api/customer/case": ("customer_create_case", ("question", "viewed", "values", "via")),
                          "/api/customer/resolved": ("customer_resolved", ("question", "viewed"))}
                if path not in routes and not match:
                    self._json(404, {"error": "找不到頁面"})
                    return
                raw_length = self.headers.get("Content-Length", "0")
                try:
                    if not raw_length.isascii() or not raw_length.isdecimal():
                        raise ValueError
                    length = int(raw_length)
                    if length > 10000:
                        raise ValueError
                except ValueError:
                    self._json(400, {"error": "Content-Length 必須為非負整數且不可超過 10000"})
                    return
                raw = self.rfile.read(length) if length else b""
                try:
                    data = json.loads(raw.decode("utf-8"))
                    actions = {"reply": ("agent_reply", ("text",)), "ask": ("agent_ask", ("keys",)),
                               "agent_run": ("agent_run", ()),
                               "kb/publish": ("agent_kb_publish", ("title", "body")),
                               "kb/reject": ("agent_kb_reject", ())}
                    name, keys = actions[match[2]] if match else routes[path]
                    if not isinstance(data, dict) or any(k not in data for k in keys):
                        raise ValueError
                    if name == "agent_run" and data.get("policy", "fixed") not in ("fixed", "model"):
                        raise ValueError
                except (ValueError, UnicodeDecodeError):
                    self._json(400, {"error": "請提供完整的 JSON 物件與必填欄位"})
                    return
                args = ([match[1]] if match else []) + [data[k] for k in keys]
                if name == "agent_ask":
                    args.append(data.get("note", ""))
                elif name == "agent_run":
                    args.append(data.get("policy", "fixed"))
                elif name == "customer_chat":
                    args = [data.get("conversation_id"), data["message"], data.get("values")]
                elif name == "customer_create_case" and "conversation_id" in data:
                    args.append(data["conversation_id"])
                self._service(getattr(assistant, name), *args)
            except Exception as exc:
                logger.error(json.dumps({
                    "event": "http_500", "method": getattr(self, "command", "GET"),
                    "path": urlparse(getattr(self, "path", "")).path,
                    "error_type": type(exc).__name__, "message": mask(str(exc)),
                }, ensure_ascii=False))
                self._json(500, {"error": "伺服器處理失敗，請稍後再試"})

    Handler.strict_host = strict_host
    Handler.allowed_port = allowed_port
    return Handler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--llm", choices=("offline", "openai"), default="offline")
    parser.add_argument("--agent-token", default=None, help="客服端驗證 token（未設定則讀取 AC_AGENT_TOKEN 或自動生成本機 session）")
    args = parser.parse_args(argv)
    explicit_token = (args.agent_token or os.environ.get("AC_AGENT_TOKEN") or "").strip()
    token = explicit_token or secrets.token_urlsafe(24)
    auto_cookie = not bool(explicit_token)
    if not explicit_token and not _is_loopback(args.host):
        print(
            f"拒絕啟動：綁定 {args.host!r}（非本機位址）時必須設定 token，"
            "請用 --agent-token 或環境變數 AC_AGENT_TOKEN。",
            file=sys.stderr,
        )
        return 2
    assistant = AcAssistant(llm_name=args.llm, trace_dir=ROOT / "logs" / "trace")
    handler = make_handler(
        assistant,
        agent_token=token,
        auto_session_cookie=auto_cookie,
        strict_host=True,
        allowed_port=args.port,
    )
    server = ThreadingHTTPServer((args.host, args.port), handler)
    mode_note = "客服 API 需帶 Token" if explicit_token else "本機示範，開啟 /agent 自動建立 HttpOnly session"
    print(f"http://{args.host}:{args.port}/  {mode_note}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
