"""依據：handoff/grok/task-02.md 第 3、4、5 點。不綁 port。"""
import json
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.service import Assistant, ask, parse_ask_body, validate_question
from core.pipeline import HOLDING_REPLY
from tests.fakes import AllRetriever, ScriptedLLM, doc

from app import server
from eval import run as eval_run
from llm import openai_client
from llm.factory import create_llm
from llm.offline import OfflineLLM


def test_validate_empty_and_too_long():
    with pytest.raises(ValueError):
        validate_question("")
    with pytest.raises(ValueError):
        validate_question("   ")
    with pytest.raises(ValueError):
        validate_question("甲" * 1001)
    assert validate_question("濾網多久換") == "濾網多久換"
    assert len(validate_question("甲" * 1000)) == 1000


@pytest.mark.parametrize("raw,status", [
    (b"", 400),
    (b"not json", 400),
    (b"{}", 400),
    (json.dumps({"question": ""}).encode(), 400),
    (json.dumps({"question": "x" * 1001}).encode(), 400),
    (json.dumps({"question": "濾網多久換"}).encode(), 200),
])
def test_parse_ask_body(raw, status):
    code, payload = parse_ask_body(raw)
    assert code == status
    if code == 200:
        assert payload == "濾網多久換"


def test_ask_returns_fields_and_masks():
    out = ask("電話0900-000-123，AP-300 換完濾網燈還亮要按多久？")
    assert set(out) >= {
        "category", "category_zh", "escalate", "reasons", "reasons_zh",
        "customer_reply", "citations", "agent_refs", "masked_question",
    }
    assert "0900" not in out["masked_question"]
    assert "[手機]" in out["masked_question"]
    assert out["category"] == "troubleshooting"
    assert out["escalate"] is False
    assert out["citations"] and out["citations"][0]["doc_id"] == "MAN-01"
    assert out["citations"][0]["title"]
    assert out["citations"][0]["body"]
    assert HOLDING_REPLY not in out["customer_reply"]


def test_ask_safety_holds_and_keeps_internal_refs():
    out = ask("清淨機一開就冒煙，現在能再開看看嗎？")
    assert out["escalate"] is True
    assert "safety" in out["reasons"]
    assert out["customer_reply"] == HOLDING_REPLY
    assert out["citations"] == []
    assert out["reasons_zh"]
    ids = {d["doc_id"] for d in out["agent_refs"]}
    assert ids
    assert all(d["visibility"] == "internal" or d["type"] in ("internal", "ticket") for d in out["agent_refs"])


def test_assistant_uses_injected_ports():
    assistant = Assistant.__new__(Assistant)
    public = doc("FAQ-01", "濾網三個月換一次")
    secret = doc("INT-01", "上限", visibility="internal", type="internal", secrets=["上限"])
    assistant.docs = [public, secret]
    assistant.retriever = AllRetriever()
    assistant.llm = ScriptedLLM()
    assistant.as_of = __import__("datetime").date(2026, 11, 29)
    assistant._by_id = {d.doc_id: d for d in assistant.docs}
    out = assistant.ask("濾網多久換")
    assert out["escalate"] is False
    assert out["customer_reply"] == "回覆"
    assert out["citations"][0]["doc_id"] == "FAQ-01"
    assert {d["doc_id"] for d in out["agent_refs"]} == {"INT-01"}


def request_handler(assistant, raw=b"", length=None, path="/api/ask"):
    handler_class = server.make_handler(assistant)
    handler = handler_class.__new__(handler_class)
    handler.path = path
    handler.command = "POST"
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"POST {path} HTTP/1.1"
    handler.headers = Message()
    if length is not None:
        handler.headers["Content-Length"] = length
    handler.rfile = BytesIO(raw)
    handler.wfile = BytesIO()
    return handler


def json_response(handler):
    headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    assert b"Content-Type: application/json; charset=utf-8" in headers
    assert f"Content-Length: {len(body)}".encode() in headers
    return int(headers.split(b" ")[1]), json.loads(body)


@pytest.mark.parametrize("length", ["abc", "1.5", "-1", "+1", "10001", "9" * 5000, "１２"])
def test_http_bad_content_length_is_400_before_reading(length):
    assistant = SimpleNamespace(ask=Mock())
    handler = request_handler(assistant, b"unread", length)
    handler.do_POST()
    status, payload = json_response(handler)
    assert status == 400
    assert payload["error"]
    assert handler.rfile.tell() == 0
    assistant.ask.assert_not_called()


@pytest.mark.parametrize("length", [None, "0"])
def test_http_empty_body_is_400(length):
    assistant = SimpleNamespace(ask=Mock())
    handler = request_handler(assistant, length=length)
    handler.do_POST()
    assert json_response(handler)[0] == 400
    assistant.ask.assert_not_called()


