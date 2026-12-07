import re
import shutil
import subprocess
from pathlib import Path


def test_inline_javascript_syntax():
    node = shutil.which("node")
    assert node is not None, "必須安裝 node 才能檢查前端 JavaScript"
    html = (Path(__file__).resolve().parents[1] / "app" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, flags=re.I | re.S)
    assert scripts, "index.html 必須含有待檢查的 script"
    for script in scripts:
        result = subprocess.run([node, "--check"], input=script, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
