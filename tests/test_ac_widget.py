"""任務 40：無 socket 的路由測試，以及無套件、DOM 已就緒的元件測試。"""
import json
import shutil
import subprocess
from email.message import Message
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import ac_server

ROOT = Path(__file__).resolve().parents[1]


def request(path, *, method="GET", bot=None, hosts=(), payload=None):
    cls = ac_server.make_handler(bot)
    handler = cls.__new__(cls)
    handler.path, handler.command, handler.request_version = path, method, "HTTP/1.1"
    handler.requestline = f"{method} {path} HTTP/1.1"
    handler.headers = Message()
    for host in hosts:
        handler.headers["Host"] = host
    raw = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else b""
    handler.headers["Content-Length"] = str(len(raw))
    handler.rfile, handler.wfile = BytesIO(raw), BytesIO()
    getattr(handler, "do_" + method)()
    headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    return int(headers.split()[1]), headers, body


@pytest.mark.parametrize("path,constant,content_type", [
    ("/shop", "SHOP", "text/html; charset=utf-8"),
    ("/ac_chat.js", "CHAT_JS", "text/javascript; charset=utf-8"),
])
def test_new_routes_read_module_path_constants(tmp_path, monkeypatch, path, constant, content_type):
    """§1「SHOP、CHAT_JS（Path）指向兩個新檔」「/shop回text/html…/ac_chat.js回text/javascript; charset=utf-8」。"""
    target = tmp_path / constant
    expected = "暫存路由內容\n".encode()
    target.write_bytes(expected)
    monkeypatch.setattr(ac_server, constant, target, raising=False)
    status, headers, body = request(path)
    assert status == 200, f"尚未實作 {path} 路由（回傳 {status}）"
    assert f"Content-Type: {content_type}".encode() in headers
    assert f"Content-Length: {len(expected)}".encode() in headers
    assert body == expected


def test_new_route_constants_are_paths_to_required_files():
    """§1「用模組常數SHOP、CHAT_JS（Path）指向兩個新檔，比照CUSTOMER、AGENT」。"""
    for constant, filename in (("SHOP", "ac_shop.html"), ("CHAT_JS", "ac_chat.js")):
        value = getattr(ac_server, constant, None)
        assert isinstance(value, Path), f"尚未定義 Path 常數 {constant}"
        assert value.resolve() == ROOT / "app" / filename


@pytest.mark.parametrize("path,constant", [("/shop", "SHOP"), ("/ac_chat.js", "CHAT_JS")])
@pytest.mark.parametrize("hosts,allowed", [
    ((), True), (("localhost",), True), (("127.0.0.1:8001",), True), (("[::1]:9876",), True),
    (("evil.example",), False), (("localhost.evil",), False),
    (("localhost", "evil.example"), False), (("127.0.0.1@evil",), False), (("localhost:abc",), False),
])
def test_new_routes_keep_host_checks(tmp_path, monkeypatch, path, constant, hosts, allowed):
    """§1「Host檢查照舊」：沿用test_ac_server的loopback、重複及偽裝Host案例；拒絕時不得讀新檔。"""
    target = tmp_path / constant
    target.write_bytes(b"host-check-marker")
    original_read = type(target).read_bytes
    reads = []

    def read(path):
        reads.append(path)
        return original_read(path)

    monkeypatch.setattr(type(target), "read_bytes", read)
    monkeypatch.setattr(ac_server, constant, target, raising=False)
    status, _, body = request(path, hosts=hosts)
    assert status == (200 if allowed else 403)
    assert reads == ([target] if allowed else [])
    assert (b"host-check-marker" in body) == allowed


