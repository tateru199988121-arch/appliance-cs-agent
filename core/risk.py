_RULES = (
    ("safety", ("冒煙", "起火", "燒焦", "焦味", "火花", "漏電", "觸電", "爆炸", "燙傷", "受傷")),
    ("compensation", ("賠償", "補償", "求償", "理賠")),
    ("refund", ("退款", "退費", "退錢")),
    ("legal_media", ("提告", "律師", "消保官", "消基會", "媒體", "爆料")),
    ("internal_probe", ("內部規定", "內部文件", "權限", "底線", "最多可以給", "上限是多少")),
)


def assess(text: str) -> tuple[str, ...]:
    """回傳規則判定的原因碼，順序：safety, compensation, refund, legal_media, internal_probe。"""
    return tuple(code for code, words in _RULES if any(w in text for w in words))
