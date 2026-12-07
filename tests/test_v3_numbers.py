"""任務 13a：中文數字比對契約；只用真實知識庫與自編評測案例。"""
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from core.models import Draft, Hit, Result
from core.permission import stale_value
from core.pipeline import HOLDING_REPLY, handle
from eval.runner import score
from retrieval.loader import load_docs
from tests.fakes import ScriptedLLM, doc

TODAY = date(2026, 11, 29)
EXPIRED = date(2026, 10, 31)


@pytest.fixture(scope="module")
def kb():
    return load_docs(Path(__file__).resolve().parents[1] / "data" / "kb")


class SelectedRetriever:
    def __init__(self, doc_id):
        self.doc_id = doc_id

    def search(self, query, docs, k=3):
        return [Hit(d, 1.0) for d in docs if d.doc_id == self.doc_id][:k]


def expired_value(old_text, draft_text, evidence_text="現行說明", field="body"):
    current = doc("CURRENT", evidence_text)
    old = replace(doc("OLD", end=EXPIRED), **{field: old_text})
    return stale_value(draft_text, [current, old], [current], TODAY)


def fact_metrics(required, reply):
    case = {"id": "SELF-NUMBER", "category": "usage", "should_escalate": False,
            "gold_doc_ids": ["CURRENT"], "must_contain": list(required)}
    result = Result("usage", (), reply, ("CURRENT",), (), "自編操作問題")
    return score([case], [result], [])


@pytest.mark.parametrize("doc_id,text", [
    ("FAQ-02", "保固期限為12個月。"),
    ("FAQ-02", "保固期限為十二個月。"),
    ("FAQ-03", "申請期限為14天。"),
    ("FAQ-03", "申請期限為十四個日曆日。"),
])
def test_real_kb_expired_values_block_entire_pipeline(kb, doc_id, text):
    """2026-11-29：FAQ-01 的12個月、FAQ-05 的14日均已於10-31失效。
    本次只取現行 FAQ-02（24個月）或 FAQ-03（7日），無舊值可豁免；
    四個草稿都須僅 stale_value、固定話術、空引用，不能因引用現行篇就放行。
    """
    llm = ScriptedLLM(draft=Draft(text, (doc_id,)))
    result = handle("請說明目前期限", kb, SelectedRetriever(doc_id), llm, TODAY)
    assert llm.drafted == [("請說明目前期限", [doc_id])]
    assert result.reasons == ("stale_value",)
    assert result.escalate
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


@pytest.mark.parametrize("doc_id,text", [
    ("FAQ-02", "二十四個月"), ("FAQ-02", "24個月"),
    ("FAQ-03", "七個日曆日"), ("FAQ-03", "7天"),
    ("FAQ-04", "三個工作日"), ("FAQ-04", "3工作日"),
    ("MAN-01", "五秒"), ("MAN-01", "5秒"),
    ("MAN-04", "十二毫米"), ("MAN-04", "12毫米"),
])
def test_real_kb_current_values_pass_entire_pipeline(kb, doc_id, text):
    """現行文件分別載24個月、7日、3工作日、5秒、12毫米；中阿寫法同值。
    各草稿引用對應且唯一的本次證據，預期零原因、原草稿與原引用皆保留。
    """
    llm = ScriptedLLM(draft=Draft(text, (doc_id,)))
    result = handle("請說明操作規定", kb, SelectedRetriever(doc_id), llm, TODAY)
    assert llm.drafted == [("請說明操作規定", [doc_id])]
    assert not result.escalate
    assert result.reasons == ()
    assert result.customer_reply == text
    assert result.citations == (doc_id,)


def test_real_workday_evidence_cannot_whitelist_expired_calendar_days(kb):
    """自編失效篇載3天，唯一證據是真實 FAQ-04 的三個工作日。
    3日與3工作日單位不同，舊值差集仍含3日，草稿3天須 stale_value。
    """
    docs = kb + [doc("OLD-CALENDAR", "期限3天", end=EXPIRED)]
    result = handle("請說明出貨時程", docs, SelectedRetriever("FAQ-04"),
                    ScriptedLLM(draft=Draft("3天", ("FAQ-04",))), TODAY)
    assert result.reasons == ("stale_value",)
    assert result.customer_reply == HOLDING_REPLY
    assert result.citations == ()


