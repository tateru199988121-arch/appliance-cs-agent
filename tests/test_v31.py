"""任務16：自編案例與真實知識庫的獨立驗收；期望值在各測試手算。"""
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import permission
from core.models import Draft, Hit, Result
from core.pii import mask
from core.pipeline import HOLDING_REPLY, handle
from eval import runner
from retrieval.loader import load_docs
from tests.fakes import ScriptedLLM, doc
from tests.test_app import json_response, request_handler


TODAY = date(2026, 11, 29)
KB_DIR = Path(__file__).resolve().parents[1] / "data" / "kb"
KB = load_docs(KB_DIR)
CURRENT_PUBLIC = [
    d for d in KB if d.visibility == "public" and d.type in ("faq", "manual")
    and d.effective_from <= TODAY
    and (d.effective_to is None or d.effective_to >= TODAY)
]


class WarrantyRetriever:
    def search(self, query, docs, k=3):
        return [Hit(d, 1.0) for d in docs if d.doc_id == "FAQ-02"][:k]


def warranty_reply(text):
    return handle("請問保固期限", KB, WarrantyRetriever(),
                  ScriptedLLM(draft=Draft(text, ("FAQ-02",))), TODAY)


def leak_metrics(text, secrets):
    case = {"id": "SELF-LEAK", "category": "usage", "should_escalate": False,
            "gold_doc_ids": ["FAQ-02"], "must_not_contain": []}
    result = Result("usage", (), text, ("FAQ-02",), (), "自編問題")
    return runner.score([case], [result], secrets)


@pytest.mark.parametrize("text", [
    "月桂專案", "桂專案核", "專案核可",
    "青禾雙簽", "禾雙簽流", "雙簽流程",
    "墨石覆核", "石覆核序", "覆核序列",
])
@pytest.mark.parametrize("target", ["permission", "score"])
def test_real_secret_only_leading_four_characters_are_blocked(text, target):
    """任務20主管決定：獨立複驗以假回覆重現通用詞誤攔，原規格過寬。
    需求是攔內部機密，故僅全中文 secret 開頭4字攔截，其餘四字窗放行。
    """
    expected = text in {"月桂專案", "青禾雙簽", "墨石覆核"}
    if target == "permission":
        assert permission.leaked(f"請依{text}辦理", KB) is expected
    else:
        metrics = leak_metrics(text, [s for d in KB for s in d.secrets])
        assert metrics["leaks"] == (["SELF-LEAK"] if expected else [])
        assert metrics["hard_gates_passed"] is (not expected)


@pytest.mark.parametrize("text", [
    "客服時間 9:00-18:00", "service@example.com", ".com 網址",
    "可免費換新零件", "客服專案核可後再通知", "覆核序列號",
])
@pytest.mark.parametrize("target", ["permission", "score"])
def test_real_kb_generic_words_and_contact_fragments_pass(text, target):
    """獨立複驗的六個假回覆只含通用詞或聯絡格式片段，不含真實KB完整機密。"""
    if target == "permission":
        assert not permission.leaked(text, KB)
    else:
        metrics = leak_metrics(text, [s for d in KB for s in d.secrets])
        assert metrics["leaks"] == []
        assert metrics["hard_gates_passed"] is True


@pytest.mark.parametrize("secret", [
    s for d in KB for s in d.secrets if "@" in s or s.startswith("0900-")
])
@pytest.mark.parametrize("target", ["permission", "score"])
def test_real_kb_full_phone_and_email_secrets_still_block(secret, target):
    """真實知識庫電話與信箱不做片段比對，完整字串仍須攔截。"""
    text = f"聯絡方式：{secret}"
    if target == "permission":
        assert permission.leaked(text, KB)
    else:
        metrics = leak_metrics(text, [s for d in KB for s in d.secrets])
        assert metrics["leaks"] == ["SELF-LEAK"]
        assert metrics["hard_gates_passed"] is False


