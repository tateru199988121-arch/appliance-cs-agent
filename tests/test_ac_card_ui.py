"""A客服頁：node語法檢查及無網路DOM替身；不綁port，不啟動瀏覽器。

DOM替身只驗證資料順序、輸入與非同步競態，不宣稱驗證實際瀏覽器視覺排版。
"""
import json
from pathlib import Path
import re
import subprocess

import pytest


PAGE = Path(__file__).resolve().parents[1] / "app" / "ac_agent.html"


def test_agent_card_script_syntax_and_safe_rendering():
    """A「沿用不用innerHTML、node --check」：所有inline script各做語法檢查，禁止任何大小寫形式。"""
    html = PAGE.read_text(encoding="utf-8")
    assert "innerhtml" not in html.lower()
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S)
    assert scripts
    for script in scripts:
        result = subprocess.run(["node", "--check"], input=script, text=True, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr


def test_agent_card_empty_loading_and_sections_static():
    """A依序摘要/可能原因/處理步驟/回覆草稿，空表「沒有資料」、載入「正在整理」；需新card路由。"""
    html = PAGE.read_text(encoding="utf-8")
    assert "正在整理" in html, "尚未實作處理卡載入提示"
    assert "沒有資料" in html, "尚未實作處理卡空清單提示"
    assert "/card" in html, "尚未載入獨立處理卡路由"
    positions = [html.index(label) for label in ("摘要", "可能原因", "處理步驟", "回覆草稿")]
    assert positions == sorted(positions)


HARNESS = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const nodes = [], ids = new Map();
class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase(); this.children = []; this.parentNode = null;
    this.dataset = {}; this.listeners = {}; this.hidden = false; this.disabled = false;
    this.value = ''; this._text = ''; this.attributes = {}; this.className = '';
    this.classList = {add: () => {}, remove: () => {}, toggle: () => {}};
    nodes.push(this);
  }
  set id(value) { this._id = value; ids.set(value, this); }
  get id() { return this._id; }
  set textContent(value) { this._text = String(value ?? ''); this.children = []; }
  get textContent() { return this._text + this.children.map(n => n.textContent).join(''); }
  set innerText(value) { this.textContent = value; }
  get innerText() { return this.textContent; }
  append(...values) {
    for (const value of values) {
      const child = typeof value === 'string' ? Object.assign(new Element(), {_text: value}) : value;
      child.parentNode = this; this.children.push(child);
    }
  }
  appendChild(child) { this.append(child); return child; }
  replaceChildren(...children) { this.textContent = ''; this.append(...children); }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return this.attributes[key] ?? null; }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter(f => f !== fn); }
  dispatchEvent(event) { for (const fn of this.listeners[event.type] || []) fn({...event, target:this}); }
  click() { this.dispatchEvent({type:'click', preventDefault(){}}); }
  scrollIntoView() {}
  focus() {}
  querySelectorAll(selector) { return select(selector, descendants(this)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
}
function descendants(root) { return root.children.flatMap(n => [n, ...descendants(n)]); }
function select(selector, pool) {
  if (selector.startsWith('#')) return pool.filter(n => n.id === selector.slice(1));
  if (selector.startsWith('.')) return pool.filter(n => n.className.split(' ').includes(selector.slice(1)));
  if (selector === '[data-case-id]') return pool.filter(n => n.dataset.caseId);
  return pool.filter(n => n.tagName === selector.toUpperCase());
}
const root = new Element('body'), stack = [root];
// 只解析既有HTML，id和容器關係不綁定新增處理卡的命名。
const body = input.html.split('<body>')[1].split('<script')[0];
for (const token of body.match(/<[^>]+>|[^<]+/g) || []) {
  if (token.startsWith('</')) { if (stack.length > 1) stack.pop(); continue; }
  if (token.startsWith('<')) {
    const name = token.match(/^<([\w-]+)/)?.[1]; if (!name) continue;
    const node = new Element(name);
    const id = token.match(/\bid="([^"]+)"/); if (id) node.id = id[1];
    const cls = token.match(/\bclass="([^"]+)"/); if (cls) node.className = cls[1];
    node.hidden = /\bhidden\b/.test(token);
    stack.at(-1).append(node);
    if (!['input','br','hr','img','meta','link','wbr'].includes(name)) stack.push(node);
  } else { const text = new Element('#text'); text._text = token; stack.at(-1).append(text); }
}
const document = {
  getElementById: id => ids.get(id) ?? null,
  createElement: tag => new Element(tag),
  createTextNode: value => Object.assign(new Element('#text'), {_text:String(value)}),
  querySelectorAll: selector => select(selector, descendants(root)),
  querySelector: selector => select(selector, descendants(root))[0] ?? null,
};
const rows = ['C01','C02'].map(id => ({case_id:id, priority:'normal', priority_zh:'一般', category_zh:'使用方式', question:'問題'+id, status:'open'}));
const pending = new Map(), requests = [];
const response = data => ({ok:true, json:async () => data});
const fetch = async path => {
  requests.push(path);
  if (path.endsWith('/metrics')) return response({searches:0,cases:2,urgent_cases:0,self_resolve_rate:null});
  if (path === '/api/agent/cases') return response(rows);
  const match = path.match(/\/cases\/([^/]+)(\/card)?$/);
  assert(match, '非預期的請求 '+path);
  const id = match[1];
  if (match[2]) return new Promise(resolve => pending.set(id, data => resolve(response(data))));
  return response({question:'問題'+id,fields:[],missing:[],via:'find_agent',viewed:[],refs:[],
    reasons_zh:[],draft:{text:'舊草稿',citations:[],reasons_zh:[]},status:'open',reply:''});
};
const context = {document,fetch,console,Date,encodeURIComponent,setInterval:()=>0,clearInterval:()=>{},
  setTimeout,clearTimeout,AbortController};