@pytest.mark.parametrize("path,constant", [("/", "CUSTOMER"), ("/?embed=1", "CUSTOMER"), ("/agent", "AGENT")])
def test_existing_html_routes_unchanged(tmp_path, monkeypatch, path, constant):
    """§1「/、/agent…行為不變」及§4「/?embed=1時顧客頁」：嵌入參數仍讀同一顧客HTML。"""
    target = tmp_path / constant
    expected = f"<title>{constant}</title>".encode()
    target.write_bytes(expected)
    monkeypatch.setattr(ac_server, constant, target)
    status, headers, body = request(path)
    assert status == 200 and b"Content-Type: text/html; charset=utf-8" in headers
    assert body == expected


@pytest.mark.parametrize("path,name,args", [
    ("/api/agent/cases", "agent_cases", ()),
    ("/api/agent/metrics", "metrics", ()),
    ("/api/agent/efficiency", "agent_efficiency", ()),
    ("/api/agent/cases/C01", "agent_case", ("C01",)),
    ("/api/agent/cases/C01/followup", "agent_followup", ("C01",)),
    ("/api/agent/cases/C01/kb", "agent_kb_draft", ("C01",)),
    ("/api/agent/cases/C01/card", "agent_card", ("C01",)),
])
def test_existing_get_api_routes_unchanged(path, name, args):
    """§1「所有/api/*…行為不變」：既有GET逐一驗證服務轉送、JSON內容與Content-Type。"""
    call = Mock(return_value={"route": name})
    status, headers, body = request(path, bot=SimpleNamespace(**{name: call}))
    assert status == 200 and b"Content-Type: application/json; charset=utf-8" in headers
    assert json.loads(body) == {"route": name}
    call.assert_called_once_with(*args)


@pytest.mark.parametrize("path,name,payload,args", [
    ("/api/customer/search", "customer_search", {"question": "濾網"}, ("濾網",)),
    ("/api/customer/case", "customer_create_case", {"question": "濾網", "viewed": [], "values": {}, "via": "find_agent"}, ("濾網", [], {}, "find_agent")),
    ("/api/customer/resolved", "customer_resolved", {"question": "濾網", "viewed": []}, ("濾網", [])),
    ("/api/customer/status", "customer_status", {"case_id": "C01"}, ("C01",)),
    ("/api/customer/supplement", "customer_supplement", {"case_id": "C01", "values": {}}, ("C01", {})),
    ("/api/agent/cases/C01/reply", "agent_reply", {"text": "回覆"}, ("C01", "回覆")),
    ("/api/agent/cases/C01/ask", "agent_ask", {"keys": ["model"], "note": "請補充"}, ("C01", ["model"], "請補充")),
    ("/api/agent/cases/C01/kb/publish", "agent_kb_publish", {"title": "標題", "body": "內文"}, ("C01", "標題", "內文")),
    ("/api/agent/cases/C01/kb/reject", "agent_kb_reject", {}, ("C01",)),
])
def test_existing_post_api_routes_unchanged(path, name, payload, args):
    """§1「所有/api/*…行為不變」：既有POST逐一確認欄位轉送與JSON結果，不呼叫模型。"""
    call = Mock(return_value={"route": name})
    status, headers, body = request(path, method="POST", payload=payload, bot=SimpleNamespace(**{name: call}))
    assert status == 200 and b"Content-Type: application/json; charset=utf-8" in headers
    assert json.loads(body) == {"route": name}
    call.assert_called_once_with(*args)


