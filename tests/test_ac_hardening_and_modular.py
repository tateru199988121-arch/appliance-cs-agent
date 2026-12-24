"""AC-06（HTTP 伺服器生產防呆、記憶體 TTL/容量上限、trace.jsonl 輪替與 0o600）與 AC-08（模組拆分）測試。"""
import importlib
import json
import os
from pathlib import Path
import stat
import threading

import pytest

from app import ac_server, server as v3_server
from app.ac_service import AcAssistant


def test_hardened_http_server_defaults_in_ac_and_v3():
    """需求推導（AC-06）：
    ac_server 與 server 所用的 ThreadingHTTPServer 必須是強化子類，
    具備 daemon_threads=True、allow_reuse_address=True、request_queue_size>=128、
    socket_timeout>0 與 max_concurrent_requests>0。
    """
    for mod in (ac_server, v3_server):
        cls = mod.ThreadingHTTPServer
        assert getattr(cls, "daemon_threads", False) is True
        assert getattr(cls, "allow_reuse_address", False) is True
        assert getattr(cls, "request_queue_size", 0) >= 128
        assert getattr(cls, "socket_timeout", 0) > 0
        assert getattr(cls, "max_concurrent_requests", 0) > 0


def test_hardened_http_server_concurrency_semaphore_and_timeout():
    """需求推導（AC-06）：
    不建立真實 TCP socket（與既有測試一致），直接驗證 HardenedThreadingHTTPServer.process_request_thread：
    1. 為每個連線設定 socket_timeout。
    2. 併發超過 max_concurrent_requests 時立即回 503 JSON 並關閉超額連線。
    3. 請求結束後正確釋放 Semaphore，後續請求恢復正常處理。
    """
    entered = threading.Event()
    release = threading.Event()

    class _FakeSocket:
        def __init__(self):
            self.timeout = None
            self.sent = bytearray()
            self.closed = False

        def settimeout(self, val):
            self.timeout = val

        def sendall(self, data: bytes):
            self.sent.extend(data)

        def shutdown(self, *_args):
            pass

        def close(self):
            self.closed = True

    class _OneSlotServer(ac_server.ThreadingHTTPServer):
        max_concurrent_requests = 1
        socket_timeout = 7.5

        def finish_request(self, request, client_address):
            entered.set()
            release.wait(timeout=3.0)

        def shutdown_request(self, request):
            request.close()

    httpd = _OneSlotServer(("127.0.0.1", 0), ac_server.make_handler(AcAssistant()), bind_and_activate=False)
    sock1 = _FakeSocket()
    sock2 = _FakeSocket()
    sock3 = _FakeSocket()

    t1 = threading.Thread(target=httpd.process_request_thread, args=(sock1, ("127.0.0.1", 1111)))
    t1.start()
    try:
        assert entered.wait(timeout=2.0)
        assert sock1.timeout == 7.5

        # 名額已滿，第二條請求應立即收到 503 並關閉
        httpd.process_request_thread(sock2, ("127.0.0.1", 2222))
        assert sock2.timeout == 7.5
        assert b"503 Service Unavailable" in bytes(sock2.sent)
        assert b"X-Content-Type-Options: nosniff" in bytes(sock2.sent)
        assert sock2.closed is True
    finally:
        release.set()
        t1.join(timeout=3.0)

    # 釋放後第三條請求應可正常進入（不會被回 503）
    entered.clear()
    httpd.process_request_thread(sock3, ("127.0.0.1", 3333))
    assert entered.is_set()
    assert b"503" not in bytes(sock3.sent)


def test_memory_store_enforces_capacity_and_ttl():
    """需求推導（AC-06）：
    _cases 與 _conversations 不得無限增長：
    1. 超過 max_conversations 時淘汰最舊對話並同步清理 per-conversation 鎖。
    2. 超過 max_cases 時淘汰最舊案件。
    3. 超過 ttl_seconds 後自動過期清除。
    """
    now = [1000.0]
    bot = AcAssistant(max_cases=3, max_conversations=2, ttl_seconds=10.0, clock=lambda: now[0])

    # 容量上限（對話）
    c1 = bot.customer_chat(None, "冷氣開了很久都不冷")["conversation_id"]
    now[0] += 1.0
    c2 = bot.customer_chat(None, "冷氣開了很久都不冷")["conversation_id"]
    now[0] += 1.0
    c3 = bot.customer_chat(None, "冷氣開了很久都不冷")["conversation_id"]
    assert len(bot._conversations) <= 2
    assert c1 not in bot._conversations
    assert c1 not in bot._conv_locks
    assert c2 in bot._conversations and c3 in bot._conversations

    # 容量上限（案件）
    ids = []
    for i in range(5):
        now[0] += 1.0
        ids.append(bot.customer_create_case(f"QL-W28 冷氣不冷 {i}", [], {}, "find_agent")["case_id"])
    assert len(bot._cases) <= 3
    assert ids[0] not in bot._cases and ids[1] not in bot._cases
    assert ids[-1] in bot._cases

    # TTL 過期清除
    now[0] += 20.0
    assert bot.agent_cases() == []
    with pytest.raises(KeyError):
        bot.customer_chat(c3, "還有嗎")


def test_trace_jsonl_rotates_and_sets_0600_permissions(tmp_path):
    """需求推導（AC-06）：
    trace.jsonl 寫入檔案必須設定 0o600 權限（僅擁有者可讀寫），
    且超過 trace_max_bytes 時必須自動輪替（RotatingFileHandler 行為），輪替檔總數不超過 backup_count。
    """
    bot = AcAssistant(trace_dir=tmp_path, trace_max_bytes=500, trace_backup_count=2)
    for i in range(6):
        bot.customer_create_case(f"QL-W28 冷氣不冷測試編號 {i}", [], {}, "find_agent")

    main_file = tmp_path / "trace.jsonl"
    assert main_file.exists()
    if os.name == "posix":
        assert stat.S_IMODE(main_file.stat().st_mode) == 0o600

    backups = sorted(tmp_path.glob("trace.jsonl.*"))
    assert 1 <= len(backups) <= 2, f"應已觸發輪替且備份數 <= 2，實際：{backups}"
    for path in [main_file, *backups]:
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert lines
        for line in lines:
            row = json.loads(line)
            assert "case_id" in row and "step" in row


def test_ac_service_modular_architecture():
    """需求推導（AC-08）：
    將原本 826 行的 app/ac_service.py 拆分為職責清晰的模組：
    case_store、trace_logger、kb_workflow、customer_agent、support_agent，
    並讓 ac_service.py 精簡為協調層（< 320 行）。
    """
    for module_name in (
        "app.case_store",
        "app.trace_logger",
        "app.kb_workflow",
        "app.customer_agent",
        "app.support_agent",
    ):
        mod = importlib.import_module(module_name)
        assert mod is not None

    ac_service_path = Path(__file__).resolve().parents[1] / "app" / "ac_service.py"
    line_count = len(ac_service_path.read_text(encoding="utf-8").splitlines())
    assert line_count < 320, f"ac_service.py 應已拆分精簡（< 320 行），目前 {line_count} 行"
