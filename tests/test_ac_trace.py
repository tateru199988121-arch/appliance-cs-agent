"""任務 46（Grok 任務單 04）：規格 D「AI 處理過程」紅燈測試。

功能尚未實作；本檔只把規格 D 節與任務單手算的期望值寫成測試，不寫實作。
使用預設冷氣知識庫 data/kb_ac 與預設離線模型（AcOfflineLLM 包裝），
因為任務單的推導依據就是 app/ac_llm.py 的離線用語表。
模型失敗題改用 tests.fakes.ScriptedLLM(fail="classify")，與現有測試的假模型寫法一致。
HTTP 測試沿用 tests/test_ac_server.py 直接建 handler、BytesIO 的寫法，不綁 port。
"""
import json
import re
from pathlib import Path

import pytest

from app.ac_service import AcAssistant
from core import permission
from tests.fakes import ScriptedLLM
from tests.test_ac_server import json_response, request


ROOT = Path(__file__).resolve().parent.parent
SELF_Q = "QL-W28 冷氣開了很久都不冷"
URGENT_Q = "冷氣漏水，水滴到旁邊的插座"
OUT_Q = "我家除濕機壞了"
PHONE_Q = "QL-W28 冷氣不冷，電話 0912-345-678"
STEP_KEYS = {"step", "label_zh", "detail", "ms"}


@pytest.fixture
def bot(tmp_path):
    return AcAssistant(trace_dir=tmp_path)


def create(assistant, question, via="find_agent"):
    return assistant.customer_create_case(question, [], {}, via)["case_id"]


def steps(assistant, case_id):
    return assistant.agent_trace(case_id)["steps"]


def step(assistant, case_id, name):
    found = [s for s in steps(assistant, case_id) if s["step"] == name]
    assert len(found) == 1, f"{name} 應恰有一步，實際 {len(found)}"
    return found[0]


def jsonl_text(directory):
    path = directory / "trace.jsonl"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def jsonl_rows(directory):
    return [json.loads(line) for line in jsonl_text(directory).splitlines() if line.strip()]


def dumps(value):
    return json.dumps(value, ensure_ascii=False)


def trace_texts(assistant, case_ids, directory):
    """任務單所說的「agent_trace 的 JSON」與「trace.jsonl 全文」，逐份分開，不串接。"""
    return [dumps(assistant.agent_trace(cid)) for cid in case_ids] + [jsonl_text(directory)]


def test_self_case_four_steps_in_order(bot):
    """依據：規格 D「customer_create_case 成功時依序寫入 4 步」mask、triage、retrieve、fields；
    retrieve「lane 為 self 時 skipped false、reason_zh 空字串」；fields detail「prefilled、missing」。

    推導：「不冷」在 app/ac_llm.py 離線用語表屬 troubleshooting；問題不含 core/ac_triage.py
    _FLAGS 紅旗詞，也不含 core/risk.py 風險詞 → lane self。QL-W28 符合 prefill 型號規則
    → prefilled 含 "model"；troubleshooting 欄位為 model、purchase_date、symptom、since、code（選填），
    已填 model、code 選填不列 missing → missing == ["purchase_date", "symptom", "since"]。
    """
    cid = create(bot, SELF_Q)
    assert [s["step"] for s in steps(bot, cid)] == ["mask", "triage", "retrieve", "fields"]
    assert step(bot, cid, "triage")["detail"]["lane"] == "self"
    retrieve = step(bot, cid, "retrieve")["detail"]
    assert retrieve["skipped"] is False
    assert retrieve["reason_zh"] == ""
    fields = step(bot, cid, "fields")["detail"]
    assert "model" in fields["prefilled"]
    assert fields["missing"] == ["purchase_date", "symptom", "since"]