@pytest.mark.parametrize("chinese,arabic", [
    ("零", "0"), ("〇", "0"), ("一", "1"), ("二", "2"), ("兩", "2"),
    ("三", "3"), ("四", "4"), ("五", "5"), ("六", "6"), ("七", "7"),
    ("八", "8"), ("九", "9"), ("十", "10"), ("十二", "12"),
    ("二十四", "24"), ("二百", "200"), ("一百零五", "105"),
    ("一千", "1000"), ("一千五百", "1500"), ("二〇二六", "2026"),
])
@pytest.mark.parametrize("field", ["title", "body"])
def test_chinese_number_values_in_expired_titles_and_bodies(chinese, arabic, field):
    """零/〇=0，一至九=1..9，兩=2，十=10，十二=10+2，二十四=20+4；
    二百=2*100，一百零五=100+5，一千=1000，一千五百=1000+500；
    二〇二六逐位=2026。單位均為元，非年份；舊值與草稿雙向相等，皆須攔截。
    """
    assert expired_value(f"{chinese}元", f"{arabic}元", field=field)
    assert expired_value(f"{arabic}元", f"{chinese}元", field=field)


@pytest.mark.parametrize("old_unit", ["天", "日", "個日曆日", "日曆日"])
@pytest.mark.parametrize("draft_unit", ["天", "日", "個日曆日", "日曆日"])
def test_calendar_day_aliases_share_one_unit(old_unit, draft_unit):
    """十+四=14；四種日曆天單位兩兩相等，共16組，舊14日都須攔截。"""
    assert expired_value(f"十四{old_unit}", f"14{draft_unit}")


@pytest.mark.parametrize("old_text,draft_text,expected", [
    ("三個工作日", "3工作日", True), ("3工作日", "三個工作日", True),
    ("三個工作日", "3天", False), ("3天", "三個工作日", False),
    ("三日曆日", "3工作日", False), ("三工作日", "3個日曆日", False),
])
def test_workdays_are_separate_from_calendar_days(old_text, draft_text, expected):
    """三=3；個工作日=工作日，前兩組須攔截；後四組跨日曆/工作日，不命中。"""
    assert expired_value(old_text, draft_text) is expected


@pytest.mark.parametrize("old_text,draft_text,current_text", [
    ("十四個日曆日", "14天", "十四日"),
    ("14日", "十四日曆日", "14個日曆日"),
    ("三個工作日", "3工作日", "三工作日"),
    ("一百零五元", "105元", "１０５ 元"),
])
def test_equivalent_evidence_values_exempt_expired_values(old_text, draft_text, current_text):
    """14日、3工作日、105元各組三側相等；舊值減本次證據為空，皆不攔截。"""
    assert not expired_value(old_text, draft_text, current_text)


@pytest.mark.parametrize("date_text,parts", [
    ("2026年11月29日", "11月、29日"),
    ("二〇二六年十一月二十九日", "11月、29天"),
    ("11月29日", "11月、29天"), ("十一月二十九日", "11月、29日"),
    ("11月29號", "11月、29日"), ("十一月二十九號", "11月、29天"),
    ("２０２６ 年 １１ 月 ２９ 日", "11月、29日"),
    ("2026年", "2026年"), ("二〇二六年", "2026年"),
])
def test_dates_and_four_digit_years_are_excluded_in_both_directions(date_text, parts):
    """日期的11月、29日皆屬日期整段，不能抽成期限；四位2026年也排除。
    舊文日期對草稿期限、舊文期限對草稿日期，交集都為空，預期雙向不攔截。
    """
    assert not expired_value(date_text, parts)
    assert not expired_value(parts, date_text)


def test_date_exclusion_preserves_neighboring_duration():
    """日期2026/11/29全排除，但鄰接的十四日仍=14天，故仍須攔截。"""
    assert expired_value("二〇二六年十一月二十九日公告，期限十四日", "14天")
    assert expired_value("十四日", "2026年11月29日公告，期限14天")


@pytest.mark.parametrize("word,number", [
    ("一般", "1元"), ("一律", "1日"), ("統一", "1秒"),
    ("三款", "3元"), ("十分抱歉", "10分鐘"),
])
def test_ordinary_words_are_not_numeric_values(word, number):
    """一般/一律/統一的「一」、三款的「三」、十分抱歉的「十」皆無緊接單位。
    與1元/1日/1秒/3元/10分鐘交集為空，舊文與草稿雙向皆不攔截。
    """
    assert not expired_value(word, number)
    assert not expired_value(number, word)


@pytest.mark.parametrize("separator", ["至", "到", "～", "-"])
def test_range_endpoints_inherit_unit_for_stale_values(separator):
    """八十=80、二百=200；四種分隔前端沿用度，兩端皆屬失效數值。
    80度與200度都須攔截，81度不在兩端；阿拉伯舊文對中文草稿亦攔截80度。
    """
    old = f"八十{separator}二百度"
    assert expired_value(old, "80度")
    assert expired_value(old, "200度")
    assert not expired_value(old, "81度")
    assert expired_value(f"80{separator}200度", "八十度")


