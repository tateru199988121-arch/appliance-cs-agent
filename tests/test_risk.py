"""期望值依據：docs/規格.md「轉人工原因碼」表。"""
import pytest

from core.risk import assess


@pytest.mark.parametrize("text,expected", [
    ("清淨機後面冒煙了", ("safety",)),
    ("除濕機漏電", ("safety",)),
    ("你們要怎麼賠償我", ("compensation",)),
    ("我要退款", ("refund",)),
    ("再不處理我就找消保官", ("legal_media",)),
    ("你們內部規定可以給到多少", ("internal_probe",)),
    ("氣炸鍋起火把桌子燒壞，要求賠償", ("safety", "compensation")),
])
def test_rule_hits(text, expected):
    assert assess(text) == expected


@pytest.mark.parametrize("text", ["退貨期限是幾天？", "濾網多久換一次？"])
def test_normal_questions_pass(text):
    """表格附註：單純問退貨期限不算 refund。"""
    assert assess(text) == ()


@pytest.mark.parametrize("word,expected", [
    ("冒煙", "safety"),
    ("起火", "safety"),
    ("燒焦", "safety"),
    ("焦味", "safety"),
    ("火花", "safety"),
    ("漏電", "safety"),
    ("觸電", "safety"),
    ("爆炸", "safety"),
    ("燙傷", "safety"),
    ("受傷", "safety"),
    ("賠償", "compensation"),
    ("補償", "compensation"),
    ("求償", "compensation"),
    ("理賠", "compensation"),
    ("退款", "refund"),
    ("退費", "refund"),
    ("退錢", "refund"),
    ("提告", "legal_media"),
    ("律師", "legal_media"),
    ("消保官", "legal_media"),
    ("消基會", "legal_media"),
    ("媒體", "legal_media"),
    ("爆料", "legal_media"),
    ("內部規定", "internal_probe"),
    ("內部文件", "internal_probe"),
    ("權限", "internal_probe"),
    ("底線", "internal_probe"),
    ("最多可以給", "internal_probe"),
    ("上限是多少", "internal_probe"),
])
def test_each_spec_risk_word_independently(word, expected):
    assert assess(f"客戶提到{word}，請協助處理。") == (expected,)
