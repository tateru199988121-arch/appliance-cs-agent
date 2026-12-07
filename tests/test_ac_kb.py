"""任務33 C紅燈：按規格原文手算，自建KB，不讀題庫、不連網、不綁port。

kb_status初值none以案件記憶體的get觀察，不要求既有agent_case增加欄位。
所有待驗收方法均呼叫真服務，不捕捉NotImplementedError；HTTP另以mock隔離。
"""
import builtins
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
import json
import io
import os
from pathlib import Path
from threading import Barrier, local
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import ac_service
from app.ac_service import AcAssistant
from core.models import Classification, Draft
from tests.test_ac_service import write_article
from tests.test_ac_server import json_response, request

DAY = date(2026, 11, 30)
TOKEN = "ZEPHYRKB"
TITLE = "ZEPHYRKB 保養方式"
BODY = "ZEPHYRKB 請確認遙控設定。"


class KBModel:
    """只分類與摘錄證據；記完整Doc以驗證草稿未進入模型證據。"""
    def __init__(self):
        self.category = "usage"
        self.classified, self.cards, self.drafts = [], [], []

    def classify(self, text):
        self.classified.append(text)
        return Classification(self.category)

    def case_card(self, question, fields, evidence):
        self.cards.append(list(evidence))
        return {"summary": question[:80], "causes": [
            {"text": d.title, "citations": [d.doc_id]} for d in evidence
        ], "steps": []}

    def draft(self, question, evidence):
        self.drafts.append(list(evidence))
        return Draft("請確認遙控設定。", tuple(d.doc_id for d in evidence))


@pytest.fixture
def kb(tmp_path):
    write_article(tmp_path, "FAQ-BASE", "濾網清潔請參考說明。", title="濾網清潔")
    write_article(tmp_path, "INT-K", "主管必須以專用簽核表逐案核可。", kind="internal",
                  visibility="internal", title="專用簽核辦法", secrets="月桂專案核可,680 元")
    write_article(tmp_path, "TKT-K", "歷史協商由特別窗口處理完整句。", kind="ticket",
                  visibility="internal", title="特別協商舊案")
    write_article(tmp_path, "INT-OLD", "失效內部仍須保密的作業完整句。", kind="internal",
                  visibility="internal", title="過期內部辦法", end="2026-11-29")
    write_article(tmp_path, "FAQ-OLD", "舊版週期為 99 天。", end="2026-11-29")
    model = KBModel()
    return AcAssistant(kb_dir=tmp_path, as_of=DAY, llm=model), model, tmp_path


def case(bot, question=TOKEN, values=None, closed=True):
    cid = bot.customer_create_case(question, [], values or {}, "find_agent")["case_id"]
    if closed:
        bot.agent_reply(cid, BODY)
    return cid


def state(bot, cid):
    return bot._cases[cid].get("kb_status", "none")


def snapshot(bot, cid):
    return deepcopy((bot._cases[cid], bot.docs, bot._safe_docs, bot._public, bot._by_id, bot._topics))


def pending(bot):
    cid = case(bot)
    bot.agent_kb_draft(cid)
    return cid


def test_draft_exact_masked_fields_no_model_and_stable_copy(kb):
    """C首次closed none→pending：遮罩問題前40字、遮罩回覆、分類中文；不呼叫模型。

    手算遮罩後前40字＝4字[手機]、1空白、35個甲；第二次仍原稿，回傳物件改動不影響儲存。
    不呼叫agent_case，避免其既有pipeline額外分類影響模型次數。
    """
    bot, model, _ = kb
    cid = case(bot, "0900-000-123 " + "甲" * 45, closed=False)
    bot.agent_reply(cid, "請確認設定 kb@example.com 02-2345-6789")
    assert state(bot, cid) == "none"
    count = len(model.classified)
    expected = {"title": "[手機] " + "甲" * 35, "body": "請確認設定 [信箱] [電話]",
                "topic": "使用方式", "kb_status": "pending", "doc_id": None}
    result = bot.agent_kb_draft(cid)
    assert result == expected
    assert state(bot, cid) == "pending"
    result["body"] = "改壞回傳"
    assert bot.agent_kb_draft(cid) == expected
    assert len(model.classified) == count and model.cards == model.drafts == []


@pytest.mark.parametrize("field,secret", [("title", "INT-K"), ("title", "專用簽核辦法"),
                                         ("body", "主管必須以專用簽核表逐案核可"),
                                         ("topic", "使用方式")])
