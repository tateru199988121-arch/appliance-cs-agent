"""AC-01（細粒度鎖解除全域阻塞）與 AC-03（12-Factor 環境變數與 usage 執行緒安全）測試。"""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading
import time

import pytest

from app.ac_llm import AcOfflineLLM
from app.ac_service import AcAssistant
from llm import openai_client
from llm.offline import OfflineLLM
from llm.openai_client import OpenAILLM, build


class _GatedLLM(AcOfflineLLM):
    """在指定顧客訊息進入 classify 或 next_action 時暫停，模擬慢速外部 LLM 呼叫。"""

    def __init__(self, block_on: str, entered: threading.Event, release: threading.Event):
        super().__init__(OfflineLLM())
        self.block_on = block_on
        self.entered = entered
        self.release = release

    def classify(self, text: str):
        if self.block_on == "classify" and "慢請求" in text:
            self.entered.set()
            self.release.wait(timeout=3.0)
        return super().classify(text)

    def next_action(self, role: str, state: dict, tools: list[dict]) -> dict:
        if self.block_on == "next_action" and any("慢請求" in m for m in state.get("messages", [])):
            self.entered.set()
            self.release.wait(timeout=3.0)
        return super().next_action(role, state, tools)


@pytest.mark.parametrize("stage", ["classify", "next_action"])
def test_customer_chat_does_not_block_metrics_or_other_customer(stage):
    """需求推導（AC-01）：
    customer_chat() 執行外部 LLM I/O（分流 classify 與工具迴圈 next_action）時不得持有全域鎖。
    當顧客 A 卡在 LLM 等待（未釋放 release event）期間：
    1. 唯讀 API metrics() 與 agent_cases() 必須立刻回傳（不得等待顧客 A 結束）。
    2. 另一位顧客 B 的 customer_chat() 也必須立刻完成。
    """
    entered = threading.Event()
    release = threading.Event()
    bot = AcAssistant(llm=_GatedLLM(stage, entered, release))
    holder = {}

    def slow_customer():
        holder["result"] = bot.customer_chat(None, "慢請求：冷氣開了很久都不冷")

    worker = threading.Thread(target=slow_customer)
    worker.start()
    try:
        assert entered.wait(timeout=2.0), f"慢請求未進入 {stage}"
        # 顧客 A 仍阻塞於 LLM，此時其他操作必須不需等 release 就立即完成
        t0 = time.perf_counter()
        metrics_done = threading.Event()
        other_done = threading.Event()

        def run_non_blocking():
            bot.metrics()
            bot.agent_cases()
            metrics_done.set()
            res_b = bot.customer_chat(None, "我家除濕機壞了")
            assert res_b["type"] == "answer"
            other_done.set()

        probe = threading.Thread(target=run_non_blocking)
        probe.start()
        assert metrics_done.wait(timeout=0.5), "metrics()/agent_cases() 被 customer_chat 全域鎖阻塞"
        assert other_done.wait(timeout=0.5), "另一顧客的 customer_chat() 被全域鎖阻塞"
        probe.join(timeout=1.0)
        assert (time.perf_counter() - t0) < 0.5
    finally:
        release.set()
        worker.join(timeout=3.0)

    assert holder["result"]["type"] == "ask"


def test_same_conversation_calls_are_serialized():
    """需求推導（AC-01）：
    解除全域鎖後，同一個 conversation_id 的並發呼叫仍必須以 per-conversation 鎖序列化，
    避免對話訊息遺失或輪次計數出現競態（初始 1 輪 + 2 條並發輪 = 3 輪訊息完整保留）。
    """
    class _SlowReplyLLM(AcOfflineLLM):
        def next_action(self, role, state, tools):
            time.sleep(0.05)
            return super().next_action(role, state, tools)

    bot = AcAssistant(llm=_SlowReplyLLM(OfflineLLM()))
    first = bot.customer_chat(None, "冷氣開了很久都不冷")
    cid = first["conversation_id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(bot.customer_chat, cid, "QL-W28")
        f2 = pool.submit(bot.customer_chat, cid, "還是不冷")
        r1 = f1.result(timeout=5.0)
        r2 = f2.result(timeout=5.0)

    assert r1["conversation_id"] == cid
    assert r2["conversation_id"] == cid
    assert len(bot._conversations[cid]["messages"]) == 3


def test_openai_build_reads_os_environ_without_dotenv_file(tmp_path, monkeypatch):
    """需求推導（AC-03 / 12-Factor）：
    在容器或 CI 環境沒有專案 .env 檔時，只要系統環境變數設有 LLM_API_KEY 與 LLM_MODEL，
    build() 必須成功讀取環境變數並建立 OpenAILLM，不要求 .env 檔案存在。
    """
    monkeypatch.setenv("LLM_API_KEY", "env-key-123")
    monkeypatch.setenv("LLM_MODEL", "env-model-v1")
    monkeypatch.setenv("LLM_BASE_URL", "https://env.example.invalid/v1")

    captured = {}

    def fake_openai(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: None)))

    monkeypatch.setattr(openai_client, "OpenAI", fake_openai)
    llm = build(tmp_path / "does-not-exist.env")
    assert llm.model == "env-model-v1"
    assert captured["api_key"] == "env-key-123"
    assert captured["base_url"] == "https://env.example.invalid/v1"


def test_openai_build_os_environ_overrides_dotenv(tmp_path, monkeypatch):
    """需求推導（AC-03 / 12-Factor 優先順序）：
    當系統環境變數與 .env 同時提供設定時，os.environ 必須優先覆蓋 .env；
    環境變數未提供的欄位則回退讀取 .env。
    """
    env_file = tmp_path / "test.env"
    env_file.write_text(
        "LLM_API_KEY=file-key\nLLM_MODEL=file-model\nLLM_BASE_URL=https://file.example.invalid/v1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LLM_API_KEY", "override-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    captured = {}

    def fake_openai(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: None)))

    monkeypatch.setattr(openai_client, "OpenAI", fake_openai)
    llm = build(env_file)
    assert llm.model == "file-model"
    assert captured["api_key"] == "override-key"
    assert captured["base_url"] == "https://file.example.invalid/v1"


def test_openai_usage_is_thread_safe_under_concurrency():
    """需求推導（AC-03）：
    agent_card 會以 ThreadPoolExecutor(max_workers=2) 同時呼叫同一 OpenAILLM 實例，
    usage 累加必須具備執行緒鎖（_usage_lock）保護，並發累加不得遺漏計數。
    """
    llm = OpenAILLM(SimpleNamespace(), "fake-model")
    assert hasattr(llm, "_usage_lock"), "OpenAILLM 應有執行緒鎖保護 usage 統計"

    class _YieldingUsage:
        @property
        def prompt_tokens(self):
            time.sleep(0)
            return 10

        @property
        def completion_tokens(self):
            time.sleep(0)
            return 5

        @property
        def cost(self):
            time.sleep(0)
            return 0.01

    resp = SimpleNamespace(usage=_YieldingUsage())

    def worker():
        for _ in range(200):
            llm._record_usage(resp)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert llm.usage["calls"] == 1600
    assert llm.usage["prompt_tokens"] == 16000
    assert llm.usage["completion_tokens"] == 8000
    assert llm.usage["cost"] == pytest.approx(16.0)
