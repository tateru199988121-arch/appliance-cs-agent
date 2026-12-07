"""B兩頁靜態＋node行為；DOM替身驗證互動，不宣稱實際瀏覽器排版驗證。"""
import json
from html.parser import HTMLParser
from pathlib import Path
import re
import subprocess

import pytest

from tests.test_ac_card_ui import HARNESS as CARD_HARNESS


ROOT = Path(__file__).resolve().parents[1]


def page(name):
    return (ROOT / "app" / ("ac_" + name + ".html")).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["customer", "agent"])
def test_b_pages_node_check_and_no_inner_html(name):
    """B沿用兩頁全部inline script過node --check，屬性或字串任何形式innerHTML均禁止。"""
    html = page(name)
    assert "innerhtml" not in html.lower()
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S)
    assert scripts
    for script in scripts:
        result = subprocess.run(["node", "--check"], input=script, text=True, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr


class Regions(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes, self.stack = [], []

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "ancestors": self.stack.copy(), "text": ""}
        self.nodes.append(node)
        if tag not in {"input", "br", "hr", "img", "meta", "link", "wbr", "area", "base", "embed", "source", "track", "param", "col"}:
            self.stack.append(node)

    def handle_data(self, data):
        for node in self.stack:
            node["text"] += data

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                del self.stack[index:]
                break


def test_customer_progress_query_is_permanent_and_customer_only():
    """常駐查詢區位於一般版面；標題/輸入/送出皆不在hidden/template或結果容器，JS/CSS不得隱藏祖先。"""
    html = page("customer")
    assert "/api/agent" not in html
    parser = Regions()
    parser.feed(html)
    headings = [n for n in parser.nodes if n["tag"] in {"h2", "h3"} and n["text"].strip() == "查詢案件進度"]
    assert headings, "尚未實作常駐查詢案件進度區"
    heading = headings[0]
    region = next(n for n in reversed(heading["ancestors"]) if n["tag"] == "section")
    descendants = [n for n in parser.nodes if any(a is region for a in n["ancestors"])]
    assert any(n["tag"] == "input" for n in descendants)
    assert any(n["tag"] == "button" for n in descendants)
    for node in [region, *region["ancestors"], heading, *[n for n in descendants if n["tag"] in {"input", "button", "form"}]]:
        attrs = node["attrs"]
        assert node["tag"] not in {"template", "dialog"}
        assert not ({"hidden", "disabled", "v-if", "v-show", "x-show", "data-condition", "data-lane"} & attrs.keys())
        assert attrs.get("aria-hidden") != "true"
        assert not re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", attrs.get("style", ""), re.I)
        identifier = attrs.get("id", "")
        for token in [identifier, *attrs.get("class", "").split()]:
            if token:
                assert not re.search(r"[#.]" + re.escape(token) + r"\b[^{}]*\{[^}]*display\s*:\s*none", html, re.I)
        if identifier:
            assert not re.search(re.escape(identifier) + r"[^;\n]*\.(?:hidden\s*=\s*true|style\.display\s*=\s*['\"]none)", html)


@pytest.mark.parametrize("marker", ["追問顧客", "等顧客回覆", "已補充", "每案平均來回", "草稿原樣送出", "修改"])
def test_agent_followup_sections_and_metrics_exist(marker):
    """客服頁須呈現追問區、waiting/補充標籤與三效率數；逐項缺漏各自紅燈。"""
    assert marker in page("agent"), "尚未實作B客服畫面：" + marker


# 沿用A既有的無網路DOM解析器與事件替身，B自訂端點回應及使用者操作。
DOM = CARD_HARNESS.split("const rows =", 1)[0]
DOM = DOM.replace("this.value = '';", "this.type = ''; this.name = ''; this.checked = false; this.value = '';")
DOM = DOM.replace("const cls = token.match", """for (const key of ['type','name','value','for']) {
      const attr = token.match(new RegExp('\\\\b'+key+'="([^"]*)"'));
      if (attr) { node[key === 'for' ? 'htmlFor' : key] = attr[1]; node.attributes[key] = attr[1]; }
    }
    node.checked = /\\bchecked\\b/.test(token);
    const cls = token.match""")

B_HARNESS = r"""
const requests = [];
let current = input.scenario === 'closed' ? 'closed' : 'waiting';
const field = (key,label,value='') => ({key,label,optional:false,value});
const fields = [field('model','型號','QL-W28'),field('goal','使用需求')];
const message = '為了協助您，請補充：使用需求。';
const status = () => ({case_id:'C01',status:current,status_zh:current==='closed'?'已回覆':current==='waiting'?'等您補充資料':'客服處理中',
  message:current==='waiting'?message:'',fields:current==='waiting'?[fields[1]]:[],reply:current==='closed'?'客服已回覆測試全文':'',
  safety_message:input.scenario==='urgent'?'請停止使用、遠離危險，只有安全可及才斷電，並聯絡客服。':null});
const fetch = async (path, options={}) => {
  const body = options.body ? JSON.parse(options.body) : null;
  requests.push({path,options,body});
  let data;
  if (path === '/api/customer/status') {
    assert.equal(options.method,'POST'); assert.deepEqual(body,{case_id:'C01'}); data=status();
  } else if (path === '/api/customer/supplement') {
    assert.equal(current,'waiting'); assert.equal(options.method,'POST');
    assert.deepEqual(body,{case_id:'C01',values:{goal:'想了解保養'}}); current='open'; data=status();
  } else if (path === '/api/agent/cases') {
    data=[{case_id:'C01',priority:'normal',priority_zh:'一般',category_zh:'使用方式',question:'濾網保養',status:'waiting'}];
  } else if (path === '/api/agent/metrics') {
    data={searches:0,cases:1,urgent_cases:0,self_resolve_rate:null};
  } else if (path === '/api/agent/efficiency') {
    data={closed_cases:2,ask_rounds:3,rounds_per_case:1.5,drafts_used_unchanged:1,drafts_edited:1};
  } else if (path === '/api/agent/cases/C01/followup') {
    data={rounds:1,asked:['goal'],message,supplemented:true};
  } else if (path === '/api/agent/cases/C01/card') {
    data={summary:'摘要',causes:[],steps:[],reply:{text:'草稿',citations:[],notes:[]},sources:[],error:'',dropped:0};
  } else if (path === '/api/agent/cases/C01') {
    data={question:'濾網保養',fields,missing:['goal'],via:'find_agent',viewed:[],refs:[],reasons_zh:[],
      draft:{text:'舊草稿',citations:[],reasons_zh:[]},status:'waiting',reply:''};
  } else if (path === '/api/agent/cases/C01/ask') {
    assert.equal(options.method,'POST'); assert.deepEqual(body,{keys:['goal'],note:'請於安全處填寫'});
    data={message:'為了協助您，請補充：使用需求。\n請於安全處填寫'};
  } else { assert.fail('非預期路由 '+path); }
  return {ok:true,json:async()=>data};
};
const context={document,fetch,console,Date,encodeURIComponent,setInterval:()=>0,clearInterval:()=>{},setTimeout,clearTimeout,AbortController};
context.window=context;
vm.runInNewContext(input.script,context);
const flush=async()=>{for(let i=0;i<15;i++)await new Promise(resolve=>setImmediate(resolve));};
const visible=n=>!n.hidden&&(!n.parentNode||visible(n.parentNode));
const visibleText=n=>!visible(n)?'':n._text+n.children.map(visibleText).join('');
const submit=async form=>{assert(form,'找不到表單');form.dispatchEvent({type:'submit',preventDefault(){}});await flush();};
const formFor=node=>{while(node&&node.tagName!=='FORM')node=node.parentNode;return node;};
const change=(node,value)=>{node.value=value;node.dispatchEvent({type:'input'});node.dispatchEvent({type:'change'});};
(async()=>{
  await flush();
  if(input.page==='customer') {
    const heading=descendants(root).find(n=>/^H[23]$/.test(n.tagName)&&n.textContent.trim()==='查詢案件進度');
    assert(heading&&visible(heading),'尚未實作常駐查詢案件進度區');
    let region=heading.parentNode;
    while(region&&region.tagName!=='SECTION')region=region.parentNode;
    assert(region,'查詢區缺少一般版面section');
    const number=descendants(region).find(n=>n.tagName==='INPUT');
    assert(number&&visible(number),'案件編號輸入不可隱藏');
    change(number,'C01'); await submit(formFor(number));
    assert(requests.some(r=>r.path==='/api/customer/status'),'尚未查詢進度');
    assert(visible(heading),'查詢後常駐區消失');
    if(input.scenario==='closed') {
      assert(visibleText(root).includes('客服已回覆測試全文'),'結案未顯示回覆');
    } else {
      assert(visibleText(root).includes(message),'waiting未呈現逐字追問訊息');
      const form=descendants(root).find(n=>n.tagName==='FORM'&&descendants(n).some(x=>['INPUT','TEXTAREA'].includes(x.tagName)&&x!==number&&visible(x))&&n!==formFor(number)&&!descendants(n).some(x=>x.id==='question'));
      assert(form,'waiting未建立補充表單');
      const inputs=descendants(form).filter(n=>['INPUT','TEXTAREA'].includes(n.tagName)&&n.type!=='hidden');
      assert.equal(inputs.length,1,'補充表單應只有被追問欄位');
      if(input.scenario==='urgent') assert(visibleText(root).includes(status().safety_message),'未顯示急件安全訊息');
      change(inputs[0],'想了解保養'); await submit(form);
      assert(requests.some(r=>r.path==='/api/customer/supplement'),'未送出補充');
      assert(visibleText(root).includes('客服處理中'),'補充後未顯示新狀態');
      assert(visible(heading),'補充後常駐區消失');
    }
    assert(requests.every(r=>!r.path.includes('/api/agent')),'顧客頁存取客服路由');
  } else {
    assert(requests.some(r=>r.path==='/api/agent/efficiency'),'尚未讀取效率指標');
    assert(visibleText(root).includes('1.5'),'未顯示每案平均3/2=1.5');
    assert(visibleText(root).includes('等顧客回覆'),'waiting案件仍標待處理');
    const choose=descendants(root).find(n=>n.dataset.caseId==='C01');
    assert(choose,'找不到案件按鈕'); choose.click(); await flush();
    assert(requests.some(r=>r.path==='/api/agent/cases/C01/followup'),'尚未讀取追問資訊');
    assert(visibleText(root).includes('已補充'),'未顯示顧客已補充');
    const boxes=descendants(root).filter(n=>n.tagName==='INPUT'&&n.type==='checkbox'&&visible(n));
    assert.equal(boxes.length,2,'追問應可選全部兩欄');
    assert.equal(boxes.filter(n=>n.checked).length,1,'缺goal預設勾一項，已填model不勾');
    const form=formFor(boxes[0]); assert(form,'追問需有送出表單');
    const note=descendants(form).find(n=>n.tagName==='TEXTAREA'||n.tagName==='INPUT'&&n.type!=='checkbox');
    assert(note,'追問備註欄未實作'); change(note,'請於安全處填寫');
    await submit(form);
    assert(requests.some(r=>r.path==='/api/agent/cases/C01/ask'),'未送出追問');
    assert(visibleText(root).includes('為了協助您，請補充：使用需求。'),'未呈現追問結果');
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


@pytest.mark.parametrize("name,scenario", [("customer", "waiting"), ("customer", "closed"),
                                           ("customer", "urgent"), ("agent", "ask")])
def test_b_node_query_supplement_reply_and_agent_ask(name, scenario):
    """顧客waiting查詢→一欄補充→open；closed回覆、urgent安全訊息；客服缺項預勾與追問送出。

    fake明列兩欄僅goal缺漏；效率總rounds3/案件2=1.5，原樣/修改各1；不依固定新增DOM id。
    """
    html = page(name)
    script = "\n".join(re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S))
    result = subprocess.run(["node", "-e", DOM + B_HARNESS],
                            input=json.dumps({"html": html, "script": script, "page": name, "scenario": scenario}),
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