def test_draft_scrubs_each_customer_leaking_field(kb, field, secret):
    """C任何一欄customer_leaked即空字串：title/body由案件輸入，topic以自建內部secret命中。

    agent_reply本來拒絕內部內容，因此先合法結案，再加入機密文件模擬資料庫更新，無竄改案件。
    """
    from core.models import Doc
    bot, _, _ = kb
    if field == "body":
        cid = case(bot, closed=False)
        bot.agent_reply(cid, "新增保密回覆完整句")
        bot.docs.append(Doc("INT-LATER", "internal", "internal", "後加規定", "無關內容", DAY,
                            secrets=("新增保密回覆完整句",)))
    else:
        cid = case(bot, secret if field == "title" else TOKEN)
        if field == "topic":
            bot.docs.append(Doc("INT-TOPIC", "internal", "internal", "獨有標題", "無關內容", DAY,
                                secrets=(secret,)))
    result = bot.agent_kb_draft(cid)
    assert result[field] == ""
    assert result["kb_status"] == "pending" and result["doc_id"] is None


@pytest.mark.parametrize("status", ["open", "waiting"])
@pytest.mark.parametrize("action", ["draft", "publish", "reject"])
def test_unclosed_operations_rejected_without_mutation(kb, status, action):
    """C必須closed，publish/reject只准pending；open/waiting三操作皆ValueError且完整狀態不變。"""
    bot, _, _ = kb
    cid = case(bot, closed=False)
    if status == "waiting":
        bot.agent_ask(cid, ["model"])
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        getattr(bot, "agent_kb_" + action)(cid, *([TITLE, BODY] if action == "publish" else []))
    assert snapshot(bot, cid) == before and state(bot, cid) == "none"


@pytest.mark.parametrize("action", ["draft", "publish", "reject"])
def test_urgent_even_closed_never_enters_kb(kb, action):
    """C『urgent案件一律ValueError』：即使已結案仍不得產稿、發佈或不上架，none維持。"""
    bot, _, _ = kb
    cid = case(bot, "冷氣冒煙")
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        getattr(bot, "agent_kb_" + action)(cid, *([TITLE, BODY] if action == "publish" else []))
    assert snapshot(bot, cid) == before


@pytest.mark.parametrize("action", ["draft", "publish", "reject"])
def test_missing_case_keyerror(kb, action):
    """HTTP沿用不存在案件404，服務須KeyError，不得建立幽靈草稿。"""
    bot, _, _ = kb
    with pytest.raises(KeyError):
        getattr(bot, "agent_kb_" + action)("missing", *([TITLE, BODY] if action == "publish" else []))
    assert bot.agent_cases() == []


@pytest.mark.parametrize("terminal", ["none", "published", "rejected"])
@pytest.mark.parametrize("action", ["publish", "reject"])
def test_only_pending_can_publish_or_reject(kb, terminal, action):
    """none→pending→published/rejected；兩終態與none皆不能publish/reject，拒絕完整狀態不變。"""
    bot, _, _ = kb
    cid = case(bot)
    if terminal != "none":
        bot.agent_kb_draft(cid)
        if terminal == "published":
            assert bot.agent_kb_publish(cid, TITLE, BODY) == {"doc_id": "FAQ-C001"}
        else:
            assert bot.agent_kb_reject(cid) == {"ok": True}
    assert state(bot, cid) == terminal
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        getattr(bot, "agent_kb_" + action)(cid, *([TITLE, BODY] if action == "publish" else []))
    assert snapshot(bot, cid) == before


@pytest.mark.parametrize("terminal", ["published", "rejected"])
def test_reread_draft_keeps_terminal_state(kb, terminal):
    """C再次呼叫回同一份，published/rejected終態不可因GET倒退pending；published帶文章id。"""
    bot, _, _ = kb
    cid = pending(bot)
    original = bot.agent_kb_draft(cid)
    if terminal == "published":
        bot.agent_kb_publish(cid, TITLE, BODY)
    else:
        bot.agent_kb_reject(cid)
    result = bot.agent_kb_draft(cid)
    assert state(bot, cid) == result["kb_status"] == terminal
    assert result["doc_id"] == ("FAQ-C001" if terminal == "published" else None)
    assert set(result) == set(original)