def test_http_accepts_content_length_at_limit():
    raw = json.dumps({"question": "濾網多久換"}).encode().ljust(10000, b" ")
    assistant = SimpleNamespace(ask=Mock(return_value={"customer_reply": "請參考文件"}))
    handler = request_handler(assistant, raw, "10000")
    handler.do_POST()
    assert json_response(handler) == (200, {"customer_reply": "請參考文件"})
    assistant.ask.assert_called_once_with("濾網多久換")


@pytest.mark.parametrize("failure", ["ask", "read", "parse", "serialize"])
def test_http_processing_failure_is_sanitized_500(monkeypatch, failure):
    secret = "sk-fake-secret-do-not-return"
    assistant = SimpleNamespace(ask=Mock(return_value={"customer_reply": "回覆"}))
    raw = json.dumps({"question": "濾網多久換"}).encode()
    handler = request_handler(assistant, raw, str(len(raw)))
    if failure == "ask":
        assistant.ask.side_effect = RuntimeError(secret)
    elif failure == "read":
        handler.rfile = SimpleNamespace(read=Mock(side_effect=OSError(secret)))
    elif failure == "parse":
        monkeypatch.setattr(server, "parse_ask_body", Mock(side_effect=RuntimeError(secret)))
    else:
        assistant.ask.return_value = {"bad": {secret}}
    handler.do_POST()
    status, payload = json_response(handler)
    assert status == 500
    assert payload == {"error": "伺服器處理失敗，請稍後再試"}
    assert secret.encode() not in handler.wfile.getvalue()
    assert b"Traceback" not in handler.wfile.getvalue()


def test_http_index_read_failure_is_json_500(monkeypatch):
    monkeypatch.setattr(server, "INDEX", SimpleNamespace(read_bytes=Mock(side_effect=OSError("fake-secret"))))
    handler = request_handler(None, path="/")
    handler.do_GET()
    assert json_response(handler) == (500, {"error": "伺服器處理失敗，請稍後再試"})


@pytest.fixture
def fake_openai_build(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("測試不得讀取模型設定或建立網路 client")

    monkeypatch.setattr(openai_client, "dotenv_values", forbidden)
    monkeypatch.setattr(openai_client, "OpenAI", forbidden)
    build = Mock(return_value=OfflineLLM())
    monkeypatch.setattr(openai_client, "build", build)
    return build


def test_factory_openai_delegates_build(fake_openai_build):
    assert create_llm("openai") is fake_openai_build.return_value
    fake_openai_build.assert_called_once_with()
    assert isinstance(create_llm("offline"), OfflineLLM)
    with pytest.raises(ValueError):
        create_llm("unsupported")


def test_eval_cli_accepts_openai_without_network(tmp_path, fake_openai_build):
    out = tmp_path / "eval.json"
    assert eval_run.main(["--set", "dev", "--llm", "openai", "--out", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["llm"] == "openai"
    assert payload["metrics"]["total"] == 10
    assert payload["metrics"]["hard_gates_passed"]
    fake_openai_build.assert_called_once_with()


def test_server_cli_accepts_openai_without_binding(monkeypatch, fake_openai_build):
    http_server = SimpleNamespace(
        serve_forever=Mock(side_effect=KeyboardInterrupt), server_close=Mock()
    )
    constructor = Mock(return_value=http_server)
    monkeypatch.setattr(server, "ThreadingHTTPServer", constructor)
    assert server.main(["--llm", "openai", "--port", "8765"]) == 0
    assert constructor.call_args.args[0] == ("127.0.0.1", 8765)
    http_server.serve_forever.assert_called_once_with()
    http_server.server_close.assert_called_once_with()
    fake_openai_build.assert_called_once_with()


@pytest.mark.parametrize("field", ["title", "body"])
def test_ask_masks_pii_in_all_document_views(field):
    from dataclasses import replace

    originals = ("0912345678", "0987-654-321", "customer@example.com", "A123456789")
    content = "客戶資料：" + "、".join(originals)
    public = replace(doc("FAQ-01"), **{field: content})
    ticket = replace(doc("TKT-01", visibility="internal", type="ticket"), **{field: content})
    assistant = Assistant.__new__(Assistant)
    assistant.docs = [public, ticket]
    assistant.retriever = AllRetriever()
    assistant.llm = ScriptedLLM()
    assistant.as_of = __import__("datetime").date(2026, 11, 29)
    assistant._by_id = {d.doc_id: d for d in assistant.docs}

    out = assistant.ask("濾網多久換")

    assert out["escalate"] is False
    assert [d["doc_id"] for d in out["citations"]] == ["FAQ-01"]
    assert [d["doc_id"] for d in out["agent_refs"]] == ["TKT-01"]
    serialized = json.dumps(out, ensure_ascii=False)
    for original in originals:
        assert original not in serialized
    for documents in (out["citations"], out["agent_refs"]):
        assert documents[0][field] == "客戶資料：[手機]、[手機]、[信箱]、[身分證]"
    assert getattr(public, field) == content
    assert getattr(ticket, field) == content