DOM = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const scenario = process.argv[2];
let document;
class Node {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.parentNode = null;
    this.attributes = new Map(); this.listeners = new Map(); this._text = '';
    this.classList = {
      contains: name => this.className.split(/\s+/).includes(name),
      add: (...names) => {this.className = [...new Set([...this.className.split(/\s+/).filter(Boolean), ...names])].join(' ');},
      remove: (...names) => {this.className = this.className.split(/\s+/).filter(n => !names.includes(n)).join(' ');},
      toggle: (name, force) => {const on = force === undefined ? !this.classList.contains(name) : !!force;
        this.classList[on ? 'add' : 'remove'](name); return on;}
    };
  }
  appendChild(child) {
    if (child.parentNode) child.parentNode.children.splice(child.parentNode.children.indexOf(child), 1);
    child.parentNode = this; this.children.push(child); return child;
  }
  append(...children) {for (const child of children) {
    if (typeof child === 'string') {const text = new Node('#text'); text.textContent = child; this.appendChild(text);}
    else this.appendChild(child);
  }}
  setAttribute(name, value) {this.attributes.set(name.toLowerCase(), String(value));}
  getAttribute(name) {return this.attributes.get(name.toLowerCase()) ?? null;}
  removeAttribute(name) {this.attributes.delete(name.toLowerCase());}
  hasAttribute(name) {return this.attributes.has(name.toLowerCase());}
  get parentElement() {return this.parentNode && !this.parentNode.tagName.startsWith('#') ? this.parentNode : null;}
  get hidden() {return this.hasAttribute('hidden');}
  set hidden(value) {if (value) this.setAttribute('hidden', ''); else this.removeAttribute('hidden');}
  get textContent() {return this._text + this.children.map(c => c.textContent).join('');}
  set textContent(value) {this._text = String(value ?? ''); for (const c of this.children) c.parentNode = null; this.children = [];}
  set innerHTML(value) {throw Error('規格禁止 innerHTML');}
  get style() {throw Error('規格禁止行內 style');}
  addEventListener(type, fn, options = {}) {
    const capture = options === true || !!options.capture;
    const list = this.listeners.get(type) || [];
    if (!list.some(x => x.fn === fn && x.capture === capture)) list.push({fn, capture, once: !!options.once});
    this.listeners.set(type, list);
  }
  focus() {document.activeElement = this;}
  closest(selector) {for (let n = this; n && n.tagName !== '#DOCUMENT'; n = n.parentNode) if (matches(n, selector)) return n; return null;}
  querySelector(selector) {return descendants(this).find(n => matches(n, selector)) || null;}
}
for (const [property, attribute] of Object.entries({id:'id', className:'class', type:'type', title:'title', src:'src'})) {
  Object.defineProperty(Node.prototype, property, {get() {return this.getAttribute(attribute) || '';},
    set(value) {this.setAttribute(attribute, value);}});
}
function descendants(node) {return node.children.flatMap(c => [c, ...descendants(c)]);}
function matches(node, selectors) {
  return selectors.split(',').some(selector => {
    selector = selector.trim();
    const parts = selector.split(/\s+(?![^\[]*\])/);
    if (parts.length > 1) {
      const last = parts.pop(); if (!matches(node, last)) return false;
      let ancestor = node.parentNode;
      while (parts.length && ancestor) {
        if (matches(ancestor, parts.at(-1))) parts.pop();
        ancestor = ancestor.parentNode;
      }
      return parts.length === 0;
    }
    let rest = selector;
    const tag = rest.match(/^[a-z][\w-]*|^\*/i);
    if (tag) {if (tag[0] !== '*' && node.tagName !== tag[0].toUpperCase()) return false; rest = rest.slice(tag[0].length);}
    while (rest) {
      const token = rest.match(/^(?:#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:\s*=\s*["']?([^\]"']*)["']?)?\])/);
      if (!token) throw Error('假DOM不支援的選擇器：' + selector);
      if (token[1] && node.id !== token[1]) return false;
      if (token[2] && !node.classList.contains(token[2])) return false;
      if (token[3] && (!node.hasAttribute(token[3]) || (token[4] !== undefined && node.getAttribute(token[3]) !== token[4]))) return false;
      rest = rest.slice(token[0].length);
    }
    return !!selector;
  });
}
document = new Node('#document');
document.readyState = 'interactive';
document.body = new Node('body'); document.appendChild(document.body);
document.createElement = tag => new Node(tag);
document.getElementById = id => descendants(document).find(n => n.id === id) || null;
document.activeElement = document.body;
const original = new Node('main'); original.textContent = '商店既有內容'; document.body.appendChild(original);
const window = new Node('#window');
Object.assign(window, {document, location: {href:'http://localhost:8001/shop', origin:'http://localhost:8001', pathname:'/shop', search:''}});
window.window = window; window.self = window;
const forbidden = () => {throw Error('規格禁止網路、瀏覽器儲存或動態程式');};
for (const name of ['fetch', 'XMLHttpRequest', 'WebSocket', 'open', 'eval', 'Function']) window[name] = forbidden;
for (const name of ['localStorage', 'sessionStorage']) Object.defineProperty(window, name, {get:forbidden});
Object.defineProperty(document, 'cookie', {get:forbidden, set:forbidden});
Object.assign(window, {console, URL, URLSearchParams});
const context = vm.createContext(window, {codeGeneration:{strings:false, wasm:false}});
function load() {vm.runInContext(source, context, {timeout:1000, filename:'ac_chat.js'});}
function fire(target, type, values = {}) {
  const event = {type, target, defaultPrevented:false, ...values,
    preventDefault() {this.defaultPrevented = true;},
    stopPropagation() {this.stopped = true;}};
  const chain = []; for (let n = target; n; n = n.parentNode) chain.push(n);
  chain.push(window);
  function invoke(node, capture) {
    event.currentTarget = node;
    for (const entry of [...(node.listeners.get(type) || [])]) if (entry.capture === capture) {
      if (typeof entry.fn === 'function') entry.fn.call(node, event); else entry.fn.handleEvent(event);
      if (entry.once) node.listeners.set(type, node.listeners.get(type).filter(x => x !== entry));
    }
  }
  for (const n of [...chain].reverse()) {invoke(n, true); if (event.stopped) return event;}
  for (const n of chain) {invoke(n, false); if (event.stopped) break;}
  return event;
}
load();
fire(document, 'DOMContentLoaded');
document.readyState = 'complete';
const launcher = document.getElementById('ac-chat-open');
const panel = document.getElementById('ac-chat-panel');
const close = document.getElementById('ac-chat-close');
assert(launcher && panel && close, '缺少約定的元件元素');
function closed() {assert(panel.hidden); assert.equal(launcher.getAttribute('aria-expanded'), 'false');}
function opened() {assert(!panel.hidden); assert(!panel.hasAttribute('hidden')); assert.equal(launcher.getAttribute('aria-expanded'), 'true'); assert.equal(document.activeElement, close);}
function frame() {return panel.querySelector('iframe.ac-chat-frame');}
if (scenario === 'initial') {
  assert.equal(launcher.tagName, 'BUTTON'); assert(launcher.classList.contains('ac-chat-launcher'));
  assert.equal(launcher.type, 'button'); assert.equal(launcher.textContent, '詢問 AI 客服');
  assert.equal(launcher.getAttribute('aria-controls'), 'ac-chat-panel');
  assert.equal(panel.tagName, 'DIV'); assert(panel.classList.contains('ac-chat-panel'));
  assert.equal(panel.getAttribute('role'), 'dialog'); assert.equal(panel.getAttribute('aria-label'), 'AI 客服');
  const header = panel.querySelector('div.ac-chat-header'); assert(header);
  const title = header.querySelector('span.ac-chat-title'); assert(title); assert.equal(title.textContent, 'AI 客服（目前支援冷氣）');
  assert.equal(header.querySelector('#ac-chat-close'), close); assert.equal(close.tagName, 'BUTTON');
  assert(close.classList.contains('ac-chat-close')); assert.equal(close.type, 'button'); assert.equal(close.textContent, '關閉');
  assert.equal(launcher.parentNode, document.body); assert.equal(panel.parentNode, document.body);
  assert(document.body.children.indexOf(original) < document.body.children.indexOf(launcher));
  assert(document.body.children.indexOf(original) < document.body.children.indexOf(panel));
  assert.equal(original.textContent, '商店既有內容'); closed(); assert.equal(frame(), null);
} else if (scenario === 'open_close') {
  closed(); assert.equal(frame(), null); fire(launcher, 'click'); opened();
  assert(frame()); assert.equal(frame().getAttribute('src'), '/?embed=1'); assert.equal(frame().title, 'AI 客服');
  fire(close, 'click'); closed(); assert.equal(document.activeElement, launcher);
} else if (scenario === 'toggle') {
  fire(launcher, 'click'); opened(); fire(launcher, 'click'); closed(); assert.equal(document.activeElement, launcher);
} else if (scenario === 'retain') {
  fire(launcher, 'click'); const first = frame(); assert(first); first.savedCustomerState = {question:'填到一半', caseId:'C01'};
  fire(close, 'click'); assert.equal(frame(), first); fire(launcher, 'click'); opened();
  assert.equal(frame(), first); assert.deepEqual(frame().savedCustomerState, {question:'填到一半', caseId:'C01'});
  assert.equal(descendants(panel).filter(n => n.tagName === 'IFRAME').length, 1);
} else if (scenario === 'escape') {
  fire(document.body, 'keydown', {key:'Escape'}); closed();
  fire(launcher, 'click'); fire(close, 'keydown', {key:'Enter'}); opened();
  fire(close, 'keydown', {key:'Escape'}); closed(); assert.equal(document.activeElement, launcher);
} else if (scenario === 'delegation') {
  const link = document.createElement('a'); link.setAttribute('href', '#help'); link.setAttribute('data-ac-open', '');
  const child = document.createElement('span'); link.append(child); document.body.append(link);
  assert(fire(child, 'click').defaultPrevented); opened();
  assert(fire(link, 'click').defaultPrevented); opened();
  fire(close, 'click');
  const unrelated = document.createElement('a'); unrelated.setAttribute('href', '#other'); document.body.append(unrelated);
  assert(!fire(unrelated, 'click').defaultPrevented); closed();
} else if (scenario === 'duplicate') {
  load();
  for (const id of ['ac-chat-open', 'ac-chat-panel', 'ac-chat-close']) assert.equal(descendants(document).filter(n => n.id === id).length, 1);
  fire(launcher, 'click'); opened(); assert(frame());
  fire(close, 'click'); closed();
} else throw Error('未知測試情境');
assert.equal(original.textContent, '商店既有內容');
console.log('PASS ' + scenario);
"""


@pytest.mark.parametrize("scenario", ["initial", "open_close", "toggle", "retain", "escape", "delegation", "duplicate"])
def test_widget_dom_behaviour(scenario):
    """§3「body末端建立…預設hidden」「第一次打開才建立iframe」「再開保留…內容與案件編號」「焦點移到關閉鈕…回開啟鈕」「Escape…關閉」「data-ac-open…子元素…事件委派」「載入兩次…一份」。"""
    script = ROOT / "app/ac_chat.js"
    assert script.is_file(), "尚未實作 app/ac_chat.js"
    node = shutil.which("node")
    assert node is not None, "元件驗收需已安裝的 node；測試不安裝套件"
    result = subprocess.run([node, "-e", DOM, str(script), scenario], text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "PASS " + scenario


def test_widget_uses_no_forbidden_dynamic_html_styles_network_or_storage():
    """§3「只用DOM API與textContent；不用innerHTML、eval、行內style；不連外部網址、不用瀏覽器儲存」。"""
    import re

    script = ROOT / "app/ac_chat.js"
    assert script.is_file(), "尚未實作 app/ac_chat.js"
    source = script.read_text(encoding="utf-8")
    assert not re.search(r"\b(?:innerHTML|outerHTML|eval|localStorage|sessionStorage|indexedDB|XMLHttpRequest|WebSocket)\b|\.style\b|\bdocument\.write\b|\bnew\s+Function\b|setAttribute\(\s*['\"]style['\"]", source)
    assert not re.search(r"['\"`](?:https?:)?//", source, re.I)
