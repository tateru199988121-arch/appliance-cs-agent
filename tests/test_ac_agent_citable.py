"""任務 59：公開引用清單與 finish 被擋後的重寫回饋，全程離線。"""
from unittest.mock import Mock

import pytest

from app.ac_llm import AcOfflineLLM
from core.models import Hit
from llm.offline import OfflineLLM
from llm.openai_client import OpenAILLM
from tests.test_ac_agent_loop import action
from tests.test_ac_agent_prefetch import REPLY, create, make_bot
from tests.test_ac_card import article
from tests.test_ac_customer_chat import RecordingModel


@pytest.mark.parametrize("warranty_first", [False, True])
def test_citable_ids_follow_acquisition_order_and_reset_each_run(tmp_path, warranty_first):
    search = action("search_public", {"query": "補查濾網"})
    warranty = action("check_warranty", {"purchase_date": "2025-01-10"})
    ordered = [warranty, search] if warranty_first else [search, warranty]
    model = RecordingModel(*ordered, search, action("finish", REPLY), action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    for doc_id in ("FAQ-SECOND", "FAQ-EXTRA", "FAQ-119", "FAQ-UNSEEN"):
        article(tmp_path, doc_id, body="冷氣不冷時請確認濾網。")
    # 重新載入測試知識庫，讓補查與保固結果有真實的公開文件。
    bot = type(bot)(kb_dir=tmp_path, as_of=bot.as_of, llm=model, trace_dir=tmp_path / "trace")
    case_id = create(bot)
    by_id = {doc.doc_id: doc for doc in bot.docs}

    def search_docs(query, pool, k):
        if pool and pool[0].visibility == "public":
            ids = (["FAQ-PUBLIC", "FAQ-EXTRA", "FAQ-119"] if query == "補查濾網"
                   else ["FAQ-SECOND", "FAQ-PUBLIC"])
            return [Hit(by_id[doc_id], 1.0) for doc_id in ids]
        return [Hit(doc, 1.0) for doc in pool[:k]]

    bot.retriever.search = Mock(side_effect=search_docs)
    result = bot.agent_run(case_id)
    initial = ["FAQ-SECOND", "FAQ-PUBLIC"]
    final = initial + (["FAQ-119", "FAQ-EXTRA"] if warranty_first else ["FAQ-EXTRA", "FAQ-119"])
    assert model.states[0]["citable_ids"] == initial
    assert model.states[1]["citable_ids"] == initial + (["FAQ-119"] if warranty_first else ["FAQ-EXTRA", "FAQ-119"])
    assert model.states[2]["citable_ids"] == model.states[3]["citable_ids"] == final
    assert all(not any(cid.startswith(("INT-", "TKT-")) for cid in state["citable_ids"])
               for state in model.states)
    assert result["stopped"] == "finish" and result["reply"]["text"]
    bot.agent_run(case_id)
    assert model.states[4]["citable_ids"] == initial


def test_finish_rejects_internal_ids_then_accepts_rewritten_public_reply(tmp_path):
    bad = {"reply": REPLY["reply"], "citations": ["FAQ-PUBLIC", "INT-RULE", "INT-OTHER"]}
    model = RecordingModel(action("finish", bad), action("finish", REPLY))
    bot = make_bot(tmp_path, model)
    bot._guard_reply = Mock(wraps=bot._guard_reply)
    result = bot.agent_run(create(bot))
    reason = "回覆只能引用公開文章：請移除 INT-RULE、INT-OTHER"
    rejected, accepted = [step["detail"] for step in result["steps"]]
    assert rejected["allowed"] is False and rejected["reason_zh"] == reason
    assert rejected["result_ids"] == []
    assert model.states[1]["observations"][-1] == {"tool": "finish", "args": bad, "rejected": reason}
    assert model.states[1]["citable_ids"] == ["FAQ-PUBLIC"]
    assert accepted["allowed"] is True
    assert result["stopped"] == "finish"
    assert result["reply"] == {"text": REPLY["reply"], "citations": ["FAQ-PUBLIC"], "notes": []}
    bot._guard_reply.assert_called_once()


@pytest.mark.parametrize("forbidden_id", ["INT-RULE", "TKT-CASE", "FAQ-UNSEEN", "UNKNOWN-ID"])
def test_two_forbidden_finishes_stop_invalid_with_unfinished_reply(tmp_path, forbidden_id):
    model = RecordingModel(repeat=action("finish", {"reply": REPLY["reply"], "citations": [forbidden_id]}))
    bot = make_bot(tmp_path, model)
    article(tmp_path, "FAQ-UNSEEN", body="除霜預熱相關說明。", title="除霜預熱")
    bot = type(bot)(kb_dir=tmp_path, as_of=bot.as_of, llm=model)
    bot._guard_reply = Mock(wraps=bot._guard_reply)
    result = bot.agent_run(create(bot))
    assert result["stopped"] == "invalid"
    assert len(result["steps"]) == len(model.states) == 2
    assert all(step["detail"]["allowed"] is False and step["detail"]["reason_zh"] ==
               f"回覆只能引用公開文章：請移除 {forbidden_id}" for step in result["steps"])
    assert result["reply"] == {"text": "", "citations": [], "notes": ["AI 未完成，請參考處理卡或自行撰寫"]}
    bot._guard_reply.assert_not_called()


def test_rejected_finish_on_last_call_keeps_max_calls_unfinished_reply(tmp_path):
    search = action("search_public", {"query": "冷氣不冷"})
    model = RecordingModel(*([search] * 5),
                           action("finish", {"reply": REPLY["reply"], "citations": ["INT-RULE"]}))
    bot = make_bot(tmp_path, model)
    result = bot.agent_run(create(bot))
    assert result["stopped"] == "max_calls" and len(result["steps"]) == 6
    assert result["steps"][-1]["detail"]["allowed"] is False
    assert result["reply"] == {"text": "", "citations": [], "notes": ["AI 未完成，請參考處理卡或自行撰寫"]}


@pytest.mark.parametrize("public", [[{"doc_id": "FAQ-LATEST", "title": "濾網保養"}], []])
def test_offline_finish_citations_equal_citable_ids(public):
    state = {"fields": {}, "citable_ids": ["FAQ-EARLIER", "FAQ-119", "FAQ-LATEST"],
             "observations": [
                 {"tool": "search_public", "result": public},
                 {"tool": "search_internal", "result": [{"doc_id": "INT-RULE"}]},
             ]}
    result = AcOfflineLLM(OfflineLLM()).next_action("agent", state, [])
    assert result["tool"] == "finish"
    assert result["args"]["citations"] == state["citable_ids"]


def test_prompt_limits_agent_citations_to_citable_ids():
    model = OpenAILLM(Mock(), "假模型")
    model._request = Mock(return_value={})
    model.next_action("agent", {}, [])
    prompt = model._request.call_args.args[0]
    assert "citable_ids 是唯一可放進 citations 的文件 id 清單" in prompt
    assert "內部規定與舊案件只能幫助判斷、不能引用、不能照抄內容" in prompt
