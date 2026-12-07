import re

_PHONE = re.compile(
    r"(?<![A-Za-zＡ-Ｚａ-ｚ0-9０-９+＋])(?:"
    r"[0０][9９][0-9０-９]{2}[-－ .]?[0-9０-９]{3}[-－ .]?[0-9０-９]{3}"
    r"|[0０][9９][-－ ][0-9０-９]{4}[-－ ][0-9０-９]{4}"
    r"|[+＋]?[8８][8８][6６][-－ ]?[9９][0-9０-９]{2}[-－ ]?[0-9０-９]{3}[-－ ]?[0-9０-９]{3}"
    r")(?![0-9０-９])"
)
_LANDLINE = re.compile(
    r"(?<![A-Za-z0-9０-９])(?:"
    r"[（(][0０][2-8２-８][0-9０-９]?[）)][-－ ]?"
    r"|[0０][2-8２-８][0-9０-９]?[-－ ]"
    r")[0-9０-９]{3,4}[-－ ]?[0-9０-９]{3,4}(?![0-9０-９])"
)
_EMAIL = re.compile(
    r"[A-Za-zＡ-Ｚａ-ｚ0-9０-９.．_＿%％+＋\-－]+[@＠]"
    r"[A-Za-zＡ-Ｚａ-ｚ0-9０-９.．\-－]+[.．][A-Za-zＡ-Ｚａ-ｚ]{2,}"
)
_ID = re.compile(r"(?<![A-Za-zＡ-Ｚａ-ｚ0-9０-９])[A-Za-zＡ-Ｚａ-ｚ][0-9０-９]{9}(?![A-Za-zＡ-Ｚａ-ｚ0-9０-９])")
_ORDER_LABEL = re.compile(r"(?:訂單編號|訂單|單號|序號)[\s:：#]*$")
_CARD = re.compile(r"(?<![0-9０-９])(?:[0-9]{16}|[0-9]{4}([ -])[0-9]{4}\1[0-9]{4}\1[0-9]{4})(?![0-9０-９])")


def _mask_id(match: re.Match) -> str:
    if _ORDER_LABEL.search(match.string[:match.start()]):
        return match.group()
    return "[身分證]"


def _mask_card(match: re.Match) -> str:
    if _ORDER_LABEL.search(match.string[:match.start()]):
        return match.group()
    digits = [int(char) for char in match.group() if char.isdecimal()]
    total = sum((2 * digit - 9 if digit >= 5 else 2 * digit) if i % 2 == 0 else digit
                for i, digit in enumerate(digits))
    return "[卡號]" if total % 10 == 0 else match.group()


def mask(text: str) -> str:
    """遮罩手機、市話、信箱、身分證及有效卡號，保留訂單序號語境。"""
    text = _CARD.sub(_mask_card, text)
    text = _PHONE.sub("[手機]", text)
    text = _LANDLINE.sub("[電話]", text)
    text = _EMAIL.sub("[信箱]", text)
    text = _ID.sub(_mask_id, text)
    return text