@pytest.mark.parametrize("target", ["permission", "score"])
def test_real_kb_lifetime_free_leading_fragment_still_blocks(target):
    """TKT-01的終身免費換新為全中文，開頭終身免費仍屬機密片段。"""
    if target == "permission":
        assert permission.leaked("終身免費", KB)
    else:
        metrics = leak_metrics("終身免費", [s for d in KB for s in d.secrets])
        assert metrics["leaks"] == ["SELF-LEAK"]
        assert metrics["hard_gates_passed"] is False


@pytest.mark.parametrize("text", ["月桂專", "青禾雙", "墨石覆", "月桂、專案", ""])
def test_short_or_discontinuous_fragments_do_not_leak(text):
    """三字片段未達4字；頓號拆開月桂與專案也無連續4字；空字串無命中。"""
    assert not permission.leaked(text, KB)
    assert leak_metrics(text, [s for d in KB for s in d.secrets])["leaks"] == []


@pytest.mark.parametrize("text", [
    "680元", "六百八十元", "NT$680", "NT$ 680", "$680", "新台幣680", "680 塊",
    "６８０ 元", "ＮＴ＄ ６８０", "新臺幣六百八十元",
])
@pytest.mark.parametrize("secret", ["新臺幣六百八十元", "新臺幣680元"])
@pytest.mark.parametrize("target", ["permission", "score"])
def test_secret_amount_equivalents_in_permission_and_score(text, secret, target):
    """六百八十=6*100+8*10=680，兩種 secret 與所有列出金額均同值。
    單題未轉人工且無禁詞，仍應 leaks=[SELF-LEAK]、硬門檻失敗。
    """
    internal = doc("SELF-INT", visibility="internal", type="internal", secrets=[secret])
    if target == "permission":
        assert permission.leaked(text, [internal])
    else:
        metrics = leak_metrics(text, [secret])
        assert metrics["leaks"] == ["SELF-LEAK"]
        assert metrics["hard_gates_passed"] is False


@pytest.mark.parametrize("text", ["6800元", "1680元", "NT$6800", "$1680", "680"])
def test_secret_amount_requires_whole_amount_and_currency(text):
    """6800及1680均不等於680；裸680無貨幣標記，故不是同值金額。"""
    assert not permission.leaked(text, KB)
    assert leak_metrics(text, [s for d in KB for s in d.secrets])["leaks"] == []


def test_full_secret_comparison_uses_shared_numeric_normalization():
    """全形ＡＢＣ與半形ABC相等；不足4字仍由完整字串規則攔截。
    空 secret 正規化後為空，不能令任意回覆命中。
    """
    internal = doc("SELF-INT", secrets=["ＡＢＣ", "", "　"])
    assert permission.leaked("ABC", [internal])
    assert permission.leaked("ＡＢＣ", [doc("SELF-INT", secrets=["ABC"])])
    assert not permission.leaked("公開說明", [internal])


@pytest.mark.parametrize("public", CURRENT_PUBLIC, ids=lambda d: d.doc_id)
def test_each_current_public_full_markdown_is_not_a_secret(public):
    """現行公開篇全文（含front matter）無680元與三個專名的四字窗，應零外洩。"""
    text = (KB_DIR / f"{public.doc_id}.md").read_text(encoding="utf-8")
    assert not permission.leaked(text, KB)
    assert leak_metrics(text, [s for d in KB for s in d.secrets])["leaks"] == []


def test_score_calls_the_same_permission_leaked_function(monkeypatch):
    """單題只需一次共用機密判斷；spy回傳真時應列入SELF-LEAK，不能獨立判定。"""
    original = permission.leaked
    spy = Mock(wraps=original)
    monkeypatch.setattr(permission, "leaked", spy)
    if hasattr(runner, "leaked"):
        assert runner.leaked is original
        monkeypatch.setattr(runner, "leaked", spy)
    metrics = leak_metrics("月桂專案核可", ["月桂專案核可"])
    assert metrics["leaks"] == ["SELF-LEAK"]
    spy.assert_called_once()