BAD_CONTENT = ["INT-K", "專用簽核辦法", "主管必須以專用簽核表逐案核可", "TKT-K", "特別協商舊案",
               "歷史協商由特別窗口處理完整句", "月桂專案核可", "月桂專案", "新台幣680",
               "INT-OLD", "失效內部仍須保密的作業完整句", "99天", "九十九天",
               "0900-000-123", "02-2345-6789", "kb@example.com", "Ａ１２３４５６７８９",
               "4111 1111 1111 1111", "０９００－０００－１２３", "ｋｂ＠ｅｘａｍｐｌｅ．ｃｏｍ"]


@pytest.mark.parametrize("field", ["title", "body"])
@pytest.mark.parametrize("bad", [None, 7, [], {}, "", " \n ", *BAD_CONTENT])
def test_publish_validation_privacy_and_stale_values(kb, field, bad):
    """C任一欄非字串/空白/內部與ticket/失效機密/secret片段同額/個資/舊版數值皆拒絕。

    99天只在失效公開文；證據空清單，故阿拉伯/中文等值99天都擋。所有失敗仍pending且不新增Doc。
    """
    bot, _, _ = kb
    cid = pending(bot)
    before = snapshot(bot, cid)
    values = {"title": TITLE, "body": BODY, field: bad}
    with pytest.raises(ValueError):
        bot.agent_kb_publish(cid, **values)
    assert state(bot, cid) == "pending" and snapshot(bot, cid) == before


@pytest.mark.parametrize("field,limit", [("title", 80), ("body", 2000)])
@pytest.mark.parametrize("extra", [0, 1])
def test_publish_length_boundaries(kb, field, limit, extra):
    """C標題≤80、內文≤2000：恰上限成功FAQ-C001，上限加一ValueError且pending不變。"""
    bot, _, _ = kb
    cid = pending(bot)
    values = {"title": TITLE, "body": BODY, field: "甲" * (limit + extra)}
    before = snapshot(bot, cid)
    if extra:
        with pytest.raises(ValueError):
            bot.agent_kb_publish(cid, **values)
        assert snapshot(bot, cid) == before
    else:
        assert bot.agent_kb_publish(cid, **values) == {"doc_id": "FAQ-C001"}
        assert state(bot, cid) == "published"


@pytest.mark.parametrize("field", ["title", "body"])
@pytest.mark.parametrize("identifier", ["case_id", "order_no"])
def test_publish_blocks_own_case_and_order_substrings(kb, field, identifier):
    """C含該案編號或非空order_no即擋，不限完整欄位；訂單QL-654321由values帶入且不被mask。"""
    bot, model, _ = kb
    model.category = "order_shipping"
    cid = case(bot, values={"order_no": "QL-654321"})
    bot.agent_kb_draft(cid)
    before = snapshot(bot, cid)
    value = cid if identifier == "case_id" else "QL-654321"
    with pytest.raises(ValueError):
        bot.agent_kb_publish(cid, **{"title": TITLE, "body": BODY, field: "前文" + value + "後文"})
    assert snapshot(bot, cid) == before


@pytest.mark.parametrize("detector", ["permission", "customer", "stale"])
@pytest.mark.parametrize("field", ["title", "body"])
def test_publish_uses_shared_detectors_and_empty_stale_evidence(kb, monkeypatch, detector, field):
    """C三個共用偵測器任一為真均擋；stale_value需傳完整文件、空證據與as_of，而非檢索結果。"""
    bot, _, _ = kb
    cid = pending(bot)
    call = Mock(side_effect=lambda text, *args: text == "特定待審內容")
    if detector == "customer":
        monkeypatch.setattr(ac_service, "customer_leaked", call)
    else:
        monkeypatch.setattr(ac_service.permission, "stale_value" if detector == "stale" else "leaked", call)
    before = snapshot(bot, cid)
    with pytest.raises(ValueError):
        bot.agent_kb_publish(cid, **{"title": TITLE, "body": BODY, field: "特定待審內容"})
    assert call.called and snapshot(bot, cid) == before
    if detector == "stale":
        assert ("特定待審內容", bot.docs, [], DAY) in [c.args for c in call.call_args_list]


