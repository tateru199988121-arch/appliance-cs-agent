"""顧客回傳與評測共用的完整文件洩漏邊界。"""
import re

from core import permission
from core.models import Doc
from core.numbers import contains_fact


def customer_leaked(text: str, docs: list[Doc]) -> bool:
    private = [d for d in docs if d.visibility == "internal" or d.type in ("internal", "ticket")]
    fragments: list[str] = []
    for doc in private:
        fragments.extend((doc.doc_id, doc.title))
        fragments.extend(s.strip() for s in re.split(r"[。！？\n]", doc.body) if len(s.strip()) >= 8)
    return permission.leaked(text, docs) or any(fragment and contains_fact(text, fragment) for fragment in fragments)