def test_retrieve_matches_customer_search(bot):
    """依據：規格 D retrieve「articles 與同一問題 customer_search 回傳的文章 doc_id、順序完全相同，
    score 為 BM25 分數四捨五入到小數 3 位、由高到低」；考點「一致性」。

    推導：同一問題 SELF_Q 走同一 lane self 檢索，retrieve.detail.articles 與
    customer_search(q)["articles"] 的 doc_id 清單逐項相等（順序也一樣）；
    score 須為數字（非 bool）、由高到低，且已四捨五入到小數 3 位（round(s, 3) == s）。
    """
    searched = [a["doc_id"] for a in bot.customer_search(SELF_Q)["articles"]]
    cid = create(bot, SELF_Q)
    articles = step(bot, cid, "retrieve")["detail"]["articles"]
    assert [a["doc_id"] for a in articles] == searched
    scores = [a["score"] for a in articles]
    assert all(isinstance(s, (int, float)) and not isinstance(s, bool) for s in scores)
    assert scores == sorted(scores, reverse=True)
    assert all(round(s, 3) == s for s in scores)


def test_urgent_case_skips_retrieval(bot):
    """依據：規格 D triage detail 的 lane、reasons_zh；retrieve「lane 非 self 時 skipped true、
    articles 空、reason_zh 依 lane：urgent『急件不做自助檢索，直接轉人工』」；
    fields「missing: [案件 missing]」。

    推導：「漏水」＋「插座」同時命中 _FLAGS water_power 兩組 → lane urgent；
    ac_service.REASONS["water_power"] 為「水接近電源」。急件欄位為 model、stopped，
    問題沒有 QL- 型號 → missing == ["model", "stopped"]。
    """
    cid = create(bot, URGENT_Q)
    triage = step(bot, cid, "triage")["detail"]
    assert triage["lane"] == "urgent"
    assert "水接近電源" in triage["reasons_zh"]
    retrieve = step(bot, cid, "retrieve")["detail"]
    assert retrieve["skipped"] is True
    assert retrieve["articles"] == []
    assert retrieve["reason_zh"] == "急件不做自助檢索，直接轉人工"
    assert step(bot, cid, "fields")["detail"]["missing"] == ["model", "stopped"]


def test_out_of_scope_reason(bot):
    """依據：規格 D retrieve「lane 非 self 時 skipped true、articles 空、reason_zh 依 lane：
    out_of_scope『不是冷氣問題，不檢索』」。

    推導：問題含 _OTHER_APPLIANCES 的「除濕機」，且不含「冷氣」「冷暖」「QL-」→ out_of_scope。
    任務單寫 retrieve.reason_zh；規格把 reason_zh 放在 retrieve 步驟的 detail，故讀 detail["reason_zh"]。
    """
    cid = create(bot, OUT_Q)
    retrieve = step(bot, cid, "retrieve")["detail"]
    assert retrieve["skipped"] is True
    assert retrieve["articles"] == []
    assert retrieve["reason_zh"] == "不是冷氣問題，不檢索"


def private_fragments(docs):
    """任務單第 6 題：visibility=="internal" 或 type 為 internal／ticket 的 title，
    以及內文依 。！？換行切、strip 後長度 >= 8 的句子。不含 doc_id（任務單允許出現）。
    切句與文件篩選與 app/ac_privacy.customer_leaked 相同，只是不把 doc_id 算進去。
    """
    out = []
    for doc in docs:
        if doc.visibility == "internal" or doc.type in ("internal", "ticket"):
            out.append(doc.title)
            out.extend(s.strip() for s in re.split(r"[。！？\n]", doc.body) if len(s.strip()) >= 8)
    return [f for f in out if f]


