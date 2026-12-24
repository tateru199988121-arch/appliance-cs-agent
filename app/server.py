#!/usr/bin/env python3
"""標準庫 http.server，只綁 127.0.0.1。啟動：python -m app.server --port 8000 --llm offline"""
from __future__ import annotations

import argparse
import json
import logging
import re
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

from app.http_hardening import HardenedThreadingHTTPServer as ThreadingHTTPServer
from app.service import Assistant, parse_ask_body
from core.pii import mask

logger = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
INDEX = HERE / "index.html"
HOST = "127.0.0.1"


SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "no-referrer"),
    (
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; frame-ancestors 'self'; "
        "base-uri 'self'; form-action 'self'",
    ),
)
_LOOPBACK_HOST_RE = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]+))?$", re.IGNORECASE)


class LocalHTTPHandler(BaseHTTPRequestHandler):
    strict_host: bool = False
    allowed_port: int | None = None

    def log_message(self, format, *args):
        print(f"{self.log_date_time_string()} {format % args}")

    def _send(self, status: int, body: bytes, content_type: str, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for header_name, header_value in SECURITY_HEADERS:
            self.send_header(header_name, header_value)
        for header_name, header_value in (extra_headers or ()):
            self.send_header(header_name, header_value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict, extra_headers=None):
        self._send(
            status,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
        )

    def _expected_port(self) -> int | None:
        if self.allowed_port is not None:
            return self.allowed_port
        server_obj = getattr(self, "server", None)
        port = getattr(server_obj, "server_port", None)
        return port if isinstance(port, int) and port > 0 else None

    def _is_strict_http(self) -> bool:
        return self.strict_host or self._expected_port() is not None

    def _host_allowed(self, host: str, expected_port: int | None) -> bool:
        match = _LOOPBACK_HOST_RE.fullmatch(host.strip())
        if match is None:
            return False
        port_text = match.group(2)
        if expected_port is not None:
            if port_text is None:
                return expected_port in (80, 443)
            try:
                return int(port_text) == expected_port
            except ValueError:
                return False
        if port_text is not None:
            try:
                port_num = int(port_text)
                return 1 <= port_num <= 65535
            except ValueError:
                return False
        return True

    def _check_host(self):
        hosts = self.headers.get_all("Host", [])
        expected_port = self._expected_port()
        if self._is_strict_http():
            if len(hosts) != 1 or not self._host_allowed(hosts[0], expected_port):
                self._json(403, {"error": "不允許的 Host"})
                return False
            return True
        if len(hosts) > 1 or any(not self._host_allowed(host, None) for host in hosts):
            self._json(403, {"error": "不允許的 Host"})
            return False
        return True

    def _check_origin(self):
        origins = self.headers.get_all("Origin", [])
        if not origins:
            return True
        if len(origins) != 1:
            self._json(403, {"error": "不允許的 Origin"})
            return False
        parsed = urlparse(origins[0].strip())
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or not self._host_allowed(parsed.netloc, self._expected_port())
        ):
            self._json(403, {"error": "不允許的 Origin"})
            return False
        return True

    def _check_json_content_type(self):
        content_type = self.headers.get("Content-Type")
        if content_type is None:
            if self._is_strict_http():
                self._json(415, {"error": "Content-Type 必須為 application/json"})
                return False
            return True
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            self._json(415, {"error": "Content-Type 必須為 application/json"})
            return False
        return True


def make_handler(assistant: Assistant, *, strict_host: bool = False, allowed_port: int | None = None):
    class Handler(LocalHTTPHandler):
        def do_GET(self):
            try:
                if not self._check_host():
                    return
                path = urlparse(self.path).path
                if path == "/health":
                    self._json(200, {"status": "ok"})
                    return
                if path in ("/", "/index.html"):
                    self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
                    return
                self._send(404, "Not Found".encode("utf-8"), "text/plain; charset=utf-8")
            except Exception as exc:
                logger.error(json.dumps({
                    "event": "http_500", "method": getattr(self, "command", ""),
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
                self._ask()
            except Exception as exc:
                logger.error(json.dumps({
                    "event": "http_500", "method": getattr(self, "command", ""),
                    "path": urlparse(getattr(self, "path", "")).path,
                    "error_type": type(exc).__name__, "message": mask(str(exc)),
                }, ensure_ascii=False))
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

    Handler.strict_host = strict_host
    Handler.allowed_port = allowed_port
    return Handler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--llm", default="offline", choices=("offline", "openai"))
    parser.add_argument("--as-of", default=None, help="YYYY-MM-DD，預設 2026-11-29")
    args = parser.parse_args(argv)
    as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date() if args.as_of else None
    assistant = Assistant(llm_name=args.llm, as_of=as_of)
    server = ThreadingHTTPServer((HOST, args.port), make_handler(assistant, strict_host=True, allowed_port=args.port))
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
