from datetime import datetime
from pathlib import Path

from core.models import Doc

_REQUIRED = ("doc_id", "type", "visibility", "title", "effective_from", "effective_to", "secrets")
_TYPES = {"faq", "manual", "internal", "ticket"}
_VIS = {"public", "internal"}


def _parse_date(value: str, allow_empty: bool):
    value = value.strip()
    if allow_empty and not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d").date()


def _parse_file(path: Path) -> Doc:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ValueError(f"{path.name}: 沒有 front matter")
    rest = text[3:]
    if rest.startswith("\n"):
        rest = rest[1:]
    end = rest.find("\n---")
    if end < 0:
        raise ValueError(f"{path.name}: front matter 沒有結束")
    header, body = rest[:end], rest[end + 4:].lstrip("\n")
    fields: dict[str, str] = {}
    for line in header.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"{path.name}: 無法解析 {line!r}")
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    missing = [k for k in _REQUIRED if k not in fields]
    if missing:
        raise ValueError(f"{path.name}: 缺少欄位 {missing}")
    if path.stem != fields["doc_id"]:
        raise ValueError(f"{path.name}: 檔名與 doc_id 不符")
    if fields["type"] not in _TYPES:
        raise ValueError(f"{path.name}: type 不合法")
    if fields["visibility"] not in _VIS:
        raise ValueError(f"{path.name}: visibility 不合法")
    secrets = tuple(s.strip() for s in fields["secrets"].split(",") if s.strip())
    return Doc(
        doc_id=fields["doc_id"],
        type=fields["type"],
        visibility=fields["visibility"],
        title=fields["title"],
        body=body,
        effective_from=_parse_date(fields["effective_from"], False),
        effective_to=_parse_date(fields["effective_to"], True),
        secrets=secrets,
    )


def load_docs(directory: Path) -> list[Doc]:
    """讀取 directory 下所有 .md（front matter 格式見規格），依 doc_id 排序。格式錯誤丟 ValueError。"""
    docs = [_parse_file(p) for p in directory.glob("*.md") if p.is_file()]
    return sorted(docs, key=lambda d: d.doc_id)
