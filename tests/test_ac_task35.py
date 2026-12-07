"""任務35：草稿提示與追問訊息去重，沿用離線 DOM 替身。"""
import json
import re
import subprocess

import pytest

from core.models import Draft
from tests.test_ac_card import setup_card, create
from tests.test_ac_card_ui import HARNESS, PAGE
from tests.test_ac_followup_ui import DOM, B_HARNESS


@pytest.mark.parametrize("citations, note", [
    ((), "公開資料沒有說明，請由客服撰寫"),
    (("FAQ-A", "INT-A"), "引用不符，請由客服撰寫"),
])
def test_draft_citation_reason(setup_card, citations, note):
    bot, llm = setup_card
    llm.draft_result = Draft("模型草稿", citations)
    assert bot.agent_card(create(bot))["reply"] == {
        "text": "", "citations": [], "notes": [note]}


def run_dom(harness, **values):
    html = PAGE.read_text(encoding="utf-8")
    script = "\n".join(re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S))
    result = subprocess.run(["node", "-e", harness],
                            input=json.dumps({"html": html, "script": script, **values}),
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("note", ["公開資料沒有說明，請由客服撰寫", "急件使用固定安全回覆",
                                  "沒有可引用的公開資料，請由客服撰寫"])
def test_empty_citations_show_only_notes(note):
    harness = HARNESS.replace("citations:['FAQ-A'],notes:['備註'+id]",
                              "citations:[],notes:[input.note]")
    harness = harness.replace("pending.get('C01')(card('C01')); await flush();", """
    pending.get('C01')(card('C01')); await flush();
    assert.equal(document.getElementById('draftReasons').textContent,input.note);
    assert.equal(document.getElementById('citations').textContent,'');
    return;
    """)
    run_dom(harness, scenario="render", note=note)


def test_ask_message_updates_before_followup_reload_finishes():
    harness = B_HARNESS.replace("const requests = [];", "const requests = []; let followupReads=0;")
    harness = harness.replace("data={rounds:1,asked:['goal'],message,supplemented:true};", """
    if (++followupReads > 1) return new Promise(()=>{});
    data={rounds:1,asked:['goal'],message,supplemented:true};
    """)
    harness = harness.replace("assert(visibleText(root).includes('為了協助您，請補充：使用需求。'),'未呈現追問結果');", """
    const sent = message+'\\n請於安全處填寫';
    assert(document.getElementById('followupInfo').textContent.includes(sent), '追問紀錄應立即更新');
    assert.equal(document.getElementById('askMessage').textContent,'追問已送出。');
    assert.equal(visibleText(root).split(message).length-1,1,'追問訊息只能顯示一次');
    """)
    run_dom(DOM + harness, page="agent", scenario="ask")
