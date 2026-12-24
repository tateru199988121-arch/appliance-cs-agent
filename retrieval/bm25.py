import math
import re
from collections import Counter

from core.models import Doc, Hit

_TERM = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*|[\u4e00-\u9fff]+")
_MODEL = re.compile(r"[a-z]+-\d+", re.IGNORECASE)
_GENERIC_TERMS = frozenset(("設定", "操作", "使用", "處理"))

K1 = 1.5
B = 0.75


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for piece in _TERM.findall(text):
        if piece.isascii():
            tokens.append(piece.lower())
        elif len(piece) == 1:
            tokens.append(piece)
        else:
            tokens.extend(piece[i:i + 2] for i in range(len(piece) - 1))
    return tokens


class BM25Retriever:
    """中文雙字詞＋英數詞 BM25，以不重複查詢詞數的平方根正規化。"""

    def __init__(self, min_score: float = 0.5):
        self.min_score = min_score

    def search(self, query: str, docs: list[Doc], k: int = 3) -> list[Hit]:
        if not docs:
            return []
        q_terms = set(tokenize(query)) - _GENERIC_TERMS
        if not q_terms:
            return []
        query_models = {term for term in q_terms if _MODEL.fullmatch(term)}
        tokenized = [tokenize(f"{d.title}\n{d.body}") for d in docs]
        n = len(docs)
        avgdl = sum(len(t) for t in tokenized) / n
        df: Counter[str] = Counter()
        for terms in tokenized:
            df.update(set(terms))
        hits: list[Hit] = []
        for doc, terms in zip(docs, tokenized):
            tf = Counter(terms)
            doc_models = {term for term in tf if _MODEL.fullmatch(term)}
            if query_models and doc_models and query_models.isdisjoint(doc_models):
                continue
            if not (q_terms - query_models).intersection(tf):
                continue
            dl = len(terms) or 1
            score = 0.0
            for term in q_terms:
                if term not in tf:
                    continue
                idf = math.log(1.0 + (n - df[term] + 0.5) / (df[term] + 0.5))
                freq = tf[term]
                score += idf * (freq * (K1 + 1.0)) / (freq + K1 * (1.0 - B + B * dl / avgdl))
            score /= math.sqrt(len(q_terms))
            if score > 0 and score >= self.min_score:
                hits.append(Hit(doc, score))
        hits.sort(key=lambda h: (-h.score, h.doc.doc_id))
        return hits[:k]
