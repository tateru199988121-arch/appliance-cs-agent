"""R1（複審必修）：保固程式把關不得對顧客說錯到期日。基準日 DAY = 2026-11-29。

期望值全部從需求原文手算，不取自程式輸出：保固 = 購買日起兩年（到期日 = 購買日 +2 年 -1 天）。
- 2024-01-10 買 → 到 2026-01-09 → 以 2026-11-29 計已過期。
- 2025-01-10 買 → 到 2027-01-09 → 在期限內。
- 2023-01-10 買 → 到 2025-01-09 → 已過期。
"""
from tests.test_ac_agent_loop import action
from tests.test_ac_customer_chat import RecordingModel, make_bot

ANSWER = action("answer", {"text": "請先確認濾網與設定。", "citations": ["FAQ-PUBLIC"]})
SEARCH = action("search_public", {"query": "冷氣不冷"})


def _bot(tmp_path, *actions):
    return make_bot(tmp_path, RecordingModel(*actions))


def test_two_dates_in_one_message_are_not_asserted_as_purchase_date(tmp_path):
    """同句兩個日期（開始不冷 2026/11/20、購買 2024/01/10）不能挑第一個當購買日。

    正解：2024-01-10 買已於 2026-01-09 過期；錯誤輸出會說保固到 2028-11-19。
    程式無法確定哪個是購買日時，不斷言任何到期日，改請顧客指明購買日。
    """
    bot = _bot(tmp_path, SEARCH, ANSWER)
    result = bot.customer_chat(None, "冷氣 2026/11/20 開始不冷，是 2024/01/10 買的，還在保固內嗎？")
    assert "2028-11-19" not in result["text"]
    assert "目前在期限" not in result["text"]
    assert "購買日" in result["text"]


def test_corrected_purchase_date_uses_latest(tmp_path):
    """先說 2025/01/10，再更正為 2023/01/10：到 2025-01-09，已過期，不得沿用 2027-01-09。"""
    bot = _bot(tmp_path, SEARCH, ANSWER, SEARCH, ANSWER)
    first = bot.customer_chat(None, "冷氣不冷，2025/01/10 買的，還在保固內嗎？")
    assert "保固到 2027-01-09，目前在期限" in first["text"]
    second = bot.customer_chat(first["conversation_id"], "我記錯了，是 2023/01/10 買的，還在保固內嗎？")
    assert "2027-01-09" not in second["text"]
    assert "保固到 2025-01-09，目前已超過期限" in second["text"]


def test_warranty_sentence_not_repeated_when_topic_changes(tmp_path):
    """問完保固後改問濾網：本輪沒問保固，不再硬塞保固句。"""
    bot = _bot(tmp_path, SEARCH, ANSWER, SEARCH, ANSWER)
    first = bot.customer_chat(None, "冷氣不冷，2025/01/10 買的，還在保固內嗎？")
    assert "保固到 2027-01-09" in first["text"]
    second = bot.customer_chat(first["conversation_id"], "那濾網要怎麼清？")
    assert "保固" not in second["text"]
    assert "2027-01-09" not in second["text"]


def test_model_chinese_date_is_not_duplicated(tmp_path):
    """模型已用「2027 年 1 月 9 日」寫出到期日時，不再重複補一整段保固說明。"""
    text = "保固到 2027 年 1 月 9 日，目前在期限內，請先確認濾網。"
    bot = _bot(tmp_path, SEARCH, action("answer", {"text": text, "citations": ["FAQ-PUBLIC"]}))
    result = bot.customer_chat(None, "冷氣不冷，2025/01/10 買的，還在保固內嗎？")
    assert result["text"].count("保固到") == 1
