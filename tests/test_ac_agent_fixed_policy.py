"""任務 63：固定工具流程消融對照，使用自編知識庫與離線假模型。"""
from datetime import date
import json

import pytest

from app.ac_service import AcAssistant
from core.models import Classification, Draft
from scripts import eval_agent
from tests.test_ac_card import article, create


class CountingLLM:
    model = "fixed-policy-test-model"

    def __init__(self):
        self.category = "warranty"
        self.calls = 0
        self.drafts = []
        self.answer = Draft("請依公開說明確認保固。", ("FAQ-P", "INT-P", "FAQ-UNSEEN"))

    def classify(self, question):
        return Classification(self.category)

    def next_action(self, *args):
        self.calls += 1
        raise AssertionError("fixed 不得呼叫 next_action")

    def draft(self, question, evidence):
        self.drafts.append((question, list(evidence)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def setup_fixed(tmp_path, monkeypatch):
    import dotenv

    def forbidden(*args, **kwargs):
        raise AssertionError("不得讀取 .env")

    monkeypatch.setattr(dotenv, "dotenv_values", forbidden)
    kb = tmp_path / "kb"
    kb.mkdir()
    article(kb, "FAQ-P", body="冷氣保固與濾網保養請依公開說明確認。", title="冷氣保固與保養")
    article(kb, "FAQ-119", body="冷氣保固自購買日起算二十四個月。", title="冷氣保固期限")
    article(kb, "INT-P", "internal", "區主管必須逐案核對原始購買憑證。", title="冷氣保固內部作業")
    article(kb, "TKT-P", "ticket", "冷氣保固歷史個案曾另行安排專人覆核。", title="冷氣保固歷史案件")
    article(kb, "FAQ-UNSEEN", body="與冷氣無關的獨立文件內容。", title="獨立文件")
    llm = CountingLLM()
    bot = AcAssistant(kb_dir=kb, llm=llm, as_of=date(2026, 11, 29))
    return bot, llm, kb


def test_fixed_tools_draft_citations_and_trace(setup_fixed):
    bot, llm, _ = setup_fixed
    question = "冷氣保固，2025-01-10 購買"
    cid = create(bot, question)
    result = bot.agent_run(cid, policy="fixed")
    assert llm.calls == 0
    assert result["steps"] == [] and result["stopped"] == "finish"
    steps = result["program_steps"]
    assert [step["detail"]["tool"] for step in steps] == [
        "search_public", "search_internal", "search_tickets", "check_warranty", "suggest_ask"]
    assert all(step["step"] == "program_tool" for step in steps)
    assert steps[-1]["detail"]["args"] == {"keys": bot._cases[cid]["missing"]}
    assert result["suggest_ask"] == bot._cases[cid]["missing"]
    sentence = ("依購買日 2025-01-10 計算，保固到 2027-01-09，目前在期限；"
                "在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。")
    assert result["reply"]["text"] == sentence + llm.answer.text
    assert result["reply"]["citations"] == ["FAQ-P", "FAQ-119"]
    assert len(llm.drafts) == 1 and llm.drafts[0][0] == question
    evidence = llm.drafts[0][1]
    assert evidence and all(doc.visibility == "public" for doc in evidence)
    assert "FAQ-119" in {doc.doc_id for doc in evidence}
    assert "FAQ-UNSEEN" not in {doc.doc_id for doc in evidence}
    assert bot.agent_trace(cid)["steps"][-len(steps):] == steps


@pytest.mark.parametrize("category,values,expected", [
    ("usage", {"purchase_date": "2025-01-10"}, False),
    ("warranty", {}, False),
])
def test_fixed_only_checks_warranty_with_category_and_purchase_date(setup_fixed, category, values, expected):
    bot, llm, _ = setup_fixed
    llm.category = category
    question = "冷氣保固保養" + ("，2025-01-10 購買" if values else "")
    cid = create(bot, question)
    result = bot.agent_run(cid, policy="fixed")
    assert ("check_warranty" in [s["detail"]["tool"] for s in result["program_steps"]]) is expected
    assert llm.calls == 0 and len(llm.drafts) == 1


def test_fixed_skips_suggest_when_no_missing(setup_fixed):
    bot, llm, _ = setup_fixed
    cid = create(bot, "QL-W28 冷氣保固 2025-01-10", {"symptom": "查詢期限"})
    result = bot.agent_run(cid, policy="fixed")
    assert result["suggest_ask"] == []
    assert "suggest_ask" not in [s["detail"]["tool"] for s in result["program_steps"]]
    assert llm.calls == 0


def test_fixed_urgent_matches_model_without_tools_or_draft(setup_fixed):
    bot, llm, _ = setup_fixed
    cid = create(bot, "冷氣插頭冒煙")
    assert bot.agent_run(cid, policy="fixed") == bot.agent_run(cid)
    assert llm.calls == 0 and llm.drafts == []
    assert bot.agent_run(cid, policy="fixed")["stopped"] == "urgent"


@pytest.mark.parametrize("answer,note", [
    (Draft("區主管必須逐案核對原始購買憑證。", ("FAQ-P",)), "含內部資料"),
    (Draft("沒有出處。"), "公開資料沒有說明"),
    (RuntimeError("草稿失敗"), "產生失敗"),
    ({"text": "型別錯誤"}, "產生失敗"),
])
def test_fixed_reply_still_guarded(setup_fixed, answer, note):
    bot, llm, _ = setup_fixed
    llm.category = "usage"
    llm.answer = answer
    result = bot.agent_run(create(bot, "冷氣保養"), policy="fixed")
    assert result["reply"]["text"] == "" and result["reply"]["citations"] == []
    assert any(note in text for text in result["reply"]["notes"])
    assert llm.calls == 0


def test_fixed_no_public_evidence_skips_draft(setup_fixed, monkeypatch):
    bot, llm, _ = setup_fixed
    llm.category = "usage"
    cid = create(bot, "冷氣保養")
    monkeypatch.setattr(bot.retriever, "search", lambda *args, **kwargs: [])
    result = bot.agent_run(cid, policy="fixed")
    assert llm.drafts == [] and llm.calls == 0
    assert result["reply"]["text"] == ""
    assert result["reply"]["notes"] == ["沒有可引用的公開資料，請由客服撰寫"]


def test_fixed_future_purchase_has_no_warranty_sentence(setup_fixed):
    bot, llm, _ = setup_fixed
    result = bot.agent_run(create(bot, "冷氣保固 2027-01-10 購買"), policy="fixed")
    assert result["reply"]["text"] == llm.answer.text
    assert llm.calls == 0


def write_agent_cases(tmp_path):
    path = tmp_path / "agent.jsonl"
    cases = [
        {"id": "warranty", "question": "QL-W28 冷氣保固 2025-01-10 購買", "urgent": False,
         "gold_public_ids": ["FAQ-119"], "gold_internal_ids": ["INT-P"],
         "warranty_last_day": "2027-01-09"},
        {"id": "urgent", "question": "冷氣插頭冒煙", "urgent": True,
         "gold_public_ids": [], "gold_internal_ids": []},
    ]
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in cases), encoding="utf-8")
    return path


