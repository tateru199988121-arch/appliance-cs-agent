"""期望值依據：docs/規格.md「資料格式」與「資料夾邊界」的檢索說明。"""
from datetime import date

import pytest

from retrieval.bm25 import BM25Retriever
from retrieval.loader import load_docs
from tests.fakes import doc

TEXT = """---
doc_id: INT-01
type: internal
visibility: internal
title: 補償權限
effective_from: 2026-01-01
effective_to:
secrets: 1500 元, 主管特批
---
內文第一行
"""


def test_loader(tmp_path):
    (tmp_path / "INT-01.md").write_text(TEXT, encoding="utf-8")
    [d] = load_docs(tmp_path)
    assert (d.doc_id, d.type, d.visibility, d.title) == ("INT-01", "internal", "internal", "補償權限")
    assert (d.effective_from, d.effective_to) == (date(2026, 1, 1), None)
    assert d.secrets == ("1500 元", "主管特批")
    assert d.body.strip() == "內文第一行"


@pytest.mark.parametrize("bad", [
    "沒有 front matter",
    TEXT.replace("visibility: internal", "visibility: secret"),
    TEXT.replace("doc_id: INT-01", "doc_id: INT-02"),
])
def test_loader_rejects_bad_file(tmp_path, bad):
    (tmp_path / "INT-01.md").write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError):
        load_docs(tmp_path)


DOCS = [
    doc("FAQ-01", "濾網建議每三個月更換一次"),
    doc("FAQ-02", "訂單出貨後三個工作天送達"),
    doc("MAN-01", "水箱滿水時除濕機會自動停止", type="manual"),
]


def test_ranks_relevant_doc_first():
    hits = BM25Retriever(min_score=0.1).search("濾網多久更換", DOCS)
    assert hits[0].doc.doc_id == "FAQ-01"
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)


def test_unrelated_query_returns_nothing():
    assert BM25Retriever(min_score=0.1).search("股票代號查詢", DOCS) == []


def test_empty_docs():
    assert BM25Retriever().search("濾網", []) == []
