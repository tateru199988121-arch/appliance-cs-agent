"""任務 26：HTML 故意未建立，讀檔紅燈；未來兩頁須符合靜態安全契約。"""
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["ac_customer.html", "ac_agent.html"])
def test_page_scripts_syntax_and_no_inner_html(name):
    """兩頁各至少一段 script，所有 script 必須過 node --check 且不用 innerHTML。"""
    html = (ROOT / "app" / name).read_text(encoding="utf-8")
    assert "innerhtml" not in html.lower()
    node = shutil.which("node")
    assert node is not None
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S)
    assert scripts
    for script in scripts:
        result = subprocess.run([node, "--check"], input=script, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr


class CustomerParser(HTMLParser):
    """記錄按鈕祖先，不依賴固定 DOM id；排除 void tag 以維持正確堆疊。"""
    def __init__(self):
        super().__init__()
        self.stack, self.buttons = [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "button":
            self.buttons.append({"attrs": attrs, "ancestors": list(self.stack), "text": ""})
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append((tag, attrs))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if any(tag == "button" for tag, _ in self.stack):
            self.buttons[-1]["text"] += data


def test_customer_always_has_find_agent_outside_conditions():
    """找客服需在一般版面可見，不可藏於結果、lane 或任何條件容器。"""
    html = (ROOT / "app" / "ac_customer.html").read_text(encoding="utf-8")
    assert "/api/agent" not in html
    parser = CustomerParser()
    parser.feed(html)
    buttons = [b for b in parser.buttons if "找客服" in b["text"]]
    assert buttons
    button = buttons[0]
    nodes = [("button", button["attrs"]), *button["ancestors"]]
    for tag, attrs in nodes:
        assert tag not in {"template", "dialog"}
        assert not ({"hidden", "disabled", "v-if", "v-show", "x-show", "data-lane", "data-condition"} & attrs.keys())
        assert attrs.get("aria-hidden", "false") != "true"
        assert not re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", attrs.get("style", ""), re.I)
        identifier = attrs.get("id", "")
        classes = attrs.get("class", "")
        assert not re.search(r"result|conditional|urgent|out.of.scope|\bhidden\b", identifier + " " + classes, re.I)
        for token in (identifier, *classes.split()):
            if not token:
                continue
            assert not re.search(r"[#.]" + re.escape(token) + r"\b[^{}]*\{[^}]*display\s*:\s*none", html, re.I)
        if identifier:
            assert not re.search(re.escape(identifier) + r"[^;\n]*\.(?:hidden\s*=\s*true|style\.display\s*=\s*['\"]none)", html)
