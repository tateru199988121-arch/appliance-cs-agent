"""AC-05：LLM 錯誤分類、重試策略（429/5xx 指數退避、401 不重試、JSON 格式修正重試）與結構化日誌測試。"""
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.models import Classification
from llm import openai_client
from llm.openai_client import LLMError, OpenAILLM, build
from tests.test_ac_server import json_response, request as ac_request
from tests.test_app import request_handler as v3_request


class _StatusError(Exception):
    def __init__(self, status_code: int, message: str = "upstream failure"):
        super().__init__(message)
        self.status_code = status_code


class _SeqClient:
    def __init__(self, items):
        self.items = iter(items)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = next(self.items)
        if isinstance(item, Exception):
            raise item
        return item


def _resp(content, finish_reason="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish_reason, message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8, cost=0.001),
    )


def test_401_auth_error_fails_immediately_without_retry_and_logs_structured_event(caplog):
    """需求推導（AC-05）：
    401 驗證錯誤屬於不可恢復錯誤，不得重試（calls == 1），且必須寫入結構化日誌，
    包含 status=auth_error、elapsed_ms，且不得外洩 API key 或機密原文。
    """
    sleeps = []
    client = _SeqClient([_StatusError(401, "invalid api_key sk-secret-99999")])
    llm = OpenAILLM(client, "fake-model", sleep_fn=sleeps.append)

    with caplog.at_level(logging.INFO, logger="llm.openai_client"):
        with pytest.raises(LLMError):
            llm.classify("問題")

    assert len(client.calls) == 1
    assert sleeps == []
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == "llm.openai_client"]
    assert records, "應輸出結構化日誌"
    assert any(rec.get("status") == "auth_error" and "elapsed_ms" in rec for rec in records)
    assert all("sk-secret-99999" not in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("error", [
    _StatusError(429, "rate limited"),
    _StatusError(503, "service unavailable"),
    TimeoutError("read timed out"),
])
def test_transient_errors_retry_with_exponential_backoff(error, caplog):
    """需求推導（AC-05）：
    429 / 5xx / 網路逾時屬暫時性錯誤，應進行指數退避重試（backoff 遞增），重試成功後回傳正常結果並記錄延遲。
    """
    sleeps = []
    client = _SeqClient([error, error, _resp('{"category":"usage","escalate":false}')])
    llm = OpenAILLM(client, "fake-model", backoff_base=0.1, sleep_fn=sleeps.append)

    with caplog.at_level(logging.INFO, logger="llm.openai_client"):
        out = llm.classify("冷氣怎麼定時")

    assert out == Classification("usage", False)
    assert len(client.calls) == 3
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0] > 0
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == "llm.openai_client"]
    assert any(rec.get("status") == "ok" and rec.get("finish_reason") == "stop" and isinstance(rec.get("elapsed_ms"), int) for rec in records)


def test_format_error_retries_once_with_correction_hint_when_enabled():
    """需求推導（AC-05）：
    啟用 retry_on_format_error=True（且 build() 預設啟用）時，收到非 JSON 回覆應附帶格式修正提示重試 1 次，
    成功即回傳結果；且不破壞直接建構 OpenAILLM 的既有預設契約。
    """
    client = _SeqClient([_resp("這不是 JSON"), _resp('{"category":"warranty","escalate":false}')])
    llm = OpenAILLM(client, "fake-model", retry_on_format_error=True)

    out = llm.classify("保固多久")
    assert out == Classification("warranty", False)
    assert len(client.calls) == 2
    assert any("JSON" in m["content"] for m in client.calls[1]["messages"][2:])


def test_build_enables_format_error_retry_by_default(monkeypatch, tmp_path):
    """需求推導（AC-05）：
    經由 build() 建立的生產實例應預設開啟 retry_on_format_error=True，確保真實呼叫具備 JSON 格式修正重試。
    """
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setattr(openai_client, "OpenAI", lambda **_: _SeqClient([]))
    llm = build(tmp_path / "missing.env")
    assert getattr(llm, "retry_on_format_error", False) is True


def test_http_500_logs_sanitized_error_in_ac_and_v3_servers(caplog):
    """需求推導（AC-05）：
    ac_server 與 server 處理發生未預期例外回傳 500 時，不可靜默吞掉，必須以 logging 記錄例外類型與路徑，
    同時日誌須遮罩手機等 PII，HTTP 回應仍保持脫敏 500 JSON。
    """
    bot_ac = SimpleNamespace(customer_search=Mock(side_effect=RuntimeError("boom 0912-345-678")))
    h_ac = ac_request(bot_ac, payload={"question": "冷氣不冷"})
    with caplog.at_level(logging.ERROR):
        h_ac.do_POST()
    assert json_response(h_ac) == (500, {"error": "伺服器處理失敗，請稍後再試"})
    ac_logs = [r.getMessage() for r in caplog.records if r.name == "app.ac_server"]
    assert ac_logs, "app.ac_server 發生 500 應記錄 error log"
    assert any("/api/customer/search" in msg and "RuntimeError" in msg for msg in ac_logs)
    assert all("0912-345-678" not in msg for msg in ac_logs)

    caplog.clear()
    bot_v3 = SimpleNamespace(ask=Mock(side_effect=RuntimeError("boom 0987-654-321")))
    raw = json.dumps({"question": "濾網"}).encode("utf-8")
    h_v3 = v3_request(bot_v3, raw, str(len(raw)))
    with caplog.at_level(logging.ERROR):
        h_v3.do_POST()
    v3_logs = [r.getMessage() for r in caplog.records if r.name == "app.server"]
    assert v3_logs, "app.server 發生 500 應記錄 error log"
    assert any("/api/ask" in msg and "RuntimeError" in msg for msg in v3_logs)
    assert all("0987-654-321" not in msg for msg in v3_logs)