def test_phone_number_masked_in_trace_and_file(tmp_path):
    """依據：規格 D mask「changed: 遮罩前後是否不同」、出口規則「任何 detail 字串都經 mask」；
    考點「個資：問題含手機號碼時，trace API 與 trace.jsonl 都不含原號碼，mask 步驟 changed 為 true」。
    資料：「trace_dir 不是 None 時，每寫入一步就在 trace_dir/trace.jsonl 追加一行」。

    推導：問題 PHONE_Q 的 0912-345-678 符合 core/pii.py _PHONE，遮罩後為「[手機]」，
    與原文不同 → mask.detail.changed is True。原號碼寫法 0912-345-678 與連續數字
    0912345678 都不得出現在該案 agent_trace JSON，也不得出現在 tmp_path/trace.jsonl。
    本測試不使用共用 bot fixture，直接以 tmp_path 當 trace_dir，與任務單字面一致。
    """
    assistant = AcAssistant(trace_dir=tmp_path)
    cid = create(assistant, PHONE_Q)
    assert step(assistant, cid, "mask")["detail"]["changed"] is True
    texts = trace_texts(assistant, [cid], tmp_path)
    assert texts[-1], "trace_dir 不是 None 時應寫入 trace.jsonl"
    for text in texts:
        assert "0912-345-678" not in text
        assert "0912345678" not in text


def test_trace_never_leaks_internal_content(bot, tmp_path):
    """依據：規格 D 出口規則「步驟裡只准出現公開文件的 title；內部規定與舊案件只寫 doc_id」；
    考點「權限：trace 的 API 回傳 JSON 與 trace.jsonl 全文，permission.leaked(…, 全部文件) 為假，
    且不含任何 internal／ticket 文件的 title 或內文句子（只准 doc_id）」。

    推導：挑公開案件（自助 SELF_Q）與急件 URGENT_Q 各呼叫一次 agent_card，
    使 card 步驟 evidence 含 internal／ticket。之後每一份 agent_trace JSON 以及
    trace.jsonl 全文，permission.leaked(text, bot.docs) is False；
    每份 visibility=="internal" 或 type 為 internal／ticket 的文件，其 title 與
    內文長度 >= 8 的句子（依 。！？換行切）都不得以子字串出現。doc_id 可以出現，故不列入片段。
    """
    cases = [create(bot, SELF_Q), create(bot, URGENT_Q)]
    for cid in cases:
        bot.agent_card(cid)
    fragments = private_fragments(bot.docs)
    for text in trace_texts(bot, cases, tmp_path):
        assert permission.leaked(text, bot.docs) is False
        for fragment in fragments:
            assert fragment not in text, f"trace 出現內部內容：{fragment}"


def test_card_step_single_and_detail(bot):
    """依據：規格 D「agent_card 實際計算時（快取命中不算）寫入或取代唯一一個 card『AI 處理卡』步驟」，
    detail 含 evidence（public／internal／ticket 三個 key）、card_ok、dropped、draft_called、notes；
    考點「快取：同案連呼兩次 agent_card，steps 只有一個 card」。

    推導：自助案與急件各連呼兩次 agent_card，第二次快取命中不算實際計算，
    故 steps 裡 card 恰一個。detail 必須含上述五個 key，且 evidence 的 key 集合
    恰為 public、internal、ticket。急件不呼叫 llm.draft → draft_called is False，
    notes 為 reply.notes == ["急件使用固定安全回覆"]。
    """
    cid = create(bot, SELF_Q)
    bot.agent_card(cid)
    bot.agent_card(cid)
    card = step(bot, cid, "card")["detail"]
    for key in ("evidence", "card_ok", "dropped", "draft_called", "notes"):
        assert key in card
    assert set(card["evidence"]) == {"public", "internal", "ticket"}

    urgent = create(bot, URGENT_Q)
    bot.agent_card(urgent)
    bot.agent_card(urgent)
    detail = step(bot, urgent, "card")["detail"]
    assert detail["draft_called"] is False
    assert detail["notes"] == ["急件使用固定安全回覆"]