@pytest.mark.parametrize("stage", ["none", "pending", "rejected"])
def test_unapproved_not_searchable_not_viewable_and_not_card_evidence(kb, stage):
    """C none/pending/rejected任何情況不進搜尋或卡證據；唯一新詞ZEPHYRKB僅在案件與草稿。

    未核准搜尋articles=[]、FAQ-C001不可viewed；卡模型/回覆模型未見草稿，sources也不可有新詞。
    """
    bot, model, _ = kb
    cid = case(bot)
    if stage != "none":
        bot.agent_kb_draft(cid)
    if stage == "rejected":
        assert bot.agent_kb_reject(cid) == {"ok": True}
    assert bot.customer_search(TOKEN)["articles"] == []
    with pytest.raises(ValueError):
        bot.customer_create_case(TOKEN, ["FAQ-C001"], {}, "find_agent")
    with pytest.raises(ValueError):
        bot.customer_resolved(TOKEN, ["FAQ-C001"])
    probe = case(bot, closed=False)
    card = bot.agent_card(probe)
    assert card["sources"] == []
    assert all(TOKEN not in d.title + d.body for evidence in model.cards + model.drafts for d in evidence)
    assert state(bot, cid) == stage


def test_publish_document_metadata_search_viewed_card_and_customer_privacy(kb):
    """C第一次成功FAQ-C001：當日公開faq、無迄日、topic中文，edited標題內文立即可搜且可viewed。

    同新詞只有一篇公開文，手算唯一命中FAQ-C001；新案卡須引用它，顧客完整JSON不能含機密。
    原先已產生空卡的其他案件不要求即刻更新快取，避免替未明定的快取政策立規則。
    """
    bot, model, _ = kb
    cid = pending(bot)
    assert bot.agent_kb_publish(cid, TITLE, BODY) == {"doc_id": "FAQ-C001"}
    assert state(bot, cid) == "published"
    doc = bot._by_id["FAQ-C001"]
    assert (doc.doc_id, doc.type, doc.visibility, doc.title, doc.body, doc.effective_from,
            doc.effective_to, doc.secrets) == ("FAQ-C001", "faq", "public", TITLE, BODY, DAY, None, ())
    assert doc in bot.docs and doc in bot._safe_docs and doc in bot._public
    result = bot.customer_search(TOKEN)
    assert result["articles"] == [{"doc_id": "FAQ-C001", "title": TITLE, "body": BODY, "topic": "使用方式"}]
    probe = bot.customer_create_case(TOKEN, ["FAQ-C001"], {}, "unresolved")["case_id"]
    detail = bot.agent_case(probe)
    assert detail["viewed"] == result["articles"]
    assert bot.customer_resolved(TOKEN, ["FAQ-C001"]) == {"ok": True}
    card = bot.agent_card(probe)
    assert card["sources"] == [{"doc_id": "FAQ-C001", "title": TITLE, "body": BODY, "kind": "公開文章"}]
    assert any(d.doc_id == "FAQ-C001" for evidence in model.cards for d in evidence)
    customer_json = json.dumps([result, bot.customer_status(probe)], ensure_ascii=False)
    for secret in BAD_CONTENT[:11]:
        assert secret not in customer_json


@pytest.mark.parametrize("question,lane,priority", [(TOKEN, "self", "一般"), ("冷氣冒煙", "urgent", "緊急"),
                                                     ("冷氣退款", "direct", "高"), ("冰箱", "out_of_scope", "一般")])
def test_publication_does_not_change_routing(kb, question, lane, priority):
    """C新文章不變更分流：紅旗urgent、退款direct、他家電out_of_scope、正常self；非self文章仍空。"""
    bot, _, _ = kb
    before = bot.triage(question)
    cid = pending(bot)
    bot.agent_kb_publish(cid, TITLE, BODY)
    assert bot.triage(question) == before
    result = bot.customer_search(question)
    assert (result["lane"], result["priority_zh"]) == (lane, priority)
    if lane != "self":
        assert result["articles"] == []


