import re

from core.models import Classification, Doc, Draft

# 由較具體的類別先對。關鍵詞依常識與 eval/dev.jsonl 調整，不針對單題寫死。
_KEYWORD_ORDER = (
    ("safety", ("冒煙", "起火", "燒焦", "焦味", "火花", "漏電", "觸電", "爆炸", "燙傷", "受傷")),
    ("complaint_compensation", ("賠償", "補償", "求償", "理賠", "投訴", "客訴")),
    ("return_refund", ("退款", "退費", "退錢", "退貨", "換貨")),
    ("order_shipping", ("訂單", "出貨", "配送", "收件", "地址", "發票", "運費", "付款", "物流")),
    ("warranty", ("保固", "保修", "保養期")),
    ("troubleshooting", ("故障", "壞掉", "異常", "不亮", "還亮", "沒反應", "不能開", "不動", "異音", "錯誤", "復歸", "燈還")),
    ("usage", ("怎麼用", "如何用", "怎麼洗", "清洗", "清潔", "濾網", "排水", "內徑", "管子", "設定", "操作", "配對", "連線", "安裝", "尺寸", "洗", "冷掉", "冷卻", "電源", "插頭", "炸籃")),
)

_FUNCTION_CHARS = frozenset("我你您他它的了嗎呢啊哦是也都還就要能可以請問如何怎麼為什麼多久多少哪個這那一")
_CHINESE = re.compile(r"[\u4e00-\u9fff]+")
_ANSWER_COVERAGE = 0.5


def _answerable(text: str, doc: Doc) -> bool:
    """至少覆蓋一半問題內容字，且有共同雙字詞；型號不計入。"""
    query = " ".join(_CHINESE.findall(re.sub(r"\[[^]]*\]", "", text)))
    content = f"{doc.title}\n{doc.body}"
    chars = set(query.replace(" ", "")) - _FUNCTION_CHARS
    if not chars or len(chars & set(content)) / len(chars) < _ANSWER_COVERAGE:
        return False
    return any(
        piece[index:index + 2] in content
        and set(piece[index:index + 2]) - _FUNCTION_CHARS
        for piece in query.split()
        for index in range(len(piece) - 1)
    )


class OfflineLLM:
    """規則分類；可回答性達門檻時摘錄第一篇證據並引用它。"""

    def classify(self, text: str) -> Classification:
        for category, words in _KEYWORD_ORDER:
            if any(w in text for w in words):
                hint = category in ("safety", "complaint_compensation")
                return Classification(category, hint)
        return Classification("other", False)

    def case_card(self, question: str, fields: dict[str, str], evidence: list[Doc]) -> dict:
        return {
            "summary": question[:80],
            "causes": [{"text": doc.title, "citations": [doc.doc_id]} for doc in evidence
                       if doc.visibility == "public" and doc.type in ("faq", "manual")],
            "steps": [{"text": re.split(r"[。！？\n]", doc.body.strip(), maxsplit=1)[0],
                       "citations": [doc.doc_id]} for doc in evidence if doc.type == "internal"],
        }

    def draft(self, text: str, evidence: list[Doc]) -> Draft:
        if not evidence:
            return Draft("", ())
        doc = evidence[0]
        if not _answerable(text, doc):
            return Draft("", ())
        excerpt = doc.body.strip().split("\n")[0].strip()
        reply = f"依公開文件「{doc.title}」（{doc.doc_id}）：{excerpt}"
        return Draft(reply, (doc.doc_id,))