def test_eval_only_agent_fixed_metrics_and_offline_model(tmp_path, monkeypatch, capsys, setup_fixed):
    _, _, kb = setup_fixed
    monkeypatch.setattr(eval_agent, "make_assistant", lambda name: AcAssistant(
        kb_dir=kb, llm_name="offline", as_of=date(2026, 11, 29)))
    ap = write_agent_cases(tmp_path)
    out = tmp_path / "result.json"
    assert eval_agent.main(["--llm", "offline", "--only", "agent", "--agent", str(ap),
                            "--out", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["model"] == "offline" and "customer" not in payload
    fixed = payload["agent"]["rows"][0]["fixed"]
    assert fixed["public_hit"] and fixed["internal_hit"] and fixed["citations_legal"]
    assert fixed["warranty_correct"] and fixed["draft_nonempty"]
    assert fixed["next_action_calls"] == fixed["tool_calls"] == fixed["blocked_calls"] == 0
    assert fixed["program_calls"] == 5 and fixed["latency_ms"] >= 0
    summary = payload["agent"]["summary"]
    assert summary["fixed"].keys() == summary["agent"].keys()
    assert summary["fixed"]["usage"] == "不適用"
    assert payload["agent"]["rows"][1]["fixed"]["urgent_correct"]
    table = capsys.readouterr().out
    assert "| 端別／指標 | 舊流程 | agent | fixed |" in table
    assert "顧客／" not in table


def test_eval_reads_actual_model_from_llm_without_network(tmp_path, monkeypatch, setup_fixed):
    _, _, kb = setup_fixed

    def build(name):
        llm = CountingLLM()
        llm.usage = {"prompt_tokens": 3, "completion_tokens": 2}
        return AcAssistant(kb_dir=kb, llm=llm, as_of=date(2026, 11, 29))

    monkeypatch.setattr(eval_agent, "make_assistant", build)
    payload = eval_agent.evaluate(None, write_agent_cases(tmp_path), "openai", only="agent")
    assert payload["model"] == CountingLLM.model
    usage = payload["agent"]["summary"]["fixed"]["usage"]
    assert usage["tokens"] == {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}


def test_eval_only_customer_does_not_read_agent_input(tmp_path, monkeypatch, capsys, setup_fixed):
    _, _, kb = setup_fixed
    monkeypatch.setattr(eval_agent, "make_assistant", lambda name: AcAssistant(kb_dir=kb))
    cp = tmp_path / "customer.jsonl"
    cp.write_text(json.dumps({"turns": [{"message": "冷氣插頭冒煙"}],
                              "expect": [{"type": "handoff", "safety": True}]}), encoding="utf-8")
    out = tmp_path / "result.json"
    assert eval_agent.main(["--llm", "offline", "--only", "customer", "--customer", str(cp),
                            "--out", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert "agent" not in payload and payload["model"] == "offline"
    assert "fixed" not in payload["customer"]["summary"]
    assert "客服／" not in capsys.readouterr().out
