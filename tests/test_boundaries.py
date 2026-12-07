"""依據：docs/規格.md「資料夾邊界」。"""
import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LOCAL = {"core", "retrieval", "llm", "app", "eval", "tests"}


def imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield "<relative>" if node.level else node.module.split(".")[0]


@pytest.mark.parametrize("folder", ["core", "retrieval", "llm"])
def test_layer_imports(folder):
    allowed_local = {"core", folder}
    for path in (ROOT / folder).rglob("*.py"):
        for name in imports(path):
            assert name != "<relative>", f"{path}: 請用絕對 import"
            if name in LOCAL:
                assert name in allowed_local, f"{path} 不可 import {name}"
            elif folder == "core":
                assert name in sys.stdlib_module_names, f"{path} 只能用標準庫：{name}"
