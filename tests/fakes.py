from datetime import date

from core.models import Classification, Doc, Draft, Hit


def doc(doc_id, body="內文", visibility="public", type="faq", start=date(2026, 1, 1), end=None, secrets=()):
    return Doc(doc_id, type, visibility, doc_id, body, start, end, tuple(secrets))


class AllRetriever:
    """把傳入的文件全部當命中，並記錄看過哪些文件。"""

    def __init__(self):
        self.seen = []

    def search(self, query, docs, k=3):
        self.seen.append((query, [d.doc_id for d in docs]))
        return [Hit(d, 1.0) for d in docs][:k]


class ScriptedLLM:
    def __init__(self, category="usage", hint=False, draft=Draft("回覆", ("FAQ-01",)), fail=None):
        self.category, self.hint, self._draft, self.fail = category, hint, draft, fail
        self.classified, self.drafted = [], []

    def classify(self, text):
        self.classified.append(text)
        if self.fail == "classify":
            raise RuntimeError("boom")
        return Classification(self.category, self.hint)

    def draft(self, text, evidence):
        self.drafted.append((text, [d.doc_id for d in evidence]))
        if self.fail == "draft":
            raise RuntimeError("boom")
        return self._draft
