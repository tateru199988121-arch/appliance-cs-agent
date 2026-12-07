"""任務 40：只以網站規格及公開 KB 驗收商店與嵌入頁的靜態契約。"""
import re
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class Element:
    def __init__(self, tag, attrs=(), parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children, self.parts = [], []

    @property
    def text(self):
        return "".join(p.text if isinstance(p, Element) else p for p in self.parts)

    def all(self):
        return [child for c in self.children for child in [c, *c.all()]]


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Element("document")
        self.stack = [self.root]
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        node = Element(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        self.stack[-1].parts.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].parts.append(data)

    @property
    def nodes(self):
        return self.root.all()

    @property
    def visible_text(self):
        def visible(node):
            if node.tag in {"script", "style", "template"}:
                return ""
            return "".join(visible(p) if isinstance(p, Element) else p for p in node.parts)
        return visible(self.root)


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def kb(doc_id):
    source = (ROOT / "data/kb_ac" / f"{doc_id}.md").read_text(encoding="utf-8")
    _, metadata, body = source.split("---", 2)
    fields = dict(line.split(":", 1) for line in metadata.splitlines() if ":" in line)
    return {k: v.strip() for k, v in fields.items()}, body


def load_shop():
    path = ROOT / "app/ac_shop.html"
    assert path.is_file(), "尚未實作 app/ac_shop.html"
    source = path.read_text(encoding="utf-8")
    return source, Page(source)


def test_shop_identity_sections_and_demo_prices():
    """§5「名稱 AI家電網」「頁首與分類導覽…頁尾」「虛構示範網站，非真實商店」「價格一律標示意價」。"""
    _, page = load_shop()
    text = compact(page.visible_text)
    assert "AI家電網" in text
    for label in ("最新產品", "冷氣", "其他家電", "服務"):
        assert label in text
    for tag, role, aliases in (("header", "banner", "header|masthead"),
                               ("nav", "navigation", "nav|categor"),
                               ("footer", "contentinfo", "footer")):
        assert any(n.tag == tag or n.attrs.get("role") == role
                   or re.search(aliases, n.attrs.get("id", "") + " " + n.attrs.get("class", ""), re.I)
                   for n in page.nodes), tag
    assert "虛構" in text and "示範網站" in text and "非真實商店" in text
    assert "示意價" in text
    for node in page.nodes:
        if any(c.tag not in {"svg", "span", "small", "strong", "b", "em"} for c in node.children):
            continue
        if re.search(r"(?:NT\$|NTD|\$)\s*[\d,]+|[\d,]+\s*元", node.text, re.I):
            assert "示意價" in node.text or (node.parent and "示意價" in node.parent.text)


@pytest.mark.parametrize("model,facts", [
    ("QL-W28", ("窗型冷專",)),
    ("QL-S36H", ("分離式", "一對一", "冷暖", "變頻")),
    ("QL-M2H", ("分離式", "一對二", "冷暖", "變頻")),
])
def test_model_cards_match_public_sources(model, facts):
    """§5「冷氣只列三台…data-model」；FAQ-115「QL-W28：窗型冷專…一對一冷暖變頻…一對二冷暖變頻」；MAN-107「沒有暖房能力」。"""
    metadata, body = kb("FAQ-115")
    assert metadata["visibility"] == "public"
    source_fact = re.search(re.escape(model) + r"[：:]([^；。]+)", body).group(1)
    assert all(fact in source_fact for fact in facts)
    _, page = load_shop()
    cards = [n for n in page.nodes if "data-model" in n.attrs]
    assert sorted(n.attrs["data-model"] for n in cards) == ["QL-M2H", "QL-S36H", "QL-W28"]
    card = next(n for n in cards if n.attrs["data-model"] == model)
    assert model in card.text
    assert all(fact in compact(card.text) for fact in facts)
    if model == "QL-W28":
        metadata, manual = kb("MAN-107")
        assert metadata["visibility"] == "public" and "QL-W28 是窗型冷專，沒有暖房能力" in manual
        assert re.search(r"(?:沒有|不提供|不支援|無)暖房", compact(card.text))


def test_warranty_and_optional_filter_frequency_use_current_public_kb():
    """§5「全機24個月，自購買憑證上的購買日起算（FAQ-119）」「若要寫：每14天（MAN-112）」；同讀原文核對。"""
    metadata, warranty = kb("FAQ-119")
    assert metadata["visibility"] == "public" and not metadata["effective_to"]
    assert "全機保固期限為 24 個月，自購買憑證上的購買日起算" in warranty
    _, page = load_shop()
    text = compact(page.visible_text)
    assert re.search(r"全機.{0,12}24個月", text)
    assert re.search(r"(?:自|從|依).{0,8}購買憑證.{0,12}購買日.{0,6}(?:起算|計算|起計)", text)
    assert not re.search(r"(?:保固.{0,12}18個月|18個月.{0,12}保固)", text)
    metadata, manual = kb("MAN-112")
    assert metadata["visibility"] == "public" and "每 14 天查看一次" in manual
    frequencies = re.findall(r"(?:每|每隔)\s*(\d+)\s*(?:天|日)", page.visible_text)
    assert all(value == "14" for value in frequencies)


def test_shop_excludes_brands_unsupported_claims_and_private_kb():
    """§5「不得出現全國電子、燦坤、燦星」「不得寫…任何內部規定」；比照外洩邊界比對非公開 doc_id、標題與至少8字內文片段。"""
    source, page = load_shop()
    text = compact(page.visible_text)
    exposed = compact(source) + "\n" + text
    for brand in ("全國電子", "燦坤", "燦星"):
        assert brand not in source
    assert not re.search(r"坪|能源效率|能效.{0,3}級|噸|\bkW\b|節能補助|庫存|到貨|退換貨", text, re.I)
    for path in (ROOT / "data/kb_ac").glob("*.md"):
        metadata, body = kb(path.stem)
        if metadata["visibility"] == "public" and metadata["type"] not in {"internal", "ticket"}:
            continue
        fragments = [metadata["doc_id"], metadata["title"]]
        fragments += [s.strip() for s in re.split(r"[。！？\n]", body) if len(s.strip()) >= 8]
        for fragment in fragments:
            assert compact(fragment) not in exposed, metadata["doc_id"]


def test_shop_local_resources_links_controls_and_other_appliance_notice():
    """§5「單一HTML檔；不連任何外部網址」「圖片全部自畫（行內SVG/CSS）」「不做…表單」「站內連結…存在的區塊」「該區塊要寫AI客服目前只支援冷氣」。"""
    source, page = load_shop()
    ids = {n.attrs["id"] for n in page.nodes if "id" in n.attrs}
    assert not any(n.tag in {"form", "input", "textarea", "select", "img", "iframe", "object", "embed", "base"} for n in page.nodes)
    assert not any(n.tag == "link" and n.attrs.get("rel") == "stylesheet" for n in page.nodes)
    assert "innerhtml" not in source.lower()
    assert not re.search(r"(?:https?:)?//(?!www\.w3\.org/2000/svg)", source, re.I)
    assert not re.search(r"@import|url\(\s*['\"]?(?!#)", source, re.I)
    for node in page.nodes:
        if node.tag == "a":
            target = node.attrs.get("href", "")
            if "data-ac-open" not in node.attrs:
                assert target == "/agent" or (target.startswith("#") and target[1:] in ids), target
        if node.tag == "button":
            assert "data-ac-open" in node.attrs or node.attrs.get("id", "") in re.findall(r"['\"]([^'\"]+)['\"]", "".join(n.text for n in page.nodes if n.tag == "script"))
        for attr in ("src", "href", "action", "poster", "srcset"):
            if attr in node.attrs:
                assert not re.match(r"(?:[a-z][\w+.-]*:|//)", node.attrs[attr], re.I)
    others = [n for n in page.nodes if n.tag in {"section", "article", "div"} and "其他家電" in n.text]
    assert any("AI客服目前只支援冷氣" in compact(n.text) and any(word in n.text for word in ("冰箱", "洗衣機", "電視")) for n in others)


@pytest.mark.parametrize("region", ["header", "footer"])
def test_shop_staff_entry_opens_agent_in_new_tab(region):
    """任務45，提案人（2026-11-30）：「我也要能夠打開客服端 所以也要有客服段的頁面」。

    頁首與頁尾各一個客服人員入口，href=/agent、target=_blank、rel=noopener，保留顧客填寫中的頁面。
    """
    _, page = load_shop()
    containers = [n for n in page.nodes if n.tag == region]
    assert len(containers) == 1
    links = [n for n in containers[0].all() if n.tag == "a" and compact(n.text) == "客服人員入口"]
    assert len(links) == 1
    assert links[0].attrs.get("href") == "/agent"
    assert links[0].attrs.get("target") == "_blank"
    assert links[0].attrs.get("rel") == "noopener"


def test_shop_loads_widget_with_defer_without_creating_widget_markup():
    """§3「</body>前放<script src=/ac_chat.js defer>」「商店頁不要自己建立這些元素」。"""
    _, page = load_shop()
    scripts = [n for n in page.nodes if n.tag == "script" and n.attrs.get("src") == "/ac_chat.js"]
    assert len(scripts) == 1 and "defer" in scripts[0].attrs
    assert scripts[0].parent.tag == "body"
    assert not any(n.attrs.get("id") in {"ac-chat-open", "ac-chat-panel", "ac-chat-close"}
                   or any(c.startswith("ac-chat-") for c in n.attrs.get("class", "").split()) for n in page.nodes)
    assert all(n.attrs.get("src", "/ac_chat.js") == "/ac_chat.js" for n in page.nodes if n.tag == "script")


def test_shop_defines_widget_classes_and_hidden_override():
    """§3「在<style>定義下列class」「.ac-chat-panel[hidden]必須display:none」；位置與實際堆疊另由瀏覽器驗收。"""
    _, page = load_shop()
    css = re.sub(r"/\*.*?\*/", "", "\n".join(n.text for n in page.nodes if n.tag == "style"), flags=re.S)
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", css)
    for name in ("launcher", "panel", "header", "title", "close", "frame"):
        assert any(re.search(r"\.ac-chat-" + name + r"(?![\w-])", selector) and body.strip() for selector, body in rules), name
    assert any(re.search(r"\.ac-chat-panel\s*\[\s*hidden\s*\]", selector)
               and re.search(r"display\s*:\s*none\b", body) for selector, body in rules)


def test_customer_embed_mode_has_query_gate_compact_styles_and_find_agent():
    """§4「/?embed=1…省略大型頁首…字級與間距縮小」「不帶embed=1維持完整頁」「找客服仍隨時可按」；此處只查靜態接線，寬度留瀏覽器驗收。"""
    source = (ROOT / "app/ac_customer.html").read_text(encoding="utf-8")
    page = Page(source)
    scripts = "\n".join(n.text for n in page.nodes if n.tag == "script")
    assert re.search(r"(?:get\(\s*['\"]embed['\"]\s*\)|embed\s*=\s*1|embed=1)", scripts), "尚未實作 embed=1 查詢參數分支"
    css = "\n".join(n.text for n in page.nodes if n.tag == "style")
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", css)
    conditional = [(selector, body) for selector, body in rules
                   if any(token in scripts for pair in re.findall(r"[.#]([\w-]+)|\[([\w-]+)", selector)
                          for token in pair if token)]
    assert any(re.search(r"display\s*:\s*none", body) and re.search(r"header|h1|hero|decor", selector, re.I) for selector, body in conditional)
    assert any(re.search(r"font-size\s*:", body) for _, body in conditional)
    assert any(re.search(r"(?:padding|margin)(?:-[\w]+)?\s*:", body) for _, body in conditional)
    buttons = [n for n in page.nodes if n.tag == "button" and compact(n.text) == "找客服"]
    assert buttons
    node = buttons[0]
    while node is not None:
        assert "hidden" not in node.attrs and "disabled" not in node.attrs
        assert node.attrs.get("aria-hidden") != "true"
        assert not re.search(r"display\s*:\s*none", node.attrs.get("style", ""))
        node = node.parent
