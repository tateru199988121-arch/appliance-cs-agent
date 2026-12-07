"""期望值依據：docs/規格.md「個資遮罩」。"""
import pytest

from core.pii import mask


def test_masks_phone_email_id():
    text = "我是0900-000-123，也可打0900000456，信箱 amy@example.com，身分證 A123456789"
    assert mask(text) == "我是[手機]，也可打[手機]，信箱 [信箱]，身分證 [身分證]"


def test_keeps_model_numbers():
    assert mask("AP-300 買了 2026 年，花了 5990 元") == "AP-300 買了 2026 年，花了 5990 元"


@pytest.mark.parametrize("personal,replacement", [
    ("０９１２－３４５－６７８", "[手機]"),
    ("0912 345 678", "[手機]"),
    ("+886912345678", "[手機]"),
    ("+886-912-345-678", "[手機]"),
    ("a123456789", "[身分證]"),
    ("amy＠example.com", "[信箱]"),
])
def test_masks_additional_formats_without_changing_surrounding_text(personal, replacement):
    assert mask(f"ＡＰ－３００，聯絡：{personal}；金額５９９０元。") == (
        f"ＡＰ－３００，聯絡：{replacement}；金額５９９０元。"
    )


def test_keeps_order_numbers_and_non_pii_digits():
    text = "AP-300 買了 2026 年，花了 5990 元；訂單 20261129001234、109123456789、091234567890"
    assert mask(text) == text
