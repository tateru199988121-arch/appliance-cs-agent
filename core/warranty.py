"""依購買日起算兩年的保固日期計算。"""
from datetime import date, timedelta
import re


def last_day(purchase_date: date) -> date:
    if purchase_date.month == 2 and purchase_date.day == 29:
        anniversary = date(purchase_date.year + 2, 3, 1)
    else:
        anniversary = purchase_date.replace(year=purchase_date.year + 2)
    return anniversary - timedelta(days=1)


def check(purchase_date: str, as_of: date) -> dict:
    if not isinstance(purchase_date, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", purchase_date):
        raise ValueError("參數不正確")
    purchased = date.fromisoformat(purchase_date)
    if purchased > as_of:
        return {"error": "購買日晚於今天"}
    end = last_day(purchased)
    return {
        "purchase_date": purchase_date, "last_day": end.isoformat(), "within": as_of <= end,
        "doc_id": "FAQ-119", "note": "在期限內也不代表維修都不收費，是否屬保固範圍由客服核對",
    }