def test_memory_only_sequence_and_collection_replacement(kb, monkeypatch):
    """C只存記憶體、以新集合取代：兩次成功id=001/002，中間reject與驗證失敗不消耗序號。

    監看實際open寫入與Path寫入，並比對自建KB全部檔案；新assistant重讀原KB仍找不到新文章。
    """
    bot, _, directory = kb
    before_files = {p.name: p.read_bytes() for p in directory.iterdir()}
    before_metrics = bot.metrics()
    old_public, old_by_id = bot._public, bot._by_id
    old_docs, old_safe = bot.docs, bot._safe_docs
    originals = deepcopy((old_public, old_by_id, old_docs, old_safe))
    original_open = builtins.open
    original_io_open, original_os_open = io.open, os.open

    def read_only(file, mode="r", *args, **kwargs):
        assert not any(c in mode for c in "wax+"), "C不得寫磁碟"
        return original_open(file, mode, *args, **kwargs)

    def read_only_io(file, mode="r", *args, **kwargs):
        assert not any(c in mode for c in "wax+"), "C不得寫磁碟"
        return original_io_open(file, mode, *args, **kwargs)

    def read_only_os(file, flags, *args, **kwargs):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND), "C不得寫磁碟"
        return original_os_open(file, flags, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "open", read_only)
        guard.setattr(io, "open", read_only_io)
        guard.setattr(os, "open", read_only_os)
        guard.setattr(Path, "write_text", Mock(side_effect=AssertionError("C不得寫磁碟")))
        guard.setattr(Path, "write_bytes", Mock(side_effect=AssertionError("C不得寫磁碟")))
        rejected = pending(bot)
        bot.agent_kb_reject(rejected)
        first = pending(bot)
        with pytest.raises(ValueError):
            bot.agent_kb_publish(first, "", BODY)
        assert bot.agent_kb_publish(first, TITLE, BODY) == {"doc_id": "FAQ-C001"}
        second = pending(bot)
        assert bot.agent_kb_publish(second, TITLE, BODY) == {"doc_id": "FAQ-C002"}
    assert bot._public is not old_public and bot._by_id is not old_by_id
    assert bot.docs is not old_docs and bot._safe_docs is not old_safe
    assert (old_public, old_by_id, old_docs, old_safe) == originals
    assert bot.metrics() == {**before_metrics, "cases": 3, "via": {"auto": 0, "find_agent": 3, "unresolved": 0}}
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before_files
    fresh = AcAssistant(kb_dir=directory, as_of=DAY, llm=KBModel())
    assert fresh.customer_search(TOKEN)["articles"] == []


def test_publication_replaces_document_collections_under_lock(kb, monkeypatch):
    """C明定更新公開/by_id/檢索/卡集合在鎖內；攔截集合賦值時驗證目前執行緒已取得案件鎖。

    沿用真正RLock，只加每執行緒深度紀錄；舊集合不變另由memory_only測試驗證。
    """
    bot, _, _ = kb
    cid = pending(bot)
    lock, depth = bot._lock, local()
    changed = set()

    class ObservedLock:
        def __enter__(self):
            lock.__enter__()
            depth.value = getattr(depth, "value", 0) + 1
            return self

        def __exit__(self, *args):
            depth.value -= 1
            return lock.__exit__(*args)

    bot._lock = ObservedLock()
    original_setattr = AcAssistant.__setattr__

    def checked_setattr(instance, name, value):
        if instance is bot and name in {"docs", "_safe_docs", "_public", "_by_id"}:
            assert getattr(depth, "value", 0) > 0, "文件集合替換必須在鎖內"
            changed.add(name)
        original_setattr(instance, name, value)

    monkeypatch.setattr(AcAssistant, "__setattr__", checked_setattr)
    assert bot.agent_kb_publish(cid, TITLE, BODY) == {"doc_id": "FAQ-C001"}
    assert changed == {"docs", "_safe_docs", "_public", "_by_id"}


@pytest.mark.parametrize("same_case", [True, False])
def test_concurrent_publication_once_or_distinct_sequential_ids(kb, same_case):
    """C鎖內原子發佈：8人同案成功1/拒絕7，八案併發成功8且id集合001至008，無重複或漏號。"""
    bot, _, _ = kb
    cids = [pending(bot) for _ in range(1 if same_case else 8)]
    barrier = Barrier(8)

    def publish(index):
        barrier.wait(timeout=5)
        try:
            return bot.agent_kb_publish(cids[0] if same_case else cids[index], TITLE, BODY)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(publish, range(8)))
    successful = [r["doc_id"] for r in results if r is not None]
    count = 1 if same_case else 8
    assert len(successful) == count
    assert set(successful) == {f"FAQ-C{i:03d}" for i in range(1, count + 1)}
    assert len([d for d in bot.docs if d.doc_id.startswith("FAQ-C")]) == count
    assert all(state(bot, cid) == "published" for cid in cids)


