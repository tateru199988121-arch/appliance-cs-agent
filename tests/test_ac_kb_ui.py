"""C客服頁靜態與node行為紅燈；沿用既有DOM替身，不連網、不綁port。

只驗互動與可見性，不宣稱驗證真瀏覽器視覺排版；新增元件不綁固定DOM id。
"""
import json
import re
import subprocess

import pytest

from tests.test_ac_followup_ui import DOM, page


@pytest.mark.parametrize("marker", ["整理成知識文章", "核准上架", "不上架",
                                    "上架後顧客查得到，請移除個人資料與個案內容", "/kb"])
def test_kb_static_controls_reminder_and_routes(marker):
    """C逐字要求的按鈕、提醒與草稿路由各自驗證；發佈/不上架路由由node實際操作驗證。"""
    assert marker in page("agent"), "尚未實作C客服畫面：" + marker


def test_kb_inline_scripts_node_check_and_safe_render():
    """C沿用inline script全部node --check、禁任何大小寫innerHTML；語法綠不代表行為已實作。"""
    html = page("agent")
    assert "innerhtml" not in html.lower()
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S)
    assert scripts
    for script in scripts:
        result = subprocess.run(["node", "--check"], input=script, text=True, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr


KB_HARNESS = r"""
const requests=[];
const status=input.status, priority=input.priority;
let kbStatus='none', savedTitle='遮罩後原問題', savedBody='遮罩後客服回覆';
const route='/api/agent/cases/C01';
const fetch=async(path, options={})=>{
  const body=options.body===undefined?undefined:JSON.parse(options.body);
  requests.push({path,options,body});
  let data;
  if(path==='/api/agent/cases') {
    data=[{case_id:'C01',priority,priority_zh:priority==='urgent'?'緊急':priority==='high'?'高':'一般',
      category_zh:'使用方式',question:'遮罩後原問題',status}];
  } else if(path==='/api/agent/metrics') {
    data={searches:0,cases:1,urgent_cases:priority==='urgent'?1:0,self_resolve_rate:null};
  } else if(path==='/api/agent/efficiency') {
    data={closed_cases:status==='closed'?1:0,ask_rounds:0,rounds_per_case:0,drafts_used_unchanged:0,drafts_edited:0};
  } else if(path===route) {
    data={question:'遮罩後原問題',fields:[],missing:[],via:'find_agent',viewed:[],refs:[],reasons_zh:[],
      draft:{text:'',citations:[],reasons_zh:[]},status,reply:status==='closed'?savedBody:''};
  } else if(path===route+'/card') {
    data={summary:'摘要',causes:[],steps:[],reply:{text:'',citations:[],notes:[]},sources:[],error:'',dropped:0};
  } else if(path===route+'/followup') {
    data={rounds:0,asked:[],message:'',supplemented:false};
  } else if(path===route+'/kb') {
    assert.equal(status,'closed','未結案不得讀知識草稿');
    assert.notEqual(priority,'urgent','急件不得讀知識草稿');
    assert(!options.method||options.method==='GET');
    if(kbStatus==='none')kbStatus='pending';
    data={title:savedTitle,body:savedBody,topic:'使用方式',kb_status:kbStatus,
      doc_id:kbStatus==='published'?'FAQ-C001':null};
  } else if(path===route+'/kb/publish') {
    assert.equal(options.method,'POST'); assert.equal(kbStatus,'pending');
    assert.deepEqual(body,{title:'客服修訂標題',body:'客服修訂內文'});
    savedTitle=body.title;savedBody=body.body;kbStatus='published';data={doc_id:'FAQ-C001'};
  } else if(path===route+'/kb/reject') {
    assert.equal(options.method,'POST');assert.equal(kbStatus,'pending');kbStatus='rejected';data={ok:true};
  } else assert.fail('非預期路由 '+path);
  return {ok:true,json:async()=>data};
};
const context={document,fetch,console,Date,encodeURIComponent,setInterval:()=>0,clearInterval:()=>{},
  setTimeout,clearTimeout,AbortController};
context.window=context;
vm.runInNewContext(input.script,context);
const flush=async()=>{for(let i=0;i<15;i++)await new Promise(resolve=>setImmediate(resolve));};
const visible=n=>!n.hidden&&n.attributes['aria-hidden']!=='true'&&(!n.parentNode||visible(n.parentNode));
const visibleText=n=>!visible(n)?'':n._text+n.children.map(visibleText).join('');
const buttons=label=>descendants(root).filter(n=>n.tagName==='BUTTON'&&visible(n)&&n.textContent.trim()===label);
const change=(node,value)=>{node.value=value;node.dispatchEvent({type:'input'});node.dispatchEvent({type:'change'});};
const activate=async button=>{
  assert(button&&!button.disabled,'按鈕不可用');
  let form=button.parentNode;while(form&&form.tagName!=='FORM')form=form.parentNode;
  if(form&&button.type!=='button')form.dispatchEvent({type:'submit',preventDefault(){}});
  else button.click();
  await flush();
};
(async()=>{
  await flush();
  const choose=descendants(root).find(n=>n.dataset.caseId==='C01');assert(choose,'缺案件按鈕');
  choose.click();await flush();
  assert(visibleText(root).includes('遮罩後原問題'),'既有案件未顯示');
  const eligible=status==='closed'&&priority!=='urgent';
  assert.equal(buttons('整理成知識文章').length,eligible?1:0,'按鈕只在已結案且非急件顯示');
  if(!eligible) {
    assert(!requests.some(r=>r.path.includes('/kb')),'不合資格案不得讀知識稿');return;
  }
  await activate(buttons('整理成知識文章')[0]);
  assert(requests.some(r=>r.path===route+'/kb'),'尚未載入知識草稿');
  assert(visibleText(root).includes('上架後顧客查得到，請移除個人資料與個案內容'),'缺顧客可見提醒');
  const inputs=descendants(root).filter(n=>['INPUT','TEXTAREA'].includes(n.tagName)&&visible(n)&&!n.disabled);
  const title=inputs.find(n=>n.value==='遮罩後原問題'),body=inputs.find(n=>n.value==='遮罩後客服回覆');
  assert(title&&body&&title!==body,'草稿缺可編輯標題或內文');
  change(title,'客服修訂標題');change(body,'客服修訂內文');
  const label=input.scenario==='reject'?'不上架':'核准上架';
  assert.equal(buttons(label).length,1,'缺'+label+'按鈕');
  await activate(buttons(label)[0]);
  if(input.scenario==='reject') {
    assert.equal(kbStatus,'rejected','不上架未呼叫reject');
    assert(!requests.some(r=>r.path.endsWith('/publish')),'不上架卻發佈文章');
  } else {
    assert.equal(kbStatus,'published','核准未送出修訂稿');
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
"""


@pytest.mark.parametrize("status,priority,scenario", [
    ("open", "normal", "visibility"), ("waiting", "normal", "visibility"),
    ("open", "high", "visibility"), ("waiting", "high", "visibility"),
    ("closed", "urgent", "visibility"), ("open", "urgent", "visibility"),
    ("waiting", "urgent", "visibility"), ("closed", "normal", "publish"),
    ("closed", "high", "publish"), ("closed", "normal", "reject"),
])
def test_kb_node_eligibility_edit_publish_and_reject(status, priority, scenario):
    """C按鈕真值表：closed且非urgent才顯示；high結案也可，open/waiting與急件均隱藏。

    合格案點按→GET草稿→顯示逐字提醒及兩可編輯值→送修訂稿或reject，不上架不可呼叫publish。
    """
    html = page("agent")
    script = "\n".join(re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S))
    result = subprocess.run(["node", "-e", DOM + KB_HARNESS],
                            input=json.dumps({"html": html, "script": script, "status": status,
                                              "priority": priority, "scenario": scenario}),
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
