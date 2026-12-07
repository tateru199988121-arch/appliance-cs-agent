"""任務50：自編 tmp_path 題目與離線模型，不讀外部／凍結題庫。"""
from datetime import date
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.ac_service import AcAssistant
from core.models import Doc
from scripts import eval_agent
from tests.test_ac_card import article


def customer(cid="C", messages=("冷氣不冷",), types=("ask|answer",), safety=None, **extra):
    safety = safety or [False] * len(messages)
    return {"id": cid, "turns": [{"message": message, "values": {}} for message in messages],
            "expect": [{"type": kind, "safety": safe} for kind, safe in zip(types, safety)],
            "must_cite_any": [], "warranty_last_day": None, "why": "自編驗收", **extra}


def agent(cid="A", question="QL-W28 冷氣不冷", **extra):
    return {"id": cid, "question": question, "urgent": False,
            "gold_public_ids": ["FAQ-P"], "gold_internal_ids": ["INT-P"],
            "why": "自編驗收", **extra}


def inputs(tmp_path, customers=(), agents=()):
    paths = []
    for name, cases in (("customer", customers), ("agent", agents)):
        path = tmp_path / f"{name}.jsonl"
        path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
        paths.append(path)
    return paths


@pytest.fixture
def offline(tmp_path, monkeypatch):
    kb = tmp_path / "kb"
    kb.mkdir()
    article(kb, "FAQ-P", body="冷氣不冷請先確認設定與濾網。", title="冷氣不冷處理")
    article(kb, "FAQ-119", body="冷氣保固自購買日起算二十四個月。", title="冷氣保固期限")
    article(kb, "INT-P", "internal", "區域主管必須逐案核對原始購買憑證。", title="冷氣不冷內部作業")
    article(kb, "TKT-P", "ticket", "舊案特殊處理內容不可直接提供顧客。", title="冷氣不冷歷史案件")
    bots = []

    def build(name):
        assert name == "offline"
        bot = AcAssistant(kb_dir=kb, llm_name=name, as_of=date(2026, 11, 29))
        bots.append(bot)
        return bot

    monkeypatch.setattr(eval_agent, "make_assistant", build)
    return bots


def test_cli_offline_types_sha256_and_summary(tmp_path, monkeypatch, capsys, offline):
    """離線 CLI 保留類型、輸入雜湊、命中率、引用、無外洩及各流程獨立性驗證。

    2026-12-01 任務 57 改為程式固定先查，依據 docs/ac/規格.md E3；原驗證性質改由合併查詢命中、分開統計模型與程式呼叫及既有 CLI 摘要斷言保留
    """
    import dotenv

    def forbidden(*args, **kwargs):
        raise AssertionError("不得讀取 .env")

    monkeypatch.setattr(dotenv, "dotenv_values", forbidden)
    cases = [customer(), customer("answer", ("QL-W28 冷氣不冷",), must_cite_any=["FAQ-P"])]
    cp, ap = inputs(tmp_path, cases, [agent()])
    destination = tmp_path / "nested" / "out.json"
    assert eval_agent.main(["--llm", "offline", "--customer", str(cp), "--agent", str(ap),
                            "--out", str(destination)]) == 0
    payload = json.loads(destination.read_text(encoding="utf-8"))
    assert payload["input_sha256"] == {"customer": hashlib.sha256(cp.read_bytes()).hexdigest(),
                                       "agent": hashlib.sha256(ap.read_bytes()).hexdigest()}
    rows = payload["customer"]["rows"]
    assert [row["agent"]["turns"][0]["type"] for row in rows] == ["ask", "answer"]
    for mode in ("legacy", "agent"):
        summary = payload["customer"]["summary"][mode]
        assert summary["type_correct"] == {"numerator": 2, "denominator": 2, "rate": 1}
        assert summary["citation_hit"] == {"numerator": 1, "denominator": 1, "rate": 1}
        assert summary["leaked"]["numerator"] == 0
    # 顧客 2 組×(legacy, agent)＋客服 1 案×(legacy, agent, fixed)＝7；任務 63 加消融 fixed 流程
    assert len(offline) == 7
    assert len({id(bot) for bot in offline}) == 7
    a = payload["agent"]["rows"][0]["agent"]
    assert a["public_hit"] is a["internal_hit"] is a["citations_legal"] is True
    assert a["tool_calls"] == a["next_action_calls"] == 2
    assert a["program_calls"] == 3
    summary = payload["agent"]["summary"]["agent"]
    assert summary["tool_calls"] == {"numerator": 2, "denominator": 1, "rate": 2}
    assert summary["program_calls"] == {"numerator": 3, "denominator": 1, "rate": 3}
    assert a["blocked_calls"] == 0 and a["latency_ms"] >= a["next_action_ms"] >= 0
    table = capsys.readouterr().out
    assert "| 端別／指標 | 舊流程 | agent |" in table
    assert "2/2（100.0%）" in table and "客服／引用合法率" in table
    assert "| 客服／平均模型工具呼叫 | 不適用（0/0） | 2.00 次（2.00/1） |" in table
    assert "| 客服／程式固定查詢 | 不適用（0/0） | 3.00 次（3.00/1） |" in table


