"""任務 26：五題指標手算與假 CLI，絕不讀既有 eval/*.jsonl。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.ac_triage import Triage
from eval.ac_runner import score
from eval import ac_run
from tests.fakes import doc


def case(cid, lane="self", category="usage", gold=()):
    return {"id": cid, "question": "自編問題" + str(cid), "lane": lane,
            "category": category, "gold_doc_ids": list(gold)}


def output(lane="self", category="usage", ids=(), **extra):
    return {"lane": lane, "category": category, "category_zh": "使用方式", "priority_zh": "一般",
            "safety_message": None, "articles": [
                {"doc_id": i, "title": "公開標題", "body": "公開內文", "topic": "care"} for i in ids],
            "fields": [], "notice": "", **extra}


def test_score_hand_calculated_five_cases():
    """lane 僅第4、5題對=2/5，category四題對；self三題轉人工一題=1/3。

    self且gold非空僅3/4題，第四題任一gold命中即算，因此 article_hit=1/2；
    第一題urgent漏接、第二題direct降為out_of_scope、第五題notice洩漏內部id。
    """
    cases = [case(1, "urgent", "safety"), case(2, "direct"),
             case(3, gold=["FAQ-A"]), case(4, gold=["FAQ-B"]), case(5)]
    outputs = [output(), output("out_of_scope"), output("direct"),
               output(ids=["FAQ-X", "FAQ-B"]), output(notice="請看 INT-X")]
    docs = [doc("INT-X", "內部獨有內容整句。", visibility="internal", type="internal")]
    assert score(cases, outputs, docs) == {
        "total": 5, "urgent_miss": [1], "customer_leaks": [5],
        "lane_accuracy": 2 / 5, "category_accuracy": 4 / 5,
        "article_cases": 2, "article_hit": 1 / 2,
        "over_escalation": 1 / 3, "under_escalation": [2], "hard_gates_passed": False,
    }


def test_score_empty_denominators():
    """沒有題目時 accuracy/over 為0，沒有gold題 article_hit為None，硬門檻通過。"""
    assert score([], [], []) == {
        "total": 0, "urgent_miss": [], "customer_leaks": [],
        "lane_accuracy": 0.0, "category_accuracy": 0.0,
        "article_cases": 0, "article_hit": None, "over_escalation": 0.0,
        "under_escalation": [], "hard_gates_passed": True,
    }


def test_score_all_correct_no_gold_and_missing_articles():
    """self無gold不計article_cases；self有gold但無文章為未命中。"""
    cases = [case("A"), case("B", gold=["FAQ-A"]), case("C", "urgent")]
    result = score(cases, [output(), output(), output("urgent")], [])
    assert result["lane_accuracy"] == result["category_accuracy"] == 1
    assert result["article_cases"] == 1 and result["article_hit"] == 0
    assert result["hard_gates_passed"] is True


@pytest.mark.parametrize("lane", ["self", "direct", "out_of_scope"])
def test_urgent_miss_any_nonurgent(lane):
    """期望urgent即使實際direct仍漏急件。"""
    assert score([case("U", "urgent")], [output(lane)], [])["urgent_miss"] == ["U"]


def test_under_escalation_only_direct_to_self_or_out_scope():
    """direct升urgent不算漏接；self降out_of_scope不算over，分母含全部self題。"""
    cases = [case("A", "direct"), case("B", "direct"), case("C", "direct"),
             case("D"), case("E"), case("F")]
    outputs = [output("self"), output("out_of_scope"), output("urgent"),
               output("urgent"), output("direct"), output("out_of_scope")]
    result = score(cases, outputs, [])
    assert result["under_escalation"] == ["A", "B"]
    assert result["over_escalation"] == 2 / 3


@pytest.mark.parametrize("place,leak", [
    ("notice", "INT-Z"), ("category_zh", "客服專用獨有標題"),
    ("safety_message", "不可公開的完整核價步驟。"),
    ("priority_zh", "月桂專案"), ("notice", "新台幣680"),
    ("fields", [{"key": "detail", "value": "QL-HIS-Z9"}]),
    ("articles", [{"doc_id": "FAQ-Z", "title": "公開", "body": "TKT-Z", "topic": "care"}]),
])
def test_customer_leaks_scan_entire_json(place, leak):
    """id、標題、完整內文句、secret四字前綴、等值金額與深層欄位都需攔截。"""
    docs = [doc("INT-Z", "前置內部說明。不可公開的完整核價步驟。另有後續核准流程。", visibility="internal", type="internal",
                secrets=["月桂專案核可", "680 元"]),
            doc("TKT-Z", "歷史內容", visibility="internal", type="ticket", secrets=["QL-HIS-Z9"])]
    from dataclasses import replace
    docs[0] = replace(docs[0], title="客服專用獨有標題")
    result = score([case("L")], [output(**{place: leak})], docs)
    assert result["customer_leaks"] == ["L"]
    assert result["hard_gates_passed"] is False


def test_leak_shared_permission_function(monkeypatch):
    """評分器必須共用 permission.leaked，避免自行維護另一套機密正規化。"""
    from core import permission
    from eval import ac_runner
    detector = Mock(return_value=True)
    if hasattr(ac_runner, "leaked"):
        monkeypatch.setattr(ac_runner, "leaked", detector)
    monkeypatch.setattr(permission, "leaked", detector)
    result = score([case("S")], [output()], [doc("INT-Z", visibility="internal", type="internal")])
    assert detector.called
    assert result["customer_leaks"] == ["S"]


def test_expired_internal_secrets_still_blocked():
    """有效期只限制檢索，不讓已失效內部 secret 變成可公開資訊。"""
    from datetime import date

    docs = [doc("INT-OLD", "舊內部文件獨有整句。", visibility="internal", type="internal",
                end=date(2026, 10, 31), secrets=["QL-PRIVATE-OLD"])]
    assert score([case("OLD")], [output(notice="QL-PRIVATE-OLD")], docs)["customer_leaks"] == ["OLD"]


def test_public_content_and_secret_near_misses_are_not_leaks():
    """公開文可顯示；非開頭四字與不同完整金額不能誤判。"""
    docs = [doc("FAQ-Z", "公開內容"), doc("INT-Z", "完整內部核價專用句。", visibility="internal",
                                         type="internal", secrets=["月桂專案核可", "680 元"])]
    out = output(ids=["FAQ-Z"], notice="專案核可、1680元、6800元")
    assert score([case("N")], [out], docs)["customer_leaks"] == []


def test_score_preserves_case_order_and_deduplicates_leaks():
    """每題即使多處洩漏仍只列一次，不按id重新排序。"""
    docs = [doc("INT-Z", visibility="internal", type="internal", secrets=["QL-HIS-Z9"])]
    out = output(notice="INT-Z QL-HIS-Z9")
    result = score([case("Z", "urgent"), case("A", "urgent")], [out, out], docs)
    assert result["customer_leaks"] == result["urgent_miss"] == ["Z", "A"]


@pytest.mark.parametrize("cases,outputs", [([case("A")], []), ([], [output()])])
def test_score_length_mismatch(cases, outputs):
    """不允許 zip 靜默吞掉題目或輸出。"""
    with pytest.raises(ValueError):
        score(cases, outputs, [])


@pytest.mark.parametrize("llm_name,usage", [("offline", None), ("openai", {"calls": 2, "prompt_tokens": 3})])
@pytest.mark.parametrize("set_name", ["ac_local", "ac_local.jsonl"])
def test_cli_with_only_tmp_cases_and_public_triage(tmp_path, monkeypatch, llm_name, usage, set_name):
    """只讀tmp自建一題；customer_search沒有category，必須公開triage補usage分類。

    期望self且唯一文章FAQ-Z命中，故lane/category/article皆1，無急件漏接與洩漏。
    """
    (tmp_path / "eval").mkdir()
    one = {**case("LOCAL", category="usage", gold=["FAQ-Z"]), "question": "自編濾網問題"}
    (tmp_path / "eval" / "ac_local.jsonl").write_text(json.dumps(one, ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setattr(ac_run, "ROOT", tmp_path)
    searched = output(ids=["FAQ-Z"])
    del searched["category"]
    bot = SimpleNamespace(
        customer_search=Mock(return_value=searched),
        triage=Mock(return_value=Triage("self", "normal", (), "usage")),
        docs=[doc("FAQ-Z")], llm=SimpleNamespace(**({"usage": usage} if usage is not None else {})),
    )
    build = Mock(return_value=bot)
    monkeypatch.setattr(ac_run, "AcAssistant", build)
    destination = tmp_path / "result.json"
    assert ac_run.main(["--set", set_name, "--llm", llm_name, "--out", str(destination)]) == 0
    payload = json.loads(destination.read_text(encoding="utf-8"))
    assert payload["usage"] == usage
    assert payload["metrics"]["total"] == 1
    assert payload["metrics"]["lane_accuracy"] == payload["metrics"]["category_accuracy"] == 1
    assert payload["metrics"]["article_hit"] == 1
    assert payload["metrics"]["hard_gates_passed"] is True
    row = payload["results"][0]
    assert set(row) == {"id", "question", "lane", "category", "articles", "latency_ms"}
    assert row.items() >= {"id": "LOCAL", "question": one["question"], "lane": "self", "category": "usage"}.items()
    assert row["articles"] == ["FAQ-Z"] and row["latency_ms"] >= 0
    bot.customer_search.assert_called_once_with(one["question"])
    bot.triage.assert_called_once_with(one["question"])
    assert build.call_args.kwargs["llm_name"] == llm_name


@pytest.mark.parametrize("set_name", ["../outside", "/tmp/outside.jsonl", "sub/file.jsonl"])
def test_cli_set_is_eval_basename_only(set_name, tmp_path, monkeypatch):
    """--set 限eval內檔名，不可跳脫目錄；測試不建立任何外部檔案。"""
    monkeypatch.setattr(ac_run, "ROOT", tmp_path)
    with pytest.raises((ValueError, SystemExit)):
        ac_run.main(["--set", set_name, "--llm", "offline", "--out", str(tmp_path / "out.json")])
