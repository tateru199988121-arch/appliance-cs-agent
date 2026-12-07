#!/usr/bin/env python3
"""標準庫 http.server，只綁 127.0.0.1。啟動：python -m app.server --port 8000 --llm offline"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from app.service import Assistant, parse_ask_body

HERE = Path(__file__).resolve().parent
INDEX = HERE / "index.html"
HOST = "127.0.0.1"


def make_handler(assistant: Assistant):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            print(f"{self.log_date_time_string()} {format % args}")

        def _send(self, status: int, body: bytes, content_type: str):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: dict):
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _check_host(self):
            hosts = self.headers.get_all("Host", [])
            if any(re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?", host, re.IGNORECASE) is None
                   for host in hosts):
                self._json(403, {"error": "不允許的 Host"})
                return False
            return True

        def do_GET(self):
            try:
                if not self._check_host():
                    return
                path = urlparse(self.path).path
                if path in ("/", "/index.html"):
                    self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
                    return
                self._send(404, "Not Found".encode("utf-8"), "text/plain; charset=utf-8")
            except Exception:
                self._json(500, {"error": "伺服器處理失敗，請稍後再試"})

        def do_POST(self):
            try:
                if not self._check_host():
                    return
                self._ask()
            except Exception:
                self._json(500, {"error": "伺服器處理失敗，請稍後再試"})

        def _ask(self):
            path = urlparse(self.path).path
            if path != "/api/ask":
                self._json(404, {"error": "Not Found"})
                return
            raw_length = self.headers.get("Content-Length") or "0"
            try:
                if not raw_length.isascii() or not raw_length.isdecimal():
                    raise ValueError
                length = int(raw_length)
            except ValueError:
                self._json(400, {"error": "Content-Length 必須為非負整數且不可超過 10000"})
                return
            if length > 10000:
                self._json(400, {"error": "Content-Length 必須為非負整數且不可超過 10000"})
                return
            raw = self.rfile.read(length) if length > 0 else b""
            status, payload = parse_ask_body(raw)
            if status != 200:
                self._json(400, {"error": payload})
                return
            result = assistant.ask(payload)
            self._json(200, result)

    return Handler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--llm", default="offline", choices=("offline", "openai"))
    parser.add_argument("--as-of", default=None, help="YYYY-MM-DD，預設 2026-11-29")
    args = parser.parse_args(argv)
    as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date() if args.as_of else None
    assistant = Assistant(llm_name=args.llm, as_of=as_of)
    server = ThreadingHTTPServer((HOST, args.port), make_handler(assistant))
    print(f"http://{HOST}:{args.port}/  llm={args.llm}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstop")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
