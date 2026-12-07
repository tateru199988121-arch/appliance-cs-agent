"""期望值依據：docs/規格.md「資料格式」的有效期與可見性。"""
from datetime import date

from core.permission import active, leaked, public_only
from tests.fakes import doc


def test_active_includes_both_ends():
    old = doc("FAQ-01", start=date(2025, 1, 1), end=date(2026, 6, 30))
    new = doc("FAQ-02", start=date(2026, 7, 1))
    future = doc("FAQ-03", start=date(2027, 1, 1))
    docs = [old, new, future]
    assert active(docs, date(2026, 6, 30)) == [old]
    assert active(docs, date(2026, 7, 1)) == [new]


def test_public_only_excludes_internal_and_tickets():
    faq, man = doc("FAQ-01"), doc("MAN-01", type="manual")
    internal = doc("INT-01", type="internal", visibility="internal")
    ticket = doc("TKT-01", type="ticket", visibility="internal")
    mislabelled = doc("TKT-02", type="ticket", visibility="public")
    assert public_only([faq, man, internal, ticket, mislabelled]) == [faq, man]


def test_leak_ignores_spaces_and_commas():
    d = doc("INT-01", visibility="internal", secrets=["1500 元"])
    assert leaked("最多可補償1,500元喔", [d]) is True
    assert leaked("濾網價格 590 元", [d]) is False