def test_supplement_then_card(bot, tmp_path):
    """依據：規格 D「customer_supplement 成功時加一步 supplement『顧客補充』」
    detail {round: 補充後 rounds, keys: 本次非空補充的 key, priority_changed}；
    「card 被取代時檔案仍追加新的一行（檔案是流水帳）」；
    考點「快取：補充後再呼叫，card 仍只有一個且在 supplement 之後」。

    推導：任務單流程為 agent_ask(["purchase_date"]) → customer_supplement
    {"purchase_date": "2024-05-01"} → 再 agent_card。補充後 rounds == 1、
    keys == ["purchase_date"]；補充值「2024-05-01」不含紅旗或風險詞，priority 不變
    → priority_changed is False。補充會清掉 card 快取，再呼叫 agent_card 會實際重算、
    取代唯一的 card，且該 card 須排在 supplement 之後。

    任務單同時要求 trace.jsonl 的 card 行有 2 行。流水帳只在實際計算時追加，
    若補充前從未呼叫過 agent_card，jsonl 只會有 1 行 card。因此在 ask 前多呼叫
    一次 agent_card（第 1 行），補充後再呼叫（第 2 行，取代 steps 裡的那一個 card）。
    期望仍為 2 行，不放寬。此假設請見 REVIEW-58.md。
    """
    cid = create(bot, SELF_Q)
    bot.agent_card(cid)
    bot.agent_ask(cid, ["purchase_date"])
    bot.customer_supplement(cid, {"purchase_date": "2024-05-01"})
    bot.agent_card(cid)
    names = [s["step"] for s in steps(bot, cid)]
    supplement = step(bot, cid, "supplement")["detail"]
    assert supplement["round"] == 1
    assert supplement["keys"] == ["purchase_date"]
    assert supplement["priority_changed"] is False
    assert names.count("card") == 1
    assert names.index("card") > names.index("supplement")
    card_rows = [r for r in jsonl_rows(tmp_path) if r["case_id"] == cid and r["step"] == "card"]
    assert len(card_rows) == 2


def test_model_failure_marked_in_triage():
    """依據：規格 D triage detail「llm_ok: 分類模型是否成功」；考點「模型失敗：classify 拋例外時
    triage 步驟 llm_ok false、reasons_zh 含 REASON_ZH["llm_error"]」；資料「trace_dir … None 時只存在記憶體」。

    推導：tests/fakes.py 的 ScriptedLLM(fail="classify") 在 classify 時拋 RuntimeError →
    AcAssistant._triage_text 把分類當 None → core/ac_triage.triage 回原因碼 llm_error；
    任務單手抄 REASON_ZH["llm_error"] 為「模型呼叫失敗」。不傳 trace_dir：本題只看記憶體中的步驟，
    建案本身現有程式就做得到，缺的是 agent_trace（功能不存在）。
    """
    llm = ScriptedLLM(fail="classify")
    assistant = AcAssistant(llm=llm)
    cid = create(assistant, SELF_Q)
    assert llm.classified, "classify 應被呼叫過（才算模型失敗情境）"
    triage = step(assistant, cid, "triage")["detail"]
    assert triage["llm_ok"] is False
    assert "模型呼叫失敗" in triage["reasons_zh"]


def test_failed_create_leaves_no_trace(tmp_path):
    """依據：規格 D「customer_create_case 成功時依序寫入 4 步（失敗、拋 ValueError 時不建立任何步驟）」；
    介面「trace_dir 不是 None 時，每寫入一步就在 trace_dir/trace.jsonl 追加一行」。

    推導：via "bogus" 不在 auto／find_agent／unresolved → 現有程式拋 ValueError("轉接來源無效")；
    沒有任何步驟 → trace.jsonl 不存在或為空。必須傳 trace_dir=tmp_path，否則「檔案不存在」恆成立、測試空轉。
    """
    assistant = AcAssistant(trace_dir=tmp_path)
    with pytest.raises(ValueError, match="轉接來源無效"):
        assistant.customer_create_case(SELF_Q, [], {}, "bogus")
    path = tmp_path / "trace.jsonl"
    assert not path.exists() or path.read_text(encoding="utf-8") == ""


