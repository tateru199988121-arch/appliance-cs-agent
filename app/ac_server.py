"""冷氣客服本機 HTTP 入口。"""
import argparse
import json
import re
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from app.ac_service import AcAssistant
from app.server import make_handler as base_handler
from app.service import ROOT

HOST = "127.0.0.1"
CUSTOMER = Path(__file__).resolve().parent / "ac_customer.html"
AGENT = Path(__file__).resolve().parent / "ac_agent.html"
SHOP = Path(__file__).resolve().parent / "ac_shop.html"
CHAT_JS = Path(__file__).resolve().parent / "ac_chat.js"


def make_handler(assistant: AcAssistant):
    class Handler(base_handler(assistant)):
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

        def do_GET(self):
            try:
                if not self._check_host():
                    return
                path = urlparse(self.path).path
                if path in ("/", "/agent"):
                    self._send(200, (CUSTOMER if path == "/" else AGENT).read_bytes(), "text/html; charset=utf-8")
                elif path == "/shop":
                    self._send(200, SHOP.read_bytes(), "text/html; charset=utf-8")
                elif path == "/ac_chat.js":
                    self._send(200, CHAT_JS.read_bytes(), "text/javascript; charset=utf-8")
                elif path == "/api/agent/cases":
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
            except Exception:
                self._json(500, {"error": "伺服器處理失敗，請稍後再試"})

        def do_POST(self):
            try:
                if not self._check_host():
                    return
                path = urlparse(self.path).path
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
            except Exception:
                self._json(500, {"error": "伺服器處理失敗，請稍後再試"})

    return Handler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--llm", choices=("offline", "openai"), default="offline")
    args = parser.parse_args(argv)
    assistant = AcAssistant(llm_name=args.llm, trace_dir=ROOT / "logs" / "trace")
    server = ThreadingHTTPServer((HOST, args.port), make_handler(assistant))
    print(f"http://{HOST}:{args.port}/  本機示範，沒有登入")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
