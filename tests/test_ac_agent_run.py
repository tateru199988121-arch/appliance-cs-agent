"""任務47 E3與HTTP；保固用真工具、計算期望值一律取自任務單。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import ac_server
from app.ac_service import AcAssistant, URGENT_MESSAGE
from tests.test_ac_agent_loop import action
from tests.test_ac_customer_chat import DAY, QUESTION, RecordingModel, make_bot
from tests.test_ac_server import json_response, request, response


def create(bot, question="QL-W28 冷氣開了很久都不冷"):
    return bot.customer_create_case(question, [], {}, "find_agent")["case_id"]


def find_results(value):
    """只走訪observations，容許規格未限定的工具結果外層包裝。"""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from find_results(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from find_results(child)


def test_urgent_case_uses_fixed_reply_without_model(tmp_path):
    """依據：E3「urgent案件不進agent，與agent_card急件規則相同」；固定安全回覆、無建議且0次呼叫。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由完整回傳鍵集合、固定回覆、空 steps 與 program_steps 及零模型呼叫斷言保留
    """
    model = RecordingModel(repeat=action("search_public", {"query": "冷氣"}))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create(bot, "冷氣漏水，水滴到旁邊的插座"))
    assert set(result) == {"reply", "suggest_ask", "stopped", "steps", "program_steps"}
    assert result["stopped"] == "urgent"
    assert result["reply"] == {"text": URGENT_MESSAGE + "客服會盡快與您聯繫確認狀況。",
                               "citations": [], "notes": ["急件使用固定安全回覆"]}
    assert result["suggest_ask"] == [] and result["steps"] == []
    assert result["program_steps"] == []
    assert model.states == []


def test_offline_agent_tool_order_and_missing_fields():
    """依據：E3離線表1、2、3、5、6；不冷非保固，三類固定查詢後建議缺漏欄位並完成。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由 program_steps 與 steps 的工具順序、缺漏欄位及公開引用斷言保留
    """
    bot = AcAssistant()
    result = bot.agent_run(create(bot))
    assert set(result) == {"reply", "suggest_ask", "stopped", "steps", "program_steps"}
    assert result["stopped"] == "finish"
    assert [s["detail"]["tool"] for s in result["program_steps"]] == [
        "search_public", "search_internal", "search_tickets"]
    assert [s["detail"]["tool"] for s in result["steps"]] == ["suggest_ask", "finish"]
    assert all(s["detail"]["allowed"] is True for s in result["steps"])
    assert result["suggest_ask"] == ["purchase_date", "symptom", "since"]
    assert result["reply"]["text"].startswith("您好，建議先參考：")
    assert result["reply"]["citations"]
    assert all(cid.startswith(("FAQ-", "MAN-")) for cid in result["reply"]["citations"])


@pytest.mark.parametrize("citation", ["INT-PRIVATE", "TKT-PRIVATE", "FAQ-101"])
def test_finish_rejects_private_or_unretrieved_citations(tmp_path, citation):
    """依據：E3「citations只能是本次取得公開id」；取得私有工具結果也不得引用，未取得公開id亦拒絕。

    2026-12-01 任務 59 改為非終止 rejected 回饋（依第二組盲測，草稿 5/7 被整份清空）：finish 被擋、理由列出非法 id；劇本用完未重送 → AI 未完成。
    """
    model = RecordingModel(action("search_public", {"query": "冷氣不冷"}),
                           action("search_internal", {"query": "內部核准"}),
                           action("search_tickets", {"query": "舊案"}),
                           action("finish", {"reply": "請確認濾網。", "citations": [citation]}))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create(bot))
    assert result["reply"]["text"] == ""
    finish = [s["detail"] for s in result["steps"] if s["detail"]["tool"] == "finish"]
    assert finish and finish[-1]["allowed"] is False and citation in finish[-1]["reason_zh"]
    assert any("AI 未完成" in note for note in result["reply"]["notes"])


def test_agent_budget_six_calls(tmp_path):
    """依據：E3「最多6次工具呼叫」「非finish時reply空、notes AI未完成」；第6次後停止而無第7次。"""
    model = RecordingModel(repeat=action("search_public", {"query": "冷氣不冷"}))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create(bot))
    assert result["stopped"] == "max_calls"
    assert result["reply"]["text"] == ""
    assert any("AI 未完成" in note for note in result["reply"]["notes"])
    assert len(result["steps"]) == len(model.states) == 6
    assert all(s["detail"]["tool"] == "search_public" for s in result["steps"])


def test_every_run_appends_its_steps_without_cache(tmp_path):
    """依據：E3「每次重新執行不快取」「同時追加到案件trace」；2026-12-01 加「finish 前須查內部規定」後劇本補 search_internal，兩次各三步，trace工具步共4且逐次相接。"""
    script = [action("search_public", {"query": "冷氣不冷"}),
              action("search_internal", {"query": "冷氣不冷"}),
              action("finish", {"reply": "請確認濾網。", "citations": ["FAQ-PUBLIC"]})]
    model = RecordingModel(*(script + script))
    bot = make_bot(tmp_path, model)
    cid = create(bot)
    first = bot.agent_run(cid)
    before = [s for s in bot.agent_trace(cid)["steps"] if s["step"] == "agent_tool"]
    second = bot.agent_run(cid)
    after = [s for s in bot.agent_trace(cid)["steps"] if s["step"] == "agent_tool"]
    assert first["stopped"] == second["stopped"] == "finish"
    assert len(first["steps"]) == len(second["steps"]) == 3
    assert len(model.states) == 6
    assert before == first["steps"]
    assert len(after) == 2 * len(before)
    assert after == first["steps"] + second["steps"]


@pytest.mark.parametrize("purchase_date,last_day,within", [
    ("2025-01-10", "2027-01-09", True),
    ("2024-02-29", "2026-02-28", False),
    ("2024-11-29", "2026-11-28", False),
])
def test_real_check_warranty_tool_calendar_results(purchase_date, last_day, within):
    """依據：E工具「加兩年同月同日減1天，2/29視為3/1再減1天」；以2026-11-29驗任務單三個手算值。

    經真服務註冊的check_warranty取得結果，假模型只記錄而不計算，避免測到測試自製公式。
    """
    model = RecordingModel(action("check_warranty", {"purchase_date": purchase_date}),
                           action("search_internal", {"query": "保固"}),
                           action("search_public", {"query": "保固"}),
                           action("finish", {"reply": "請由客服核對保固。", "citations": ["FAQ-119"]}))
    bot = AcAssistant(llm=model, as_of=DAY)
    result = bot.agent_run(create(bot, "QL-W28 是 2025/01/10 買的，還在保固內嗎"))
    expected = {"purchase_date": purchase_date, "last_day": last_day, "within": within,
                "doc_id": "FAQ-119", "note": "在期限內也不代表維修都不收費，是否屬保固範圍由客服核對"}
    assert len(model.states) == 4
    assert expected in list(find_results(model.states[1]["observations"]))
    assert result["steps"][0]["detail"]["allowed"] is True
    assert result["steps"][0]["detail"]["result_ids"] == ["FAQ-119"]
    assert result["stopped"] == "finish"
    assert result["reply"]["citations"] == ["FAQ-119"]
    assert result["reply"]["text"] == "請由客服核對保固。"


def test_real_check_warranty_tool_future_purchase_error():
    """依據：E工具「購買日晚於as_of→結果error」；2027-01-01晚於2026-11-29，是合法參數的工具錯誤結果。"""
    model = RecordingModel(action("check_warranty", {"purchase_date": "2027-01-01"}),
                           action("search_internal", {"query": "保固"}),
                           action("search_public", {"query": "保固"}),
                           action("finish", {"reply": "", "citations": []}))
    bot = AcAssistant(llm=model, as_of=DAY)
    result = bot.agent_run(create(bot, "QL-W28 是 2025/01/10 買的，還在保固內嗎"))
    assert len(model.states) == 4
    assert {"error": "購買日晚於今天"} in list(find_results(model.states[1]["observations"]))
    assert result["steps"][0]["detail"]["allowed"] is True


def test_real_check_warranty_tool_bad_date_is_invalid():
    """依據：E工具「日期格式錯→參數不正確」；2025/13/01格式及月份皆錯，兩次即invalid。"""
    model = RecordingModel(repeat=action("check_warranty", {"purchase_date": "2025/13/01"}))
    bot = AcAssistant(llm=model, as_of=DAY)
    result = bot.agent_run(create(bot, "QL-W28 是 2025/01/10 買的，還在保固內嗎"))
    assert result["stopped"] == "invalid"
    assert len(result["steps"]) == len(model.states) == 2
    assert all(s["detail"]["allowed"] is False and s["detail"]["reason_zh"] == "參數不正確"
               for s in result["steps"])


@pytest.mark.parametrize("path,name,payload,args", [
    ("/api/customer/chat", "customer_chat", {"message": QUESTION}, (None, QUESTION, None)),
    ("/api/customer/chat", "customer_chat",
     {"conversation_id": "CONV-1", "message": "QL-W28", "values": {"model": "QL-W28"}},
     ("CONV-1", "QL-W28", {"model": "QL-W28"})),
    ("/api/agent/cases/C01/agent_run", "agent_run", {}, ("C01", "fixed")),
    ("/api/agent/cases/C01/agent_run", "agent_run", {"policy": "model"}, ("C01", "model")),
])
def test_http_new_post_routes_forward_to_service(path, name, payload, args):
    """依據：E2/E3新POST入口；用假服務驗200及實際轉送參數，未知路由404不能假裝已實作。

    2026-12-01 任務 66 雙按鈕：agent_run 省略 policy 轉送 fixed，明確指定 model 則轉送 model。
    """
    call = Mock(return_value={"ok": True})
    handler = request(SimpleNamespace(**{name: call}), path=path, payload=payload)
    handler.do_POST()
    assert json_response(handler) == (200, {"ok": True})
    call.assert_called_once_with(*args)


@pytest.mark.parametrize("path,name,payload,args", [
    ("/api/customer/chat", "customer_chat", {"conversation_id": "missing", "message": QUESTION},
     ("missing", QUESTION, None)),
    ("/api/agent/cases/missing/agent_run", "agent_run", {}, ("missing", "fixed")),
    ("/api/agent/cases/missing/agent_run", "agent_run", {"policy": "model"}, ("missing", "model")),
])
def test_http_missing_id_is_service_key_error_404(path, name, payload, args):
    """依據：E2/E3「不存在KeyError/404」；確認服務真的被呼叫，避免未註冊路由的404假綠。

    2026-12-01 任務 66 雙按鈕：fixed 預設與明確 model 均驗證轉送參數及服務 KeyError 對應 404。
    """
    call = Mock(return_value={"ok": True})
    good = request(SimpleNamespace(**{name: call}), path=path, payload=payload)
    good.do_POST()
    assert json_response(good) == (200, {"ok": True})
    call.assert_called_once_with(*args)
    call.reset_mock()
    call.side_effect = KeyError("missing")
    handler = request(SimpleNamespace(**{name: call}), path=path, payload=payload)
    handler.do_POST()
    call.assert_called_once_with(*args)
    status, data = json_response(handler)
    assert status == 404 and set(data) == {"error"}


def test_http_real_customer_chat_200():
    """依據：E2 POST customer/chat入口；真離線服務的示範問題應200並問型號。"""
    handler = request(AcAssistant(), path="/api/customer/chat", payload={"message": QUESTION})
    handler.do_POST()
    status, data = json_response(handler)
    assert status == 200
    assert data["type"] == "ask" and data["text"] == "為了協助您，請提供：型號。"


def test_http_real_agent_run_200():
    """依據：E3 POST cases/id/agent_run入口；既存自助案件透過真離線服務應200且finish。"""
    bot = AcAssistant()
    handler = request(bot, path=f"/api/agent/cases/{create(bot)}/agent_run", payload={})
    handler.do_POST()
    status, data = json_response(handler)
    assert status == 200 and data["stopped"] == "finish"


@pytest.mark.parametrize("endpoint", ["conversation", "case"])
def test_http_real_unknown_ids_404_after_route_exists(endpoint):
    """依據：E2/E3真服務未知編號404；先驗同一路由已能200，排除全路由缺失造成的假綠。"""
    bot = AcAssistant()
    if endpoint == "conversation":
        path = "/api/customer/chat"
        good = request(bot, path=path, payload={"message": QUESTION})
        bad_payload = {"conversation_id": "missing", "message": QUESTION}
    else:
        path = f"/api/agent/cases/{create(bot)}/agent_run"
        good = request(bot, path=path, payload={})
        path = "/api/agent/cases/missing/agent_run"
        bad_payload = {}
    good.do_POST()
    assert json_response(good)[0] == 200
    bad = request(bot, path=path, payload=bad_payload)
    bad.do_POST()
    assert json_response(bad)[0] == 404


def test_customer_html_and_script_keep_agent_api_isolated():
    """依據：E0「既有契約一律不改」及E畫面兩端入口；顧客HTML與所用腳本不得呼叫客服API。"""
    handler = request(method="GET", path="/")
    handler.do_GET()
    status, _, raw = response(handler)
    assert status == 200 and b"/api/agent" not in raw
    assert "/api/agent" not in ac_server.CUSTOMER.read_text(encoding="utf-8")
    script = ac_server.CUSTOMER.parent / "ac_chat.js"
    assert "/api/agent" not in script.read_text(encoding="utf-8")
