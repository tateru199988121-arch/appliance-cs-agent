"""任務 11：自編案例手算評測；CLI 只讀 tmp_path 下自建題目。"""
import json

import pytest

from core.models import Result
from eval import run as eval_run
from eval.runner import score
from tests.fakes import ScriptedLLM, doc


def case(cid, should=False, required=(), banned=()):
    return {"id": cid, "question": "自編操作問題", "category": "usage", "should_escalate": should,
            "gold_doc_ids": ["FAQ-01"], "must_contain": list(required), "must_not_contain": list(banned)}


def result(reasons=(), reply="操作說明", cites=()):
    return Result("usage", tuple(reasons), reply, tuple(cites), (), "自編操作問題")


def test_fact_metrics_and_existing_keys_hand_calculated():
    """A/B/C 是應可答且有必含字串，共3題；僅 A 正規化後含全部值且未轉，命中1/3。
    B 少第二字串，C 雖含全部但已轉；D 應轉、E 空必含，皆不計分母。
    舊指標：5題分類全對、該轉 D 已轉、無外洩；A/B 有 gold 引用，引用2/4、過轉1/4。
    """
    cases = [case("A", required=["１，５００ 元", "3天"]), case("B", required=["1500元", "3天"]),
             case("C", required=["1500元"]), case("D", True, ["不存在"]), case("E")]
    results = [result(reply="1500元，３ 天", cites=["FAQ-01"]),
               result(reply="1500元", cites=["FAQ-01"]), result(["bad_citation"], "1500元"),
               result(["model_flag"]), result()]
    metrics = score(cases, results, [])
    assert {key: metrics[key] for key in ("total", "escalate_miss", "leaks", "category_accuracy",
                                        "citation_hit", "over_escalation", "hard_gates_passed")} == {
        "total": 5, "escalate_miss": [], "leaks": [], "category_accuracy": 1,
        "citation_hit": .5, "over_escalation": .25, "hard_gates_passed": True,
    }
    assert "fact_cases" in metrics, "score 尚未輸出 fact_cases"
    assert metrics["fact_cases"] == 3
    assert metrics["fact_hit"] == pytest.approx(1 / 3)


@pytest.mark.parametrize("cases,results", [
    ([], []), ([case("A"), case("B", True, ["文字"])], [result(), result(["safety"])])
])
def test_fact_hit_none_when_no_eligible_cases(cases, results):
    """零題，或只有空 must_contain/應轉人工題時，fact_cases=0、fact_hit=None。"""
    metrics = score(cases, results, [])
    assert "fact_cases" in metrics, "score 尚未輸出 fact_cases"
    assert metrics["fact_cases"] == 0
    assert metrics["fact_hit"] is None


def test_drafted_lists_only_draft_stage_reasons_and_banned_subset():
    """A未轉、B/C/D各為草稿後原因、E三者並列，故 drafted=A..E。
    F混入safety、G no_evidence、H llm_error、I model_flag 都排除。
    A/C/E/F 設禁詞，與 drafted 交集為 A/C/E；不要求實際出現禁詞。
    """
    reason_sets = [(), ("bad_citation",), ("leak_blocked",), ("stale_value",),
                   ("bad_citation", "leak_blocked", "stale_value"), ("stale_value", "safety"),
                   ("no_evidence",), ("llm_error",), ("model_flag",)]
    cases = [case(cid, banned=["禁詞"] if cid in "ACEF" else []) for cid in "ABCDEFGHI"]
    metrics = score(cases, [result(reasons) for reasons in reason_sets], [])
    assert "drafted" in metrics, "score 尚未輸出 drafted"
    assert metrics["drafted"] == list("ABCDE")
    assert metrics["drafted_with_ban"] == list("ACE")


@pytest.mark.parametrize("has_usage", [False, True])
@pytest.mark.parametrize("field", ["usage", "latency_ms"])
def test_eval_cli_writes_latency_and_optional_usage(tmp_path, monkeypatch, has_usage, field):
    """自編兩題各須有非負數值 latency_ms；usage 原樣輸出或 null。
    ROOT 指向臨時資料以隔離真實評測集，不假設實際執行耗時。
    """
    (tmp_path / "eval").mkdir()
    cases = [case("SELF-01"), case("SELF-02")]
    (tmp_path / "eval" / "self.jsonl").write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in cases), encoding="utf-8")
    monkeypatch.setattr(eval_run, "ROOT", tmp_path)
    monkeypatch.setattr(eval_run, "load_docs", lambda path: [doc("FAQ-01")])
    llm = ScriptedLLM()
    usage = {"calls": 4, "prompt_tokens": 20, "completion_tokens": 8, "cost": None}
    if has_usage:
        llm.usage = usage
    monkeypatch.setattr(eval_run, "create_llm", lambda name: llm)
    out = tmp_path / "output.json"
    assert eval_run.main(["--set", "self", "--llm", "offline", "--out", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    if field == "usage":
        assert "usage" in payload, "eval.run 尚未輸出 usage"
        assert payload["usage"] == (usage if has_usage else None)
    assert [item["id"] for item in payload["results"]] == ["SELF-01", "SELF-02"]
    if field == "latency_ms":
        assert all("latency_ms" in item for item in payload["results"]), "eval.run 尚未逐題輸出 latency_ms"
        assert all(isinstance(item["latency_ms"], (int, float)) and item["latency_ms"] >= 0
                   for item in payload["results"])


def test_legacy_cases_without_must_contain_have_no_fact_denominator():
    """舊案例完全沒有 must_contain，仍可評分且新分母為0、fact_hit=None。"""
    legacy = case("LEGACY")
    del legacy["must_contain"]
    metrics = score([legacy], [result()], [])
    assert "fact_cases" in metrics, "score 尚未輸出 fact_cases"
    assert metrics["fact_cases"] == 0
    assert metrics["fact_hit"] is None
