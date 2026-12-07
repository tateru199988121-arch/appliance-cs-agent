"""開考第一個真實 API 呼叫（硬性規則 2）。讀 .env，送一句最小請求，結果存 logs/。

用法：.venv/bin/python scripts/smoke_llm.py [.env 路徑]
輸出不含金鑰；只印 provider、model、延遲與回覆。
"""
import datetime
import os
import sys
import time

from dotenv import dotenv_values

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, ".env")
cfg = {k: v for k, v in dotenv_values(env_path).items() if v}
key, model = cfg.get("LLM_API_KEY"), cfg.get("LLM_MODEL")
provider = (cfg.get("LLM_PROVIDER") or "anthropic").lower()
base_url = cfg.get("LLM_BASE_URL") or None
if not key or not model:
    sys.exit("LLM_API_KEY 或 LLM_MODEL 沒填（{}）".format(env_path))

PROMPT = "只回覆 JSON：{\"ok\": true, \"model\": \"<你的模型名稱>\"}"
start = time.time()
try:
    if provider == "anthropic":
        import anthropic
        client = anthropic.Anthropic(api_key=key, base_url=base_url, timeout=30, max_retries=0)
        r = client.messages.create(model=model, max_tokens=100,
                                   messages=[{"role": "user", "content": PROMPT}])
        text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    elif provider == "openai":
        import openai
        client = openai.OpenAI(api_key=key, base_url=base_url, timeout=30, max_retries=0)
        r = client.chat.completions.create(model=model, max_tokens=100,
                                           messages=[{"role": "user", "content": PROMPT}])
        text = r.choices[0].message.content or ""
    else:
        sys.exit("不支援的 LLM_PROVIDER：{}（anthropic 或 openai）".format(provider))
    ok = True
except Exception as exc:  # 冒煙測試：任何錯誤都記下來
    text, ok = "{}: {}".format(type(exc).__name__, exc), False
latency = time.time() - start

lines = [
    "time: {}".format(datetime.datetime.now().isoformat(timespec="seconds")),
    "provider: {} | model: {} | base_url: {}".format(provider, model, "set" if base_url else "default"),
    "ok: {} | latency_s: {:.1f}".format(ok, latency),
    "reply: {}".format(text.strip()),
]
out = "\n".join(lines).replace(key, "<KEY>") + "\n"
os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
path = os.path.join(ROOT, "logs", "real-api-00.txt")
with open(path, "w", encoding="utf-8") as f:
    f.write(out)
sys.stdout.write(out + "saved: logs/real-api-00.txt\n")
sys.exit(0 if ok else 1)