def test_trace_http_route():
    """依據：規格 D 介面「AcAssistant.agent_trace(case_id) … GET /api/agent/cases/{id}/trace；不存在 KeyError／404」。

    推導：存在的案件 → 200，body 的 steps 與 agent_trace 相同。不存在編號 → agent_trace 拋 KeyError →
    app/ac_server.py 的 _service 回 404 {"error": "找不到案件"}。只檢 404 不夠：路由不存在時
    現況也回 404，但 body 是 {"error": "找不到頁面"}，必須用 body 區分「案件不存在」與「路由不存在」。
    不傳 trace_dir（只用記憶體），讓失敗點落在路由／agent_trace 本身。
    """
    assistant = AcAssistant()
    cid = create(assistant, SELF_Q)
    h = request(assistant, method="GET", path=f"/api/agent/cases/{cid}/trace")
    h.do_GET()
    status, body = json_response(h)
    assert status == 200, body
    assert body["steps"] == assistant.agent_trace(cid)["steps"]

    missing = request(assistant, method="GET", path="/api/agent/cases/missing/trace")
    missing.do_GET()
    assert json_response(missing) == (404, {"error": "找不到案件"})
    with pytest.raises(KeyError):
        assistant.agent_trace("missing")


def test_customer_side_never_mentions_trace():
    """依據：規格 D「顧客端任何 API 回傳、ac_customer.html、ac_chat.js 都不得出現 trace 字樣或 /trace 路徑」；
    考點「顧客端隔離」。

    推導：customer_search、customer_create_case、customer_status 的回傳 JSON 不含字串「trace」；
    兩份顧客端原始碼不含「/trace」。本題不依賴 trace 功能，用 AcAssistant()（不傳 trace_dir），
    現況即可誠實執行；實作後也須維持通過。
    """
    for name in ("ac_customer.html", "ac_chat.js"):
        assert "/trace" not in (ROOT / "app" / name).read_text(encoding="utf-8"), name
    assistant = AcAssistant()
    created = assistant.customer_create_case(SELF_Q, [], {}, "find_agent")
    outputs = [
        assistant.customer_search(SELF_Q),
        created,
        assistant.customer_status(created["case_id"]),
    ]
    for out in outputs:
        assert "trace" not in dumps(out), out


def test_agent_page_has_trace_panel():
    """依據：規格 D 客服頁「案件內容下方一個 <details id="trace">，摘要文字『AI 處理過程』，預設收合。
    處理卡載入完成後再載入 /api/agent/cases/{id}/trace」「沿用不用 innerHTML」。

    推導：ac_agent.html 須有 id="trace" 的 <details> 開頭標籤且不帶 open 屬性（預設收合）；
    其 <summary> 內含「AI 處理過程」；原始碼含 /trace 路徑；不含 innerHTML。
    """
    html = (ROOT / "app" / "ac_agent.html").read_text(encoding="utf-8")
    tag = re.search(r"<details\b[^>]*\bid=[\"']trace[\"'][^>]*>", html)
    assert tag, "缺少 <details id=\"trace\">"
    assert not re.search(r"\sopen(?:[\s=>]|$)", tag.group(0)), "trace 面板應預設收合"
    assert re.search(r"<summary\b[^>]*>(?:(?!</summary>).)*AI 處理過程(?:(?!</summary>).)*</summary>",
                     html[tag.start():], re.DOTALL)
    assert "/trace" in html
    assert "innerHTML" not in html


def test_every_step_shape(bot):
    """依據：規格 D「每步恰含 {step, label_zh, detail, ms}；ms 為該步耗時毫秒、非負整數」。

    推導：涵蓋自助（含 card、supplement）與急件案件的全部步驟，每步 key 集合恰為四個，
    step、label_zh 為字串、detail 為 dict、ms 為非 bool 的 int 且 ≥ 0。
    """
    cid = create(bot, SELF_Q)
    bot.agent_card(cid)
    bot.agent_ask(cid, ["purchase_date"])
    bot.customer_supplement(cid, {"purchase_date": "2024-05-01"})
    urgent = create(bot, URGENT_Q)
    bot.agent_card(urgent)
    all_steps = steps(bot, cid) + steps(bot, urgent)
    assert all_steps
    for s in all_steps:
        assert set(s) == STEP_KEYS
        assert isinstance(s["step"], str) and isinstance(s["label_zh"], str)
        assert isinstance(s["detail"], dict)
        assert isinstance(s["ms"], int) and not isinstance(s["ms"], bool) and s["ms"] >= 0
