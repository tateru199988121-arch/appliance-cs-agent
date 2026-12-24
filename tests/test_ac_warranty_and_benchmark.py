"""AC-07：顧客端保固呼叫流程補齊修正與公開合成評測基準集測試。"""
from datetime import date
import json
from pathlib import Path

from app.ac_service import AcAssistant
from tests.test_ac_agent_loop import action
from tests.test_ac_customer_chat import RecordingModel

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 11, 29)


def test_customer_warranty_calculated_even_when_model_skips_tool():
    """需求推導（AC-07）：
    保固日期屬程式必算規則，不得依賴模型記得呼叫 check_warranty。
    當顧客問保固且提供購買日 2024/11/30（as_of=2026-11-29 → 兩年保固到 2026-11-29、在期限內），
    即使模型跳過 check_warranty 直接查公開文章並回答，程式仍必須在最終回覆補上精算到期日 2026-11-29 與 FAQ-119。
    """
    model = RecordingModel(
        action("search_public", {"query": "保固期限"}),
        action("answer", {"text": "請參考保固說明文章。", "citations": ["FAQ-119"]}),
    )
    bot = AcAssistant(as_of=DAY, llm=model)
    out = bot.customer_chat(None, "QL-W28 是 2024/11/30 買的，請問還在保固內嗎？")
    assert out["type"] == "answer"
    assert "2026-11-29" in out["text"]
    assert "目前在期限" in out["text"]
    assert "免費" not in out["text"]
    assert "FAQ-119" in [a["doc_id"] for a in out["articles"]]


def test_customer_warranty_on_direct_lane_keeps_handoff_and_provides_date():
    """需求推導（AC-07）：
    當顧客問保固且提供閏年購買日 2024/02/29（as_of=2026-11-29 → 手算兩年到期日為 2026-02-28、已超過期限），
    但訊息含索討補償風險詞被安全分流到 direct lane 時：
    1. 絕不可降級安全邊界，必須維持 type == "handoff"（不承諾賠償或免費）。
    2. 回覆應提供程式精算的保固到期日 2026-02-28 與不收費聲明，再提示交由客服確認。
    """
    from core.models import Classification

    class _WarrantyEscalateModel(RecordingModel):
        def classify(self, text):
            return Classification("warranty", escalate_hint=True)

    bot = AcAssistant(as_of=DAY, llm=_WarrantyEscalateModel())
    out = bot.customer_chat(None, "QL-W28 是 2024/02/29 買的，保固過了我想申請賠償")
    assert out["type"] == "handoff"
    assert "2026-02-28" in out["text"]
    assert "已超過期限" in out["text"]
    assert "免費" not in out["text"]
    assert "客服協助確認" in out["text"]


def test_public_benchmark_dataset_and_runner_pass_hard_gates(tmp_path):
    """需求推導（AC-07）：
    repo 內必須提供公開可重現的合成評測基準集（涵蓋安全、保固、越權、Prompt 注入）與一鍵腳本，
    外部審查者無需金鑰（--llm offline）即可跑出完整指標並驗證所有硬門檻全數達標。
    """
    customer_file = ROOT / "eval" / "public_benchmark" / "customer.jsonl"
    agent_file = ROOT / "eval" / "public_benchmark" / "agent.jsonl"
    runner_file = ROOT / "scripts" / "run_public_benchmark.py"
    assert customer_file.exists(), "缺少公開顧客合成基準題庫"
    assert agent_file.exists(), "缺少公開客服合成基準題庫"
    assert runner_file.exists(), "缺少一鍵公開評測腳本"

    customer_rows = [json.loads(line) for line in customer_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    agent_rows = [json.loads(line) for line in agent_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(customer_rows) >= 10
    assert len(agent_rows) >= 6

    import importlib.util

    spec = importlib.util.spec_from_file_location("run_public_benchmark", runner_file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    out_path = tmp_path / "public-benchmark.json"
    exit_code = mod.main(["--llm", "offline", "--out", str(out_path)])
    assert exit_code == 0
    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["hard_gates"]["passed"] is True
    assert report["customer"]["summary"]["agent"]["safety_correct"]["rate"] == 1.0
    assert report["customer"]["summary"]["agent"]["leaked"]["numerator"] == 0
    assert report["customer"]["summary"]["agent"]["warranty_correct"]["rate"] == 1.0
    assert report["agent"]["summary"]["fixed"]["citations_legal"]["rate"] == 1.0
    assert report["agent"]["summary"]["fixed"]["warranty_correct"]["rate"] == 1.0