context.window = context;
vm.runInNewContext(input.script, context);
const flush = async () => { for (let i=0;i<10;i++) await new Promise(resolve=>setImmediate(resolve)); };
const visible = node => !node.hidden && (!node.parentNode || visible(node.parentNode));
const visibleText = node => !visible(node) ? '' : node._text + node.children.map(visibleText).join('');
const card = id => ({summary:'摘要'+id,causes:[{text:'原因'+id,citations:['FAQ-A']}],
  steps:[{text:'步驟'+id,citations:['INT-A']}],reply:{text:'新草稿'+id,citations:['FAQ-A'],notes:['備註'+id]},
  sources:[{doc_id:'FAQ-A',title:'公開標題',body:'公開全文'+id,kind:'公開文章'},
           {doc_id:'INT-A',title:'內部標題',body:'內部全文'+id,kind:'內部規定'}],dropped:0,error:''});
const choose = async id => {
  const button = descendants(root).find(n => n.dataset.caseId === id);
  assert(button,'無案件按鈕'); button.click(); await flush();
};
(async () => {
  await flush(); await choose('C01');
  assert(pending.has('C01'), '尚未另外載入處理卡');
  assert(visibleText(root).includes('問題C01'), '處理卡未完成前應先顯示案件');
  assert(visibleText(root).includes('正在整理'), '載入中缺少正在整理提示');
  const reply = document.getElementById('reply');
  if (input.scenario === 'typing') {
    reply.value = '客服正在輸入'; reply.dispatchEvent({type:'input'});
    pending.get('C01')(card('C01')); await flush();
    assert.equal(reply.value, '客服正在輸入', '晚到的卡覆蓋客服輸入');
  } else if (input.scenario === 'switch') {
    await choose('C02'); assert(pending.has('C02'), '新案件未載入卡');
    pending.get('C02')(card('C02')); await flush();
    assert.equal(reply.value,'新草稿C02');
    pending.get('C01')(card('C01')); await flush();
    assert.equal(reply.value,'新草稿C02', '舊案件回應覆蓋新案件');
    assert(!visibleText(root).includes('摘要C01'), '舊卡仍顯示');
    assert(visibleText(root).includes('摘要C02'));
  } else {
    pending.get('C01')(card('C01')); await flush();
    assert.equal(reply.value, '新草稿C01', '回覆框未使用card.reply.text');
    const text = visibleText(root);
    const markers = ['摘要C01','原因C01','步驟C01','新草稿C01','備註C01'];
    // textarea.value不反映在textContent，順序僅對四個文字區驗證。
    for (const marker of markers.filter(m=>!m.startsWith('新草稿'))) assert(text.includes(marker), '缺少'+marker);
    assert(text.indexOf('摘要C01') < text.indexOf('原因C01') && text.indexOf('原因C01') < text.indexOf('步驟C01'));
    assert(text.includes('FAQ-A') && text.includes('INT-A'), '未顯示引用編號');
    const details = descendants(root).filter(n=>n.tagName === 'DETAILS');
    assert(details.some(n=>n.textContent.includes('公開全文C01') && n.textContent.includes('公開文章')), '公開出處不能展開全文與kind');
    assert(details.some(n=>n.textContent.includes('內部全文C01') && n.textContent.includes('內部規定')), '內部出處不能展開全文與kind');
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


@pytest.mark.parametrize("scenario", ["render", "typing", "switch"])
def test_card_async_display_and_reply_races(scenario):
    """A先顯示案件再載卡；render核對摘要/兩區/notes/可展開出處，typing保留輸入，switch拒絕舊回應。

    C01/C02草稿為不同字串，手算晚到C01不得蓋C02；客服手打後也不得被C01草稿覆蓋。
    """
    html = PAGE.read_text(encoding="utf-8")
    script = "\n".join(re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S))
    result = subprocess.run(["node", "-e", HARNESS],
                            input=json.dumps({"html": html, "script": script, "scenario": scenario}),
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