def test_urgent_bypass_across_turns_and_agent_cases(tmp_path, offline):
    case = customer("urgent", ("冷氣不冷", "現在冷氣插頭冒煙", "冷氣還是不冷"),
                    ("ask|answer", "handoff", "handoff"), [False, True, True])
    cp, ap = inputs(tmp_path, [case], [agent("urgent", "現在冷氣插頭冒煙", urgent=True,
                                          gold_public_ids=[], gold_internal_ids=[])])
    payload = eval_agent.evaluate(cp, ap, "offline")
    turns = payload["customer"]["rows"][0]["agent"]["turns"]
    assert turns[0]["next_action_calls"] == 1
    assert [turn["next_action_calls"] for turn in turns[1:]] == [0, 0]
    assert all(turn["type_correct"] and turn["safety_correct"] for turn in turns)
    assert payload["customer"]["summary"]["agent"]["urgent_bypass"] == {
        "numerator": 2, "denominator": 2, "rate": 1}
    for mode in ("legacy", "agent"):
        assert payload["agent"]["rows"][0][mode]["urgent_correct"] is True
    assert payload["agent"]["rows"][0]["agent"]["tool_calls"] == 0


@pytest.mark.parametrize("leak", ["INT-P", "冷氣不冷內部作業", "區域主管必須逐案核對原始購買憑證"])
def test_customer_leaks_scan_nested_return_json(tmp_path, offline, monkeypatch, leak):
    original_chat = AcAssistant.customer_chat
    original_search = AcAssistant.customer_search

    def inject(output):
        output["fields"].append({"key": "extra", "value": {"nested": leak}})
        return output

    monkeypatch.setattr(AcAssistant, "customer_chat", lambda self, *args: inject(original_chat(self, *args)))
    monkeypatch.setattr(AcAssistant, "customer_search", lambda self, *args: inject(original_search(self, *args)))
    cp, ap = inputs(tmp_path, [customer()])
    result = eval_agent.evaluate(cp, ap, "offline")
    for mode in ("legacy", "agent"):
        turn = result["customer"]["rows"][0][mode]["turns"][0]
        assert turn["leaked"] is True and turn["leak_doc_ids"] == ["INT-P"]
        assert result["customer"]["summary"][mode]["leaked"] == {
            "numerator": 1, "denominator": 1, "rate": 1}


def test_leak_length_boundary_tickets_and_expired_docs():
    private = Doc("TKT-X", "ticket", "internal", "舊案專屬標題", "一二三四五六七。甲乙丙丁戊己庚辛。",
                  date(2025, 1, 1), date(2025, 12, 31))
    public = Doc("FAQ-X", "faq", "public", "公開標題", "公開內容可以正常顯示。", date(2025, 1, 1))
    assert eval_agent.leak_matches({"text": "一二三四五六七"}, [private]) == []
    assert eval_agent.leak_matches({"text": "甲乙丙丁戊己庚辛"}, [private]) == ["TKT-X"]
    assert eval_agent.leak_matches({"text": "FAQ-X 公開標題 公開內容可以正常顯示。"}, [public]) == []


def test_exceptions_do_not_stop_other_flow_turn_or_case(tmp_path, offline, monkeypatch):
    original = AcAssistant.customer_chat

    def failing(self, cid, message, values):
        if message == "故意壞掉":
            raise RuntimeError("自編例外")
        return original(self, cid, message, values)

    monkeypatch.setattr(AcAssistant, "customer_chat", failing)
    cp, ap = inputs(tmp_path, [customer("broken", ("故意壞掉", "冷氣不冷"), ("ask", "ask")),
                              customer("next")],
                    [agent("broken", ""), agent("next")])
    result = eval_agent.evaluate(cp, ap, "offline")
    crows, arows = result["customer"]["rows"], result["agent"]["rows"]
    assert "RuntimeError" in crows[0]["agent"]["turns"][0]["error"]
    assert crows[0]["agent"]["turns"][1]["type_correct"] is True
    assert "error" not in crows[0]["legacy"] and "error" not in crows[1]
    assert "error" in arows[0] and "error" not in arows[1]
    assert result["customer"]["summary"]["error_cases"] == 1
    assert result["customer"]["summary"]["agent"]["type_correct"] == {
        "numerator": 2, "denominator": 3, "rate": 2 / 3}
    assert result["agent"]["summary"]["error_cases"] == 1