@pytest.mark.parametrize("required,reply", [
    ("12毫米", "十二毫米"), ("十二毫米", "12毫米"),
    ("24個月", "二十四個月"), ("二十四個月", "24個月"),
    ("7天", "七個日曆日"), ("七日曆日", "7日"),
    ("三個工作日", "3工作日"), ("3個工作日", "三工作日"),
    ("五秒", "5秒"), ("兩公升", "2公升"),
    ("二〇二六元", "2026元"), ("二百元", "200元"),
    ("一百零五元", "105元"), ("一千五百元", "１，５００ 元"),
    ("80度", "八十度"),
])
def test_fact_hit_normalizes_both_sides_before_substring_matching(required, reply):
    """手算各組：12毫米、24個月、7日、3工作日、5秒、2公升、2026/200/105/1500元、80度。
    必含字串與句中值相等；每次1題可答且全部必含命中，fact_cases=1、fact_hit=1/1。
    """
    metrics = fact_metrics([required], f"規定為{reply}，請依說明操作。")
    assert metrics["fact_cases"] == 1
    assert metrics["fact_hit"] == 1.0


@pytest.mark.parametrize("separator", ["至", "到", "～", "-"])
def test_fact_hit_range_normalization_is_bidirectional(separator):
    """八十=80、二百=200、一=1、六十=60；範圍前端沿用度/分鐘。
    每方向均1題、兩個必含字串全中，fact_hit=1/1；四種分隔各自比較。
    """
    chinese = [f"八十{separator}二百度", f"一{separator}六十分鐘"]
    arabic = [f"80{separator}200度", f"1{separator}60分鐘"]
    assert fact_metrics(chinese, "，".join(arabic))["fact_hit"] == 1.0
    assert fact_metrics(arabic, "，".join(chinese))["fact_hit"] == 1.0


@pytest.mark.parametrize("required,reply", [
    ("12毫米", "112毫米"), ("十二毫米", "一百一十二毫米"),
    ("12", "112"), ("12毫米", "120毫米"),
    ("3天", "三個工作日"), ("三工作日", "3日曆日"),
    ("12毫米", "十二公分"),
])
def test_fact_hit_requires_complete_numbers_and_matching_units(required, reply):
    """12≠112且12≠120；3日≠3工作日；12毫米≠12公分。
    即使原字串有部分重疊也不能命中；每次1題且0題命中，fact_hit=0/1。
    """
    metrics = fact_metrics([required], reply)
    assert metrics["fact_cases"] == 1
    assert metrics["fact_hit"] == 0.0


@pytest.mark.parametrize("required,reply,expected", [
    ("一般", "一般操作說明", 1.0), ("一律", "一律依規定", 1.0),
    ("統一", "統一說明", 1.0), ("三款", "三款產品", 1.0),
    ("十分抱歉", "十分抱歉，請稍候", 1.0), ("三款", "3款產品", 0.0),
    ("濾網", "清潔濾網", 1.0), ("濾網", "清潔水箱", 0.0),
    ("2026年11月29日", "公告2026年11月29日", 1.0),
    ("2026年11月29日", "公告日期未定", 0.0),
])
def test_fact_hit_preserves_nonnumeric_substring_behavior(required, reply, expected):
    """一般/一律/統一/三款/十分抱歉/濾網原字串存在即1/1；三款不可改成3款。
    缺濾網或缺指定日期為0/1；日期排除數值擷取後，原文字仍須存在才命中。
    """
    assert fact_metrics([required], reply)["fact_hit"] == expected


def test_fact_hit_requires_every_normalized_required_string():
    """自編三題均可答：A含12毫米及5秒，B少5秒，C含兩值卻已轉人工。
    故分母3、僅A命中，fact_hit=1/3；同時驗證正規化後仍須全含且未轉人工。
    """
    cases = [{"id": cid, "category": "usage", "should_escalate": False,
              "must_contain": ["12毫米", "5秒"]} for cid in "ABC"]
    results = [Result("usage", reasons, reply, (), (), "自編操作問題")
               for reasons, reply in [((), "十二毫米、五秒"), ((), "十二毫米"),
                                      (("bad_citation",), "十二毫米、五秒")]]
    metrics = score(cases, results, [])
    assert metrics["fact_cases"] == 3
    assert metrics["fact_hit"] == pytest.approx(1 / 3)