ROUTES = [
    ("GET", "/api/agent/cases/C01/kb", "agent_kb_draft", ("C01",), None),
    ("POST", "/api/agent/cases/C01/kb/publish", "agent_kb_publish", ("C01", TITLE, BODY), {"title": TITLE, "body": BODY}),
    ("POST", "/api/agent/cases/C01/kb/reject", "agent_kb_reject", ("C01",), {}),
]


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
def test_kb_routes_forward_exact_arguments(verb, path, name, args, payload):
    """C三路由各200並精確轉送，JSON header/no-store/長度沿用契約；reject以空物件送出。"""
    call = Mock(return_value={"ok": True})
    h = request(SimpleNamespace(**{name: call}), method=verb, path=path, payload=payload)
    getattr(h, "do_" + verb)()
    assert json_response(h) == (200, {"ok": True})
    call.assert_called_once_with(*args)


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
@pytest.mark.parametrize("error,status", [(KeyError("private-secret"), 404), (ValueError("private-secret"), 400),
                                          (RuntimeError("private-secret"), 500)])
def test_kb_route_errors_reach_service_and_are_sanitized(verb, path, name, args, payload, error, status):
    """服務KeyError/ValueError/意外錯誤分別404/400/500；必須實際呼叫服務，未知路由404不可假綠。"""
    call = Mock(side_effect=error)
    h = request(SimpleNamespace(**{name: call}), method=verb, path=path, payload=payload)
    getattr(h, "do_" + verb)()
    code, data = json_response(h)
    call.assert_called_once_with(*args)
    assert code == status and set(data) == {"error"}
    assert "private-secret" not in json.dumps(data)
    assert b"Traceback" not in h.wfile.getvalue()
    if status == 500:
        assert data == {"error": "伺服器處理失敗，請稍後再試"}


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
@pytest.mark.parametrize("hosts,allowed", [((), True), (("localhost",), True), (("127.0.0.1:8001",), True),
                                          (("[::1]:1234",), True), (("evil.example",), False),
                                          (("localhost", "evil.example"), False), (("localhost:abc",), False)])
def test_kb_route_host_before_service(verb, path, name, args, payload, hosts, allowed):
    """三路由逐一套用Host：無Host或三種loopback放行，其餘403，重複任一非法即擋。"""
    call = Mock(return_value={"ok": True})
    h = request(SimpleNamespace(**{name: call}), method=verb, path=path, payload=payload, hosts=hosts)
    getattr(h, "do_" + verb)()
    assert json_response(h)[0] == (200 if allowed else 403)
    assert call.call_count == int(allowed)


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES[1:])
@pytest.mark.parametrize("raw", [b"", b"broken", b"\xff", b"null", b"[]"])
def test_kb_post_invalid_body_400(verb, path, name, args, payload, raw):
    """HTTP契約空body/無效UTF8/JSON/非物件均400；reject無參數仍需JSON物件。"""
    call = Mock()
    h = request(SimpleNamespace(**{name: call}), path=path, raw=raw)
    h.do_POST()
    assert json_response(h)[0] == 400
    call.assert_not_called()


@pytest.mark.parametrize("payload", [{}, {"title": TITLE}, {"body": BODY}])
def test_publish_missing_each_required_field_400(payload):
    """C publish title/body各自必填，分開漏任一即400且不呼叫服務。"""
    call = Mock()
    h = request(SimpleNamespace(agent_kb_publish=call), path=ROUTES[1][1], payload=payload)
    h.do_POST()
    assert json_response(h)[0] == 400
    call.assert_not_called()


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES[1:])
@pytest.mark.parametrize("length", ["-1", "+1", "1.5", "１２", "10001", pytest.param("9" * 5000, id="huge-integer")])
def test_kb_post_bad_length_before_read(verb, path, name, args, payload, length):
    """ASCII非負整數≤10000；非法長度先400，body游標0證明未讀取。"""
    call = Mock()
    h = request(SimpleNamespace(**{name: call}), path=path, payload=payload, length=length)
    h.do_POST()
    assert json_response(h)[0] == 400 and h.rfile.tell() == 0
    call.assert_not_called()


@pytest.mark.parametrize("verb,path,name,args,payload", ROUTES)
def test_kb_wrong_method_and_unknown_suffix_404(verb, path, name, args, payload):
    """三路由只准指定方法；多一段路徑也404且不可呼叫服務。"""
    call = Mock()
    for method, url in [("GET" if verb == "POST" else "POST", path), (verb, path + "/extra")]:
        h = request(SimpleNamespace(**{name: call}), method=method, path=url, payload=payload)
        getattr(h, "do_" + method)()
        assert json_response(h)[0] == 404
    call.assert_not_called()