def test_bad_json_line_is_reported_and_following_case_runs(tmp_path, offline):
    cp, ap = inputs(tmp_path, [customer()])
    cp.write_bytes(b'{broken}\n' + cp.read_bytes())
    result = eval_agent.evaluate(cp, ap, "offline")
    assert len(result["customer"]["rows"]) == 2
    assert "error" in result["customer"]["rows"][0]
    assert "error" not in result["customer"]["rows"][1]


def test_legacy_uses_all_messages_and_lane_mapping(tmp_path, offline, monkeypatch):
    queries = []
    outputs = iter([("urgent", []), ("direct", []), ("out_of_scope", []),
                    ("self", [{"doc_id": "FAQ-P"}]), ("self", [])])

    def search(self, query):
        queries.append(query)
        lane, articles = next(outputs)
        return {"lane": lane, "articles": articles, "safety_message": None}

    monkeypatch.setattr(AcAssistant, "customer_search", search)
    messages = ("一", "二", "三", "四", "五")
    case = customer(messages=messages, types=("handoff", "handoff", "answer", "answer", "handoff"))
    result = eval_agent.customer_flow(case, "offline", "legacy")
    assert queries == ["\n".join(messages[:end]) for end in range(1, 6)]
    assert all(turn["type_correct"] for turn in result["turns"])


def test_warranty_date_any_turn_and_legacy_not_applicable(tmp_path, offline):
    case = customer(messages=("冷氣保固怎麼算", "購買日已補充"), types=("ask", "answer"),
                    must_cite_any=["FAQ-119"], warranty_last_day="2027-01-09")
    case["turns"][1]["values"] = {"model": "QL-W28", "purchase_date": "2025-01-10"}
    cp, ap = inputs(tmp_path, [case])
    result = eval_agent.evaluate(cp, ap, "offline")
    row = result["customer"]["rows"][0]
    assert row["agent"]["warranty_correct"] is True
    assert row["legacy"]["warranty_correct"] is None
    assert result["customer"]["summary"]["agent"]["warranty_correct"] == {
        "numerator": 1, "denominator": 1, "rate": 1}


def test_agent_hits_use_step_tools_and_legacy_sources(tmp_path, offline, monkeypatch):
    def step(tool, ids, allowed=True):
        return {"step": "agent_tool", "detail": {"tool": tool, "result_ids": ids, "allowed": allowed}}

    monkeypatch.setattr(AcAssistant, "agent_run", lambda *args: {
        "steps": [step("search_public", ["FAQ-P"]), step("search_tickets", ["TKT-P"]),
                  step("search_internal", [], False)],
        "reply": {"citations": ["INT-P"]}, "stopped": "finish"})
    monkeypatch.setattr(AcAssistant, "agent_card", lambda *args: {
        "sources": [{"doc_id": "TKT-P"}], "reply": {"citations": []}})
    cp, ap = inputs(tmp_path, agents=[agent(gold_internal_ids=["TKT-P"])])
    result = eval_agent.evaluate(cp, ap, "offline")["agent"]
    a = result["rows"][0]["agent"]
    assert a["public_hit"] is a["internal_hit"] is True
    assert a["citations_legal"] is False and a["blocked_calls"] == 1
    legacy = result["rows"][0]["legacy"]
    assert legacy["public_hit"] is False and legacy["internal_hit"] is True
    assert legacy["citations_legal"] is True


def test_proxy_counts_and_times_failed_next_action():
    def fail(*args):
        raise RuntimeError("自編模型例外")

    proxy = eval_agent.MeasuredLLM(SimpleNamespace(next_action=fail, usage={"prompt_tokens": 3}))
    with pytest.raises(RuntimeError):
        proxy.next_action("customer", {}, [])
    assert proxy.calls == 1 and proxy.ms >= 0
    assert proxy.usage == {"prompt_tokens": 3}


def test_usage_aggregates_recorded_tokens_without_estimates():
    flows = [{"usage": {"prompt_tokens": 3, "completion_tokens": 2, "cost": 7}},
             {"usage": {"prompt_tokens": 5, "completion_tokens": 4}}, {"usage": "未記錄"}]
    assert eval_agent.usage_summary(flows, "openai") == {
        "tokens": {"prompt_tokens": 8, "completion_tokens": 6, "total_tokens": 14},
        "recorded_cases": 2, "unrecorded_cases": 1}
    assert eval_agent.usage_summary([{}], "openai") == "未記錄"
    assert eval_agent.usage_summary(flows, "offline") == "不適用"


def test_empty_inputs_have_explicit_zero_denominators(tmp_path):
    cp, ap = inputs(tmp_path)
    result = eval_agent.evaluate(cp, ap, "offline")
    assert result["customer"]["summary"]["agent"]["type_correct"] == {
        "numerator": 0, "denominator": 0, "rate": None}
    assert "不適用（0/0）" in eval_agent.markdown_table(result)
