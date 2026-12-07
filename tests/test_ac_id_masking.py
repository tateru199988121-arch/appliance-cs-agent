"""任務 62：含有效卡號數字的隨機編號仍可用，內容中的卡號仍須遮罩。"""
import json
from uuid import UUID

import pytest

from app import ac_service
from app.ac_service import AcAssistant
from tests.test_ac_agent_loop import action
from tests.test_ac_customer_chat import RecordingModel, make_bot


ID_HEX = "ab" + "4111111111111111" + "cdef0123456789"
CARD = "4111 1111 1111 1111"
QUESTION = "冷氣開了很久都不冷"


@pytest.fixture
def fixed_uuid(monkeypatch):
    identifier = UUID(hex=ID_HEX)
    monkeypatch.setattr(ac_service, "uuid4", lambda: identifier)
    return identifier.hex


def test_conversation_id_survives_masking_and_next_turn(fixed_uuid):
    bot = AcAssistant()
    first = bot.customer_chat(None, QUESTION)
    assert first["conversation_id"] == fixed_uuid
    second = bot.customer_chat(first["conversation_id"], "QL-W28")
    assert second["conversation_id"] == fixed_uuid
    assert second["type"] == "answer"


def test_case_id_survives_status_masking(fixed_uuid):
    bot = AcAssistant()
    created = bot.customer_create_case(QUESTION, [], {}, "find_agent")
    assert created["case_id"] == fixed_uuid
    status = bot.customer_status(created["case_id"])
    assert status["case_id"] == fixed_uuid
    assert bot.agent_trace(status["case_id"])["steps"]


def test_trace_and_file_preserve_case_id(fixed_uuid, tmp_path):
    bot = AcAssistant(trace_dir=tmp_path)
    created = bot.customer_create_case(QUESTION, [], {}, "find_agent")
    trace = bot.agent_trace(created["case_id"])
    assert trace["case_id"] == fixed_uuid
    rows = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text(
        encoding="utf-8").splitlines()]
    assert rows
    assert all(row["case_id"] == fixed_uuid for row in rows)


def test_card_in_content_still_masked(fixed_uuid, tmp_path):
    model = RecordingModel(
        action("search_public", {"query": QUESTION}),
        action("answer", {"text": f"請確認濾網，卡號 {CARD}。", "citations": ["FAQ-PUBLIC"]}))
    bot = make_bot(tmp_path, model)
    question = f"{QUESTION}，卡號 {CARD}"
    chat = bot.customer_chat(None, question)
    assert chat["conversation_id"] == fixed_uuid
    assert "[卡號]" in chat["text"]
    assert "[卡號]" in model.states[0]["messages"][0]
    created = bot.customer_create_case(question, [], {}, "find_agent",
                                       conversation_id=chat["conversation_id"])
    case_id = created["case_id"]
    trace = bot.agent_trace(case_id)
    assert "[卡號]" in trace["steps"][-4]["detail"]["masked_question"]
    bot.agent_ask(case_id, ["model"], note=f"卡號 {CARD}")
    waiting = bot.customer_status(case_id)
    assert waiting["case_id"] == fixed_uuid
    assert "[卡號]" in waiting["message"]
    bot.agent_reply(case_id, f"請確認濾網，卡號 {CARD}。")
    closed = bot.customer_status(case_id)
    assert closed["case_id"] == fixed_uuid
    assert "[卡號]" in closed["reply"]
    for output in (chat, model.states, trace, waiting, closed):
        assert CARD not in json.dumps(output, ensure_ascii=False)
