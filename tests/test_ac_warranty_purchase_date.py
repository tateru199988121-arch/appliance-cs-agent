"""R1（第二輪複審必修）：故障日不得蓋掉購買日。基準日 DAY = 2026-11-29。

期望值從需求手算（到期日 = 購買日 +2 年 -1 天）：
- 2024-01-10 買 → 到 2026-01-09 → 已過期；故障日 2026-11-20 若被當購買日會得 2028-11-19。
- 2023-01-10 買 → 到 2025-01-09 → 已過期。
"""
from app.customer_agent import _resolve_purchase_date
from tests.test_ac_warranty_guard import ANSWER, SEARCH, _bot


def _talk(tmp_path, *turns):
    bot = _bot(tmp_path, *([SEARCH, ANSWER] * len(turns)))
    cid, result = None, None
    for message in turns:
        result = bot.customer_chat(cid, message)
        cid = result["conversation_id"]
    return result


def test_fault_date_in_later_message_keeps_purchase_date(tmp_path):
    result = _talk(tmp_path, "冷氣不冷，2024/01/10 買的", "2026/11/20 開始不冷，還在保固內嗎？")
    assert "2028-11-19" not in result["text"]
    assert "保固到 2026-01-09，目前已超過期限" in result["text"]


def test_fault_date_after_warranty_answer_keeps_purchase_date(tmp_path):
    result = _talk(tmp_path, "冷氣不冷，2024/01/10 買的，還在保固內嗎？", "2026/11/20 又不冷了，保固呢？")
    assert "2028-11-19" not in result["text"]
    assert "保固到 2026-01-09，目前已超過期限" in result["text"]


def test_only_fault_date_asks_instead_of_asserting(tmp_path):
    result = _talk(tmp_path, "冷氣 2026/11/20 開始不冷，還在保固內嗎？")
    assert "2028-11-19" not in result["text"]
    assert "目前在期限" not in result["text"]


def test_bare_date_reply_is_purchase_date(tmp_path):
    result = _talk(tmp_path, "冷氣不冷", "2023/01/10", "還在保固內嗎？")
    assert "保固到 2025-01-09，目前已超過期限" in result["text"]


def test_later_message_corrects_field_value():
    conversation = {}
    _resolve_purchase_date(conversation, "冷氣不冷", {"purchase_date": "2025/01/10"})
    assert _resolve_purchase_date(conversation, "我記錯了，是 2023/01/10 買的", {}) == ("2023-01-10", False)
