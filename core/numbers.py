"""數值與單位的共用正規化、擷取及子字串比對。"""

import re
import unicodedata
from decimal import Decimal


_DIGITS = dict(zip("零〇一二兩三四五六七八九", (0, 0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
_PLACES = {"十": 10, "百": 100, "千": 1000}
_CHINESE = "零〇一二兩三四五六七八九十百千"
_NUMBER = rf"(?:\d+(?:\.\d+)?|[{_CHINESE}]+)"
_UNIT = "個日曆日|日曆日|個工作日|工作日|個月|小時|分鐘|公升|毫升|公分|毫米|公尺|天|日|月|年|秒|元|坪|%|度"
_ALIASES = {"天": "日", "個日曆日": "日", "日曆日": "日", "個工作日": "工作日"}
_SEPARATOR = re.compile(r"([至到~-])")
_VALUE = re.compile(
    rf"(?<![\d.{_CHINESE}])(?P<numbers>{_NUMBER}(?:[至到~-]{_NUMBER})*)(?P<unit>{_UNIT})"
)
_DATE = re.compile(rf"(?<![\d.{_CHINESE}])(?:{_NUMBER}年)?{_NUMBER}月{_NUMBER}[日號]")
_ARABIC = re.compile(r"\d+(?:\.\d+)?")


def _arabic(number: str) -> str:
    if number[0] not in _DIGITS and number[0] not in _PLACES:
        return number
    if not any(char in _PLACES for char in number):
        return "".join(str(_DIGITS[char]) for char in number)
    total = 0
    digit = None
    for char in number:
        if char in _PLACES:
            total += (1 if digit is None else digit) * _PLACES[char]
            digit = None
        else:
            digit = _DIGITS[char]
    return str(total + (digit or 0))


def normalize(text: str) -> str:
    """統一字寬、數值與單位，範圍的各端點均補上單位。"""
    folded = re.sub(r"[\s,]", "", unicodedata.normalize("NFKC", text))

    def replace(match: re.Match) -> str:
        unit = _ALIASES.get(match["unit"], match["unit"])
        parts = _SEPARATOR.split(match["numbers"])
        return "".join(_arabic(part) + unit if i % 2 == 0 else part
                       for i, part in enumerate(parts))

    return _VALUE.sub(replace, folded)


def number_units(text: str) -> set[tuple[str, str]]:
    """擷取完整數字與單位；排除日期整段及四位數年份。"""
    folded = _DATE.sub(" ", normalize(text))
    values = set()
    for match in _VALUE.finditer(folded):
        number, unit = match["numbers"], match["unit"]
        if unit == "月":
            if folded[match.end():match.end() + 1] in tuple("日號份起底初中前後"):
                continue
            unit = "個月"
        elif unit == "年":
            if len(number) == 4 and number.isdecimal():
                continue
            number = format(Decimal(number) * 12, "f")
            if "." in number:
                number = number.rstrip("0").rstrip(".")
            unit = "個月"
        values.add((number, unit))
    return values


def contains_fact(reply: str, required: str) -> bool:
    """正規化後比對子字串，其中的數字必須完整匹配。"""
    required = normalize(required)
    parts = []
    start = 0
    for match in _ARABIC.finditer(required):
        parts.append(re.escape(required[start:match.start()]))
        parts.append(r"(?<![\d.])" + re.escape(match[0]) + r"(?![\d.])")
        start = match.end()
    parts.append(re.escape(required[start:]))
    return re.search("".join(parts), normalize(reply)) is not None