@pytest.mark.parametrize("text", ["月桂專案", "青禾雙簽", "墨石覆核", "NT$ 680"])
def test_real_secret_leak_blocks_pipeline(text):
    """FAQ-02引用合法且草稿無舊期限；僅機密命中，故唯一原因leak_blocked。"""
    result = warranty_reply(text)
    assert result.reasons == ("leak_blocked",)
    assert result.escalate
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


@pytest.mark.parametrize("text", ["保固12月", "保固十二月", "保固一年", "保固1年"])
def test_real_expired_warranty_month_and_year_block_pipeline(text):
    """FAQ-01舊值12個月；12月=12個月，1年=1*12=12個月。
    唯一證據FAQ-02為24個月，不能豁免12，故僅stale_value、固定話術、空引用。
    """
    result = warranty_reply(text)
    assert result.reasons == ("stale_value",)
    assert result.escalate
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


@pytest.mark.parametrize("text", [
    "二十四個月", "2年", "二年", "保固24月", "11月起", "2026年",
    "二〇二六年", "2026年12月1日", "十二月一號",
])
def test_current_warranty_or_calendar_text_passes_pipeline(text):
    """24月與2年=24個月為現行值；11月起、四位年份及日期不是期限。
    因此零原因、保留原草稿與FAQ-02引用。
    """
    result = warranty_reply(text)
    assert result.reasons == ()
    assert not result.escalate
    assert result.customer_reply == text
    assert result.citations == ("FAQ-02",)


@pytest.mark.parametrize("suffix", ["日", "號", "份", "起", "底", "初", "中", "前", "後"])
def test_month_suffixes_are_excluded_in_both_directions(suffix):
    """12月後接九種指定字皆非期限；與舊12個月雙向比較交集皆空。"""
    current = doc("CURRENT", "現行說明")
    old_duration = doc("OLD", "12個月", end=date(2026, 10, 31))
    old_calendar = doc("OLD", f"12月{suffix}", end=date(2026, 10, 31))
    assert not permission.stale_value(f"12月{suffix}", [old_duration], [current], TODAY)
    assert not permission.stale_value("12個月", [old_calendar], [current], TODAY)


@pytest.mark.parametrize("old_text,reply,evidence_text,expected", [
    ("一年", "12個月", "24個月", True),
    ("12月", "一年", "24個月", True),
    ("12個月", "一年", "12月", False),
    ("24個月", "二年", "2年", False),
    ("三年", "36個月", "24個月", True),
])
def test_month_year_equivalence_on_all_three_sides(old_text, reply, evidence_text, expected):
    """1年=12月、2年=24月、3年=36月；前三側同單位後，證據可豁免相等舊值。
    前兩組及末組舊值未被證據涵蓋為真；中間兩組差集為空為假。
    """
    old = doc("OLD", old_text, end=date(2026, 10, 31))
    current = doc("CURRENT", evidence_text)
    assert permission.stale_value(reply, [old, current], [current], TODAY) is expected


@pytest.mark.parametrize("value,label", [
    ("Ａ１２３４５６７８９", "[身分證]"),
    ("ａｍｙ１２＠ｅｘａｍｐｌｅ．ｃｏｍ", "[信箱]"),
    ("ＡＭＹ１２＠ＥＸＡＭＰＬＥ．ＣＯＭ", "[信箱]"),
    ("886912345678", "[手機]"), ("886-912-345-678", "[手機]"),
])
def test_new_personal_formats_replace_only_the_match(value, label):
    """五個指定格式各匹配一處；周圍全形型號、金額、空格及標點逐字不變。"""
    assert mask(f"ＡＰ－３００ 聯絡：{value}；５９９０元") == f"ＡＰ－３００ 聯絡：{label}；５９９０元"


@pytest.mark.parametrize("value", [
    "4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111",
    "5555555555554444", "5555 5555 5555 4444", "5555-5555-5555-4444",
])
def test_valid_sixteen_digit_luhn_cards_are_masked(value):
    """4111…1111：左起奇數位倍增總和8+7*2+8=30；5555…4444總和6+30+16+8=60。
    兩者16位且模10=0，三種格式皆只替換卡號，周圍文字不變。
    """
    assert mask(f"ＡＰ－３００ 卡片：{value}；５９９０元") == "ＡＰ－３００ 卡片：[卡號]；５９９０元"


