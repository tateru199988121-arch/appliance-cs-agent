"""任務31：僅B追問流程，依規格手算；自建文件、不連網、不綁port。

任務單寫四個路由，但B原文實際列五個；本檔逐一涵蓋五個。
狀態、快取與版號從真服務觀察；不以mock取代待驗收的B方法。
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
import json

import pytest

from app.ac_service import AcAssistant, URGENT_MESSAGE
from core.ac_triage import Triage
from core.models import Classification, Draft
from tests.test_ac_card import DAY, RecordingLLM, article, create, raw_card
from tests.test_ac_server import json_response, request


@pytest.fixture
def setup_followup(tmp_path):
    article(tmp_path, "FAQ-A")
    article(tmp_path, "INT-B", "internal", "內部專案須經區域主管書面核准。",
            title="區域專案核准辦法", secrets="月桂專案核可,680 元")
    article(tmp_path, "TKT-B", "ticket", "歷史案件由專案窗口另行議價。", title="歷史議價案件")
    article(tmp_path, "INT-OLD", "internal", "失效內部仍須保護的完整句。", end="2026-11-28")
    llm = RecordingLLM()
    llm.classification = Classification("troubleshooting")
    return AcAssistant(kb_dir=tmp_path, as_of=DAY, llm=llm), llm


def snapshot(bot, cid):
    """拒絕前後比對完整記憶體案件，包含fields/rounds/version/card，不只比status。"""
    return deepcopy(bot._cases[cid])


def followup(rounds=0, asked=None, message="", supplemented=False):
    return {"rounds": rounds, "asked": asked or [], "message": message, "supplemented": supplemented}


def efficiency(closed=0, rounds=0, average=None, unchanged=0, edited=0):
    return {"closed_cases": closed, "ask_rounds": rounds, "rounds_per_case": average,
            "drafts_used_unchanged": unchanged, "drafts_edited": edited}


def test_initial_status_followup_and_empty_efficiency(setup_followup):
    """零案件平均None；建一案rounds=0，平均0/1=0.0；open不公開欄位、訊息、回覆。"""
    bot, _ = setup_followup
    assert bot.agent_efficiency() == efficiency()
    cid = create(bot)
    assert bot.customer_status(cid) == {"case_id": cid, "status": "open", "status_zh": "客服處理中",
                                       "message": "", "fields": [], "reply": "", "safety_message": None}
    assert bot.agent_followup(cid) == followup()
    assert bot.agent_efficiency() == efficiency(average=0.0)


@pytest.mark.parametrize("note,suffix", [("", ""), ("請在安全位置填寫", "\n請在安全位置填寫"),
                                         ("聯絡 0900-000-123", "\n聯絡 [手機]"),
                                         ("甲" * 300, "\n" + "甲" * 300), (" ", "\n ")])
def test_ask_exact_message_order_fields_and_no_model(setup_followup, note, suffix):
    """輸入code/since/model反序仍按原欄位model/since/code：標點逐字，非空note接換行。

    300字含邊界合法；空白note仍是非空字串。ask/status/followup不呼叫任何模型。
    """
    bot, llm = setup_followup
    cid = create(bot, values={"model": "不知道", "since": "昨天"})
    llm.classify = Mock(side_effect=AssertionError("追問不應分類"))
    expected = "為了協助您，請補充：型號、開始時間、顯示代碼（選填）。" + suffix
    assert bot.agent_ask(cid, ["code", "since", "model"], note) == {"message": expected}
    result = bot.customer_status(cid)
    assert result == {"case_id": cid, "status": "waiting", "status_zh": "等您補充資料",
                      "message": expected, "reply": "", "safety_message": None,
                      "fields": [{"key": "model", "label": "型號", "optional": False, "value": "不知道"},
                                 {"key": "since", "label": "開始時間", "optional": False, "value": "昨天"},
                                 {"key": "code", "label": "顯示代碼（選填）", "optional": True, "value": ""}]}
    record = bot.agent_followup(cid)
    assert set(record) == {"rounds", "asked", "message", "supplemented"}
    assert record["rounds"] == 0 and record["supplemented"] is False
    assert len(record["asked"]) == 3 and set(record["asked"]) == {"model", "since", "code"}
    assert record["message"] == expected
    assert not llm.classify.called and llm.cards == llm.drafts == []


@pytest.mark.parametrize("keys", [[], None, "model", ("model",), {}, ["model", "model"],
                                   ["unknown"], ["goal"], [1], [["model"]], ["model", None]])
@pytest.mark.parametrize("state", ["open", "waiting"])
def test_invalid_ask_keys_preserve_entire_case(setup_followup, keys, state):
    """keys須非空list、不重複且屬原欄位；錯誤型別也應ValueError，open/waiting均不改案。"""
    bot, _ = setup_followup
    cid = create(bot)
    if state == "waiting":
        bot.agent_ask(cid, ["model"])
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        bot.agent_ask(cid, keys)
    assert snapshot(bot, cid) == before


LEAKS = ["INT-B", "區域專案核准辦法", "內部專案須經區域主管書面核准", "TKT-B", "歷史議價案件",
         "歷史案件由專案窗口另行議價", "月桂專案", "新台幣680", "失效內部仍須保護的完整句"]


@pytest.mark.parametrize("note", [None, 1, [], "甲" * 301, *LEAKS])
def test_invalid_or_private_note_keeps_previous_question(setup_followup, note):
    """note非字串、301字、內部id/標題/整句/ticket/secret前四字/同值金額/失效資料皆拒絕。"""
    bot, _ = setup_followup
    cid = create(bot)
    bot.agent_ask(cid, ["model"], "原追問")
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        bot.agent_ask(cid, ["since"], note)
    assert snapshot(bot, cid) == before


def test_waiting_ask_replaces_previous_without_counting_round(setup_followup):
    """waiting再問取代：只剩since及新訊息；兩次追問未補充，rounds/ask_rounds仍0。"""
    bot, _ = setup_followup
    cid = create(bot)
    bot.agent_ask(cid, ["model"], "舊備註")
    expected = "為了協助您，請補充：開始時間。\n新備註"
    assert bot.agent_ask(cid, ["since"], "新備註") == {"message": expected}
    assert bot.agent_followup(cid) == followup(asked=["since"], message=expected)
    status = bot.customer_status(cid)
    assert [f["key"] for f in status["fields"]] == ["since"]
    assert status["message"] == expected and "舊備註" not in json.dumps(status, ensure_ascii=False)
    assert bot.agent_efficiency() == efficiency(average=0.0)


@pytest.mark.parametrize("state", ["open", "waiting"])
def test_reply_closes_open_or_waiting_and_closed_terminal(setup_followup, state):
    """open/waiting都可結案；closed三種寫入皆ValueError，完整案件不變，回覆只在closed顯示。"""
    bot, _ = setup_followup
    cid = create(bot)
    if state == "waiting":
        bot.agent_ask(cid, ["model"])
    bot.agent_reply(cid, "請依說明處理 0900-000-123")
    expected = {"case_id": cid, "status": "closed", "status_zh": "已回覆", "message": "",
                "fields": [], "reply": "請依說明處理 [手機]", "safety_message": None}
    assert bot.customer_status(cid) == expected
    before = snapshot(bot, cid)
    for action in (lambda: bot.agent_ask(cid, ["model"]),
                   lambda: bot.customer_supplement(cid, {"model": "不知道"}),
                   lambda: bot.agent_reply(cid, "再次回覆")):
        with pytest.raises(ValueError):
            action()
        assert snapshot(bot, cid) == before


@pytest.mark.parametrize("text", ["", " ", None, "甲" * 2001, *LEAKS])
def test_waiting_invalid_reply_keeps_waiting(setup_followup, text):
    """waiting回覆仍須既有安全驗證；拒絕時保留追問與waiting，不誤結案。"""
    bot, _ = setup_followup
    cid = create(bot)
    bot.agent_ask(cid, ["model"])
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        bot.agent_reply(cid, text)
    assert snapshot(bot, cid) == before


@pytest.mark.parametrize("method,args", [("agent_ask", (["model"],)), ("customer_status", ()),
                                        ("customer_supplement", ({"model": "不知道"},)),
                                        ("agent_followup", ())])
def test_unknown_case_keyerror(setup_followup, method, args):
    """四個以id取案的新服務不存在皆KeyError；不是AttributeError或驗證錯誤。"""
    bot, _ = setup_followup
    with pytest.raises(KeyError):
        getattr(bot, method)("不存在", *args)


@pytest.mark.parametrize("values", [None, [], "model", {}, {"unknown": "x"}, {"since": "昨天"},
                                     {"model": 1}, {"model": None}, {"model": "甲" * 501},
                                     {"model": ""}, {"model": " \n\t"},
                                     {"model": "不知道", "since": "昨天"}])
def test_supplement_invalid_preserves_waiting_case(setup_followup, values):
    """非空dict、限被追問key、字串≤500且至少一項非空白；任一非法項使整次拒絕。"""
    bot, _ = setup_followup
    cid = create(bot)
    bot.agent_ask(cid, ["model"])
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        bot.customer_supplement(cid, values)
    assert snapshot(bot, cid) == before


def test_open_cannot_supplement(setup_followup):
    """尚未追問的open不可補充；拒絕不建立round、不改任何欄位。"""
    bot, _ = setup_followup
    cid = create(bot)
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        bot.customer_supplement(cid, {"model": "不知道"})
    assert snapshot(bot, cid) == before


def test_supplement_merges_masks_missing_rounds_and_is_copy(setup_followup):
    """四必填model/date/symptom/since；since原填昨天，補model+symptom後只剩date，空白since不覆蓋。

    model500字合法、symptom手機遮罩、選填code不列missing；成功一次rounds=1，二次未問拒絕。
    """
    bot, _ = setup_followup
    cid = create(bot, values={"since": "昨天"})
    bot.agent_ask(cid, ["model", "symptom", "since"])
    result = bot.customer_supplement(cid, {"model": "甲" * 500, "symptom": "0900-000-123", "since": "  "})
    assert result == bot.customer_status(cid)
    assert result["status"] == "open" and result["fields"] == [] and result["message"] == ""
    detail = bot.agent_case(cid)
    assert detail["missing"] == ["purchase_date"]
    assert {f["key"]: f["value"] for f in detail["fields"]} == {
        "model": "甲" * 500, "purchase_date": "", "symptom": "[手機]", "since": "昨天", "code": ""}
    record = bot.agent_followup(cid)
    assert record["rounds"] == 1 and record["supplemented"] is True
    result["status"] = "污染"
    record["asked"].append("污染")
    assert bot.customer_status(cid)["status"] == "open"
    assert "污染" not in bot.agent_followup(cid)["asked"]
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        bot.customer_supplement(cid, {"model": "不知道"})
    assert snapshot(bot, cid) == before


@pytest.mark.parametrize("leak", LEAKS)
@pytest.mark.parametrize("state", ["waiting", "closed"])
def test_customer_status_whole_json_cleans_private_values(setup_followup, leak, state):
    """逐值清空不是整包丟棄：waiting field保留key/label/optional且value空，正常since仍昨天。

    closed歷史回覆可能因文件更新變機密；先合法結案再換文件，驗證讀取時仍清理整份JSON。
    """
    bot, _ = setup_followup
    cid = create(bot, values={"model": leak, "since": "昨天"})
    if state == "waiting":
        bot.agent_ask(cid, ["model", "since"])
    else:
        original = bot.docs
        bot.docs = []
        bot.agent_reply(cid, leak)
        bot.docs = original
    result = bot.customer_status(cid)
    serialized = json.dumps(result, ensure_ascii=False)
    assert leak not in serialized
    assert set(result) == {"case_id", "status", "status_zh", "message", "fields", "reply", "safety_message"}
    if state == "waiting":
        assert result["fields"] == [{"key": "model", "label": "型號", "optional": False, "value": ""},
                                    {"key": "since", "label": "開始時間", "optional": False, "value": "昨天"}]
    else:
        assert result["reply"] == ""


def test_status_cleans_message_nested_labels_and_envelope_values(setup_followup):
    """整份JSON任一值均清理：在追問後新增內部文件，讓case_id、message、label、status_zh變機密。

    不假設只過濾value/reply；動態知識庫只在測試記憶體注入，沒有寫data或規格。
    """
    from core.models import Doc
    bot, _ = setup_followup
    cid = create(bot)
    message = bot.agent_ask(cid, ["model"])["message"]
    for n, secret in enumerate([cid, message, "型號", "等您補充資料"]):
        bot.docs.append(Doc("INT-DYNAMIC" + str(n), "internal", "internal", "獨有內部標題" + str(n),
                            "獨有內部內容完整句。", DAY, secrets=(secret,)))
    result = bot.customer_status(cid)
    assert result["case_id"] == result["message"] == result["status_zh"] == ""
    assert result["fields"][0]["label"] == ""
    assert result["status"] == "waiting"


@pytest.mark.parametrize("danger,reason", [("冷氣冒煙", "smoke_fire"), ("插頭發熱", "plug_heat"),
                                           ("漏水流到插座", "water_power"), ("冷媒自己補", "refrigerant")])
def test_supplement_urgent_moves_ahead_keeps_fields_and_unions_reasons(setup_followup, danger, reason):
    """先normal/高/normal三案；第三案補危險升urgent後順序3/2/1，原五欄不變。

    新危險原因須保留；升級後status與supplement都須有固定安全訊息，結案後None。
    """
    bot, _ = setup_followup
    first = create(bot)
    high = create(bot, "冷氣退款")
    cid = create(bot, "濾網保養")
    original_fields = bot.agent_case(cid)["fields"]
    bot.agent_ask(cid, ["symptom"])
    result = bot.customer_supplement(cid, {"symptom": danger})
    assert result["safety_message"] == URGENT_MESSAGE
    assert bot.customer_status(cid)["safety_message"] == URGENT_MESSAGE
    rows = bot.agent_cases()
    assert [r["case_id"] for r in rows] == [cid, high, first]
    assert rows[0]["priority"] == "urgent"
    detail = bot.agent_case(cid)
    assert [f["key"] for f in detail["fields"]] == ["model", "purchase_date", "symptom", "since", "code"]
    assert [(f["label"], f["optional"]) for f in detail["fields"]] == [(f["label"], f["optional"]) for f in original_fields]
    assert reason in bot._cases[cid]["route"].reasons
    assert bot._cases[cid]["route"].lane == "urgent"
    bot.agent_reply(cid, "客服會盡快聯繫")
    assert bot.customer_status(cid)["safety_message"] is None


@pytest.mark.parametrize("old,new,expected", [
    (Triage("self", "normal", (), "troubleshooting"), Triage("direct", "high", ("refund",), "other"), ("direct", "high", {"refund"})),
    (Triage("direct", "high", ("refund",), "troubleshooting"), Triage("urgent", "urgent", ("shock",), "safety"), ("urgent", "urgent", {"refund", "shock"})),
    (Triage("urgent", "urgent", ("shock",), "safety"), Triage("self", "normal", (), "usage"), ("urgent", "urgent", {"shock"})),
    (Triage("direct", "high", ("refund",), "troubleshooting"), Triage("self", "normal", (), "usage"), ("direct", "high", {"refund"})),
    (Triage("direct", "normal", ("llm_error",), "troubleshooting"), Triage("self", "normal", (), "usage"), ("direct", "normal", {"llm_error"})),
])
def test_priority_only_strictly_higher_and_masked_retriage(setup_followup, monkeypatch, old, new, expected):
    """normal<high<urgent；相同級別亦不換lane；補充分流只看原問題+換行+本次值，先遮罩。

    注入公開triage隔離分類，預期理由手列聯集；不得把舊欄位或前輪補充拼入本次分流。
    """
    bot, _ = setup_followup
    classifier = Mock(return_value=old)
    monkeypatch.setattr(bot, "triage", classifier)
    cid = create(bot, "原問題", {"model": "舊型號"})
    bot.agent_ask(cid, ["model"])
    classifier.return_value = new
    bot.customer_supplement(cid, {"model": "0900-000-123"})
    assert classifier.call_args.args == ("原問題\n[手機]",)
    route = bot._cases[cid]["route"]
    assert (route.lane, route.priority, set(route.reasons)) == expected


def test_urgent_status_safety_open_waiting_closed(setup_followup):
    """已是急件open/waiting均提供安全訊息；closed才消失，未回覆時reply皆空。"""
    bot, _ = setup_followup
    cid = create(bot, "冷氣冒煙")
    assert bot.customer_status(cid)["safety_message"] == URGENT_MESSAGE
    bot.agent_ask(cid, ["stopped"])
    assert bot.customer_status(cid)["safety_message"] == URGENT_MESSAGE
    assert bot.customer_status(cid)["reply"] == ""
    bot.agent_reply(cid, "請聯絡客服")
    assert bot.customer_status(cid)["safety_message"] is None


def test_supplement_cache_invalidation_and_version(setup_followup):
    """同案補前重查快取只call1次；補充version改變且card消失；補後重查只再call1次，共2次。"""
    bot, llm = setup_followup
    cid = create(bot)
    bot.agent_card(cid)
    bot.agent_card(cid)
    before = bot._cases[cid]["version"]
    bot.agent_ask(cid, ["model"])
    bot.customer_supplement(cid, {"model": "不知道"})
    assert bot._cases[cid]["version"] != before and "card" not in bot._cases[cid]
    bot.agent_card(cid)
    bot.agent_card(cid)
    assert len(llm.cards) == len(llm.drafts) == 2
    assert llm.cards[-1][1]["model"] == "不知道"


def test_card_cached_during_supplement_classification_does_not_reject_supplement(setup_followup):
    bot, llm = setup_followup
    cid = create(bot, values={"model": "舊型號"})
    bot.agent_ask(cid, ["model"])
    version = bot._cases[cid]["version"]
    cached_drafts = []

    def classify(text):
        card = bot.agent_card(cid)
        assert bot._cases[cid]["card"] == card
        cached_drafts.append(card["reply"]["text"])
        return Classification("troubleshooting")

    llm.classify = classify
    result = bot.customer_supplement(cid, {"model": "新型號"})

    assert result["status"] == "open"
    assert bot._cases[cid]["version"] == version + 1
    assert "card" not in bot._cases[cid]
    assert cached_drafts == [bot._cases[cid]["last_draft"]]
    assert len(llm.cards) == len(llm.drafts) == 1
    bot.agent_card(cid)
    assert len(llm.cards) == len(llm.drafts) == 2
    assert llm.cards[-1][1]["model"] == "新型號"


def test_inflight_agent_card_cannot_recache_after_real_supplement(setup_followup):
    """卡以舊model快照進行時真正補充；完成仍可回舊結果，但不得寫回新版快取。

    Event確保先讀快照才補充，finally放行避免失敗時掛住；第二次卡才以新model快取。
    """
    bot, llm = setup_followup
    cid = create(bot, values={"model": "舊型號"})
    bot.agent_ask(cid, ["model"])
    entered, release = Event(), Event()
    original = llm.case_card

    def blocked(question, fields, evidence):
        entered.set()
        assert release.wait(5)
        return raw_card(summary=fields["model"])

    llm.case_card = blocked
    version = bot._cases[cid]["version"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(bot.agent_card, cid)
        try:
            assert entered.wait(2)
            bot.customer_supplement(cid, {"model": "新型號"})
            assert bot._cases[cid]["version"] != version
        finally:
            release.set()
        assert future.result(timeout=2)["summary"] == "舊型號"
    assert "card" not in bot._cases[cid]
    llm.case_card = original
    bot.agent_card(cid)
    assert llm.cards[-1][1]["model"] == "新型號"


def test_rounds_and_efficiency_hand_calculated(setup_followup):
    """三案補充2/1/0次，成功補充總3、全部案件平均3/3=1.0；追問替換與拒絕不計。

    A快取草稿後補充使快取失效，仍以最後草稿比對：去頭尾空白相同unchanged1。
    B重產生新草稿後用舊草稿結案算edited1；C無草稿結案兩項都不加，closed3。
    """
    bot, llm = setup_followup
    a, b, c = [create(bot) for _ in range(3)]
    old_metrics = bot.metrics()
    draft = bot.agent_card(a)["reply"]["text"]
    assert draft == "請依公開說明保養。"
    for cid, count in [(a, 2), (b, 1)]:
        for _ in range(count):
            bot.agent_ask(cid, ["model"])
            bot.agent_ask(cid, ["model"], "取代")
            with pytest.raises(ValueError):
                bot.customer_supplement(cid, {"model": " "})
            bot.customer_supplement(cid, {"model": "不知道"})
    assert bot.agent_efficiency() == efficiency(rounds=3, average=1.0)
    assert [bot.agent_followup(cid)["rounds"] for cid in (a, b, c)] == [2, 1, 0]
    assert [bot.agent_followup(cid)["supplemented"] for cid in (a, b, c)] == [True, True, False]
    llm.draft_result = Draft("第二次產生的不同草稿", ("FAQ-A",))
    bot.agent_card(b)
    bot.agent_reply(a, " \n" + draft + "\t ")
    bot.agent_reply(b, draft)
    bot.agent_reply(c, "自行撰寫")
    assert bot.agent_efficiency() == efficiency(3, 3, 1.0, 1, 1)
    with pytest.raises(ValueError):
        bot.agent_reply(a, draft)
    assert bot.agent_efficiency() == efficiency(3, 3, 1.0, 1, 1)
    assert bot.metrics() == old_metrics


@pytest.mark.parametrize("empty_draft", [False, True])
def test_no_nonempty_draft_not_counted_as_edited(setup_followup, empty_draft):
    """一案零補充平均0；未產卡或卡回覆清空時，結案不算原樣或修改，closed1。"""
    bot, llm = setup_followup
    cid = create(bot)
    if empty_draft:
        llm.draft_result = Draft("INT-B", ("FAQ-A",))
        assert bot.agent_card(cid)["reply"]["text"] == ""
    bot.agent_reply(cid, "自行撰寫")
    assert bot.agent_efficiency() == efficiency(1, 0, 0.0)


ROUTES = [
    ("POST", "/api/agent/cases/C01/ask", "agent_ask", ("C01", ["model"], "備註"), {"keys": ["model"], "note": "備註"}),
    ("POST", "/api/customer/status", "customer_status", ("C01",), {"case_id": "C01"}),
    ("POST", "/api/customer/supplement", "customer_supplement", ("C01", {"model": "不知道"}), {"case_id": "C01", "values": {"model": "不知道"}}),
    ("GET", "/api/agent/cases/C01/followup", "agent_followup", ("C01",), None),
    ("GET", "/api/agent/efficiency", "agent_efficiency", (), None),
]


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
def test_all_five_new_routes(verb, path, name, args, payload):
    """原文五路由轉送參數，回200 JSON/no-store/正確長度；mock只隔離HTTP與服務。"""
    result = {"result": "新介面成功"}
    call = Mock(return_value=result)
    h = request(SimpleNamespace(**{name: call}), method=verb, path=path, payload=payload)
    getattr(h, "do_" + verb)()
    assert json_response(h) == (200, result)
    call.assert_called_once_with(*args)


def test_ask_route_note_defaults_empty():
    """ask只必填keys，省略note應用預設空字串，不可400。"""
    call = Mock(return_value={"message": "訊息"})
    h = request(SimpleNamespace(agent_ask=call), path="/api/agent/cases/C01/ask", payload={"keys": ["model"]})
    h.do_POST()
    assert json_response(h) == (200, {"message": "訊息"})
    assert call.call_count == 1
    assert call.call_args.args in (("C01", ["model"]), ("C01", ["model"], ""))


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
@pytest.mark.parametrize("exception,status", [(KeyError("秘密"), 404), (ValueError("秘密"), 400),
                                              (RuntimeError("秘密"), 500)])
def test_new_route_errors_call_service_and_sanitize(verb, path, name, args, payload, exception, status):
    """實際呼叫服務才可接受404/400，避免未知路由404假綠；例外內容與堆疊不外洩。"""
    call = Mock(side_effect=exception)
    h = request(SimpleNamespace(**{name: call}), method=verb, path=path, payload=payload)
    getattr(h, "do_" + verb)()
    code, data = json_response(h)
    call.assert_called_once_with(*args)
    assert code == status and set(data) == {"error"}
    if status == 404:
        assert data == {"error": "找不到案件"}
    if status == 500:
        assert data == {"error": "伺服器處理失敗，請稍後再試"}
    assert "秘密" not in json.dumps(data, ensure_ascii=False)
    assert b"Traceback" not in h.wfile.getvalue()


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES[:3])
@pytest.mark.parametrize("raw", [b"", b"broken", b"\xff", b"null", b"[]", b"{}"])
def test_new_post_routes_bad_json_400(verb, path, name, args, payload, raw):
    """三POST空body、壞UTF8/JSON、非物件、缺必填均400且不呼叫服務。"""
    call = Mock()
    h = request(SimpleNamespace(**{name: call}), path=path, raw=raw)
    h.do_POST()
    assert json_response(h)[0] == 400
    call.assert_not_called()


@pytest.mark.parametrize("path,name,payload", [
    ("/api/agent/cases/C01/ask", "agent_ask", {"note": "備註"}),
    ("/api/customer/supplement", "customer_supplement", {"case_id": "C01"}),
    ("/api/customer/supplement", "customer_supplement", {"values": {"model": "x"}}),
])
def test_each_missing_required_post_field(path, name, payload):
    """逐一缺keys/case_id/values回400，不靠所有欄位都缺的同一案例。"""
    call = Mock()
    h = request(SimpleNamespace(**{name: call}), path=path, payload=payload)
    h.do_POST()
    assert json_response(h)[0] == 400
    call.assert_not_called()


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES[:3])
@pytest.mark.parametrize("length", ["-1", "１２", "10001"])
def test_new_post_length_rejected_before_read(verb, path, name, args, payload, length):
    """新POST仍承接既有長度限制，非法時先400，游標0表示未讀body。"""
    call = Mock()
    h = request(SimpleNamespace(**{name: call}), path=path, payload=payload, length=length)
    h.do_POST()
    assert json_response(h)[0] == 400 and h.rfile.tell() == 0
    call.assert_not_called()


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
def test_new_routes_host_guard(verb, path, name, args, payload):
    """五路由都先擋非本機Host，403且完全不處理服務。"""
    call = Mock()
    h = request(SimpleNamespace(**{name: call}), method=verb, path=path, payload=payload, hosts=("evil.example",))
    getattr(h, "do_" + verb)()
    assert json_response(h)[0] == 403
    call.assert_not_called()


def test_partial_supplement_unknown_counts_filled_and_second_round_uses_only_current_values(setup_followup):
    """可只補被問欄位的子集；不知道算已填。兩輪各成功一次rounds2，單案平均2/1=2.0。

    第一輪model=不知道，第二輪只補since=昨天；分類最後輸入不應夾入前輪的「不知道」。
    """
    bot, llm = setup_followup
    questions = []
    llm.classify = lambda text: questions.append(text) or Classification("troubleshooting")
    cid = create(bot, "濾網保養")
    bot.agent_ask(cid, ["model", "since"])
    bot.customer_supplement(cid, {"model": "不知道"})
    assert bot.agent_case(cid)["missing"] == ["purchase_date", "symptom", "since"]
    bot.agent_ask(cid, ["since"])
    bot.customer_supplement(cid, {"since": "昨天"})
    # 中途的 agent_case 沿用既有流程會再分類原問題；補充分流的輸入是含換行的那兩次。
    assert [q for q in questions if "\n" in q] == ["濾網保養\n不知道", "濾網保養\n昨天"]
    assert bot.agent_case(cid)["missing"] == ["purchase_date", "symptom"]
    assert bot.agent_efficiency() == efficiency(rounds=2, average=2.0)


@pytest.mark.parametrize("leak", LEAKS)
def test_supplement_response_also_scrubs_whole_customer_json(setup_followup, leak):
    """補充值允許內部文字存案件但顧客JSON不可外洩；升級後再問，欄位回顯仍清空。

    原則只清顧客值，不摧毀客服原資料；兩個回傳的完整JSON皆檢查，不只fields。
    """
    bot, _ = setup_followup
    cid = create(bot)
    bot.agent_ask(cid, ["model"])
    response = bot.customer_supplement(cid, {"model": leak})
    assert response == bot.customer_status(cid)
    assert leak not in json.dumps(response, ensure_ascii=False)
    bot.agent_ask(cid, ["model"])
    response = bot.customer_status(cid)
    assert leak not in json.dumps(response, ensure_ascii=False)
    assert response["fields"][0]["value"] == ""
    assert next(f["value"] for f in bot.agent_case(cid)["fields"] if f["key"] == "model") == leak


@pytest.mark.parametrize("detector", ["permission", "customer"])
def test_ask_rejects_either_shared_leak_detector(setup_followup, monkeypatch, detector):
    """規格的permission.leaked或customer_leaked為真任一即拒絕，沿用共用偵測器。

    以無機密普通備註觸發偵測器替身，確認沒有另寫一套字串規則而漏掉未來新增判斷。
    """
    from app import ac_service
    bot, _ = setup_followup
    cid = create(bot)
    before = snapshot(bot, cid)
    call = Mock(return_value=True)
    if detector == "permission":
        monkeypatch.setattr(ac_service.permission, "leaked", call)
    else:
        monkeypatch.setattr(ac_service, "customer_leaked", call)
    with pytest.raises(ValueError):
        bot.agent_ask(cid, ["model"], "一般備註")
    assert call.called
    assert snapshot(bot, cid) == before


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
def test_new_routes_wrong_http_method_404(verb, path, name, args, payload):
    """每個新路由僅指定HTTP方法有效，反向GET/POST應404且服務不被呼叫。"""
    call = Mock()
    wrong = "GET" if verb == "POST" else "POST"
    h = request(SimpleNamespace(**{name: call}), method=wrong, path=path, payload=payload)
    getattr(h, "do_" + wrong)()
    assert json_response(h)[0] == 404
    call.assert_not_called()


@pytest.mark.parametrize("path,payload", [
    ("/api/agent/cases/missing/ask", {"keys": ["model"]}),
    ("/api/customer/status", {"case_id": "missing"}),
    ("/api/customer/supplement", {"case_id": "missing", "values": {"model": "不知道"}}),
])
def test_post_missing_case_real_service_404(setup_followup, path, payload):
    """真服務不存在案件也須404；此案例配合成功路由測試，不能只靠未知路由假綠。"""
    bot, _ = setup_followup
    h = request(bot, path=path, payload=payload)
    h.do_POST()
    assert json_response(h) == (404, {"error": "找不到案件"})


@pytest.mark.parametrize("path,payload", [
    ("/api/agent/cases/{id}/ask", {"keys": []}),
    ("/api/agent/cases/{id}/ask", {"keys": ["model"], "note": None}),
    ("/api/customer/supplement", {"case_id": "{id}", "values": {"model": "x"}}),
])
def test_post_invalid_values_real_service_400_no_mutation(setup_followup, path, payload):
    """HTTP接到真服務驗證錯誤回400；空keys、非字串note、open補充皆不改案。"""
    bot, _ = setup_followup
    cid = create(bot)
    before = snapshot(bot, cid)
    body = {k: cid if v == "{id}" else v for k, v in payload.items()}
    h = request(bot, path=path.replace("{id}", cid), payload=body)
    h.do_POST()
    assert json_response(h)[0] == 400
    assert snapshot(bot, cid) == before
