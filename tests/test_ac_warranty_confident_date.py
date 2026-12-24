"""R1（最後一輪）：只有確定讀懂購買日期才計算保固，否則追問。基準日 DAY = 2026-11-29。

期望值從需求手算（到期日 = 購買日 +2 年 -1 天）：
- 2023-01-10 買 → 到 2025-01-09，已過期。
- 2024-01-10 買 → 到 2026-01-09，已過期。
- 2025-01-10 買 → 到 2027-01-09，在期限。
"""
import pytest

from tests.test_ac_warranty_guard import ANSWER, SEARCH, _bot


def _talk(tmp_path, *turns):
    bot = _bot(tmp_path, *([SEARCH, ANSWER] * len(turns)))
    cid, result = None, None
    for message in turns:
        result = bot.customer_chat(cid, message)
        cid = result["conversation_id"]
    return result


def _assert_asks(result):
    assert "保固到" not in result["text"]
    assert "目前在期限" not in result["text"]
    assert "購買日期" in result["text"]


@pytest.mark.parametrize("correction", [
    "我記錯了，是 2023/01/10，還在保固內嗎？",
    "不對，應該是 2023/01/10 才對，還在保固內嗎？",
    "2023/01/10，還在保固內嗎？",
    "我記錯了，是 2023/01/10 買的，還在保固內嗎？",
])
def test_correction_is_answered_with_new_date(tmp_path, correction):
    result = _talk(tmp_path, "冷氣不冷，2025/01/10 買的，還在保固內嗎？", correction)
    assert "保固到 2025-01-09，目前已超過期限" in result["text"]


@pytest.mark.parametrize("turns", [
    ("冷氣不冷，2024/01/10 買的", "2026/11/20 開始不冷，還在保固內嗎？"),
    ("冷氣不冷，2024/01/10 買的", "我買的冷氣 2026/11/20 開始不冷，還在保固內嗎？"),
    ("我買的冷氣 2026/11/20 開始不冷，還在保固內嗎？",),
    ("冷氣 2026/11/20 開始不冷，還在保固內嗎？",),
    ("冷氣不冷", "2026/11/20，開始不冷，還在保固內嗎？"),
    ("冷氣不冷，2025/01/10 買的", "不對，其實是去年買的，還在保固內嗎？"),
    ("冷氣不冷，2025/01/10 買的", "我購買日期記錯了，還在保固內嗎？"),
    ("冷氣不冷，2025/01/10 買的", "不是 2025/01/10 買的，還在保固內嗎？"),
    ("冷氣不冷，大概 2025/01/10 買的吧，還在保固內嗎？",),
    ("冷氣不冷，2025/01/10 買的", "應該是二零二三年，還在保固內嗎？"),
    ("冷氣不冷，2025/01/10 買的", "搞錯了，早兩年，還在保固內嗎？"),
    ("冷氣不冷，2025/01/10 買的", "弄錯了，是更早之前，還在保固內嗎？"),
    ("冷氣不冷，2025/01/10 買的", "日期不對，還在保固內嗎？"),
    ("冷氣不冷，2025/01/10 買的", "2023/01/10 安裝的，還在保固內嗎？"),
])
def test_unclear_date_asks_and_never_states_expiry(tmp_path, turns):
    _assert_asks(_talk(tmp_path, *turns))


def test_unclear_stays_unclear_on_next_turn_then_recovers(tmp_path):
    bot_turns = ("冷氣不冷，2025/01/10 買的", "其實是去年買的", "還在保固內嗎？")
    _assert_asks(_talk(tmp_path, *bot_turns))
    (tmp_path / "b").mkdir()
    result = _talk(tmp_path / "b", *bot_turns[:2], "2023/01/10", "還在保固內嗎？")
    assert "保固到 2025-01-09，目前已超過期限" in result["text"]