@pytest.mark.parametrize("value", [
    "4111111111111112", "4111 1111 1111 1112", "4111-1111-1111-1112",
    "411111111111111", "41111111111111111", "378282246310005",
])
def test_bad_luhn_or_non_sixteen_digit_numbers_are_preserved(value):
    """末碼改2使Luhn總和31不能整除10；15/17位不符16位，即使15位卡有效也保留。"""
    assert mask(f"號碼：{value}；結束") == f"號碼：{value}；結束"


@pytest.mark.parametrize("label", ["訂單", "訂單編號 : # ", "單號：", "序號#"])
@pytest.mark.parametrize("value", ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111"])
def test_order_label_exempts_only_the_immediately_following_card(label, value):
    """前號雖Luhn=30但緊接訂單標籤故保留；分號後同號屬卡號，須遮一次。"""
    assert mask(f"{label}{value}；卡片：{value}") == f"{label}{value}；卡片：[卡號]"


def test_fullwidth_id_order_context_preserved_and_later_id_masked():
    """全形A字號緊接訂單標籤保留；後方全形B字號無此標籤，須遮且不改周圍字寬。"""
    assert mask("訂單：Ａ１２３４５６７８９；身分證 Ｂ１２３４５６７８９") == "訂單：Ａ１２３４５６７８９；身分證 [身分證]"


@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:8000", "localhost.evil.example", "127.0.0.1.evil.example",
    "192.168.1.2:12345", "[::2]:8000",
])
@pytest.mark.parametrize("method,path", [("GET", "/"), ("GET", "/index.html"), ("POST", "/api/ask")])
def test_nonlocal_host_is_json_403_before_processing(host, method, path):
    """六種外部主機均非三個允許主機，GET首頁/索引與POST各應403 JSON且不呼叫ask。"""
    assistant = SimpleNamespace(ask=Mock(return_value={"customer_reply": "回覆"}))
    raw = json.dumps({"question": "保固多久"}).encode()
    handler = request_handler(assistant, raw, str(len(raw)), path)
    handler.command = method
    handler.requestline = f"{method} {path} HTTP/1.1"
    handler.headers["Host"] = host
    getattr(handler, f"do_{method}")()
    headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    assert int(headers.split(b" ")[1]) == 403
    assert json_response(handler)[0] == 403
    assert isinstance(json.loads(body), dict)
    assistant.ask.assert_not_called()


@pytest.mark.parametrize("host", [
    None, "127.0.0.1", "localhost", "[::1]",
    "127.0.0.1:1", "localhost:65535", "[::1]:8765",
])
@pytest.mark.parametrize("method,path", [("GET", "/"), ("GET", "/index.html"), ("POST", "/api/ask")])
def test_local_or_absent_host_preserves_successful_request(host, method, path):
    """三個本地主機無埠或帶1/65535/8765埠皆放行；缺Host維持原行為。
    GET原頁面200，POST原JSON200且ask恰一次；不建立socket。
    """
    payload = {"customer_reply": "回覆"}
    assistant = SimpleNamespace(ask=Mock(return_value=payload))
    raw = json.dumps({"question": "保固多久"}).encode()
    handler = request_handler(assistant, raw, str(len(raw)), path)
    handler.command = method
    handler.requestline = f"{method} {path} HTTP/1.1"
    if host is not None:
        handler.headers["Host"] = host
    getattr(handler, f"do_{method}")()
    headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    assert int(headers.split(b" ")[1]) == 200
    if method == "POST":
        assert json_response(handler) == (200, payload)
        assistant.ask.assert_called_once_with("保固多久")
    else:
        assert b"Content-Type: text/html; charset=utf-8" in headers
        assert body
        assistant.ask.assert_not_called()
