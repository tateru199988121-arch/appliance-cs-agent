"""HTTP 伺服器生產防呆：daemon threads、連線佇列、socket timeout 與併發限流。"""
from http.server import ThreadingHTTPServer as _BaseThreadingHTTPServer
import json
import threading


class HardenedThreadingHTTPServer(_BaseThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128
    socket_timeout = 15.0
    max_concurrent_requests = 64

    def __init__(self, server_address, RequestHandlerClass, bind_and_activate=True):
        self._request_semaphore = threading.BoundedSemaphore(self.max_concurrent_requests)
        super().__init__(server_address, RequestHandlerClass, bind_and_activate=bind_and_activate)

    def _reject_overloaded(self, request) -> None:
        body = json.dumps({"error": "伺服器忙碌中，請稍後再試"}, ensure_ascii=False).encode("utf-8")
        response = (
            b"HTTP/1.1 503 Service Unavailable\r\n"
            b"Content-Type: application/json; charset=utf-8\r\n"
            b"Cache-Control: no-store\r\n"
            b"X-Content-Type-Options: nosniff\r\n"
            b"X-Frame-Options: SAMEORIGIN\r\n"
            b"Connection: close\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
            + body
        )
        try:
            request.sendall(response)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(self.socket_timeout)
        except OSError:
            pass
        if not self._request_semaphore.acquire(blocking=False):
            self._reject_overloaded(request)
            return
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_semaphore.release()
