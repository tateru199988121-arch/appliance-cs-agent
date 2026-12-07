"""冷氣評測 CLI；只載入使用者指定的單一題庫。"""
import argparse
import json
from pathlib import Path
from time import perf_counter

from app.ac_service import AcAssistant
from eval.ac_runner import score

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", required=True)
    parser.add_argument("--llm", choices=("offline", "openai"), default="offline")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    name = args.set
    if not name or name in (".", "..") or "/" in name or "\\" in name or Path(name).name != name:
        raise ValueError("題庫只能使用 eval 目錄內檔名")
    if not name.endswith(".jsonl"):
        name += ".jsonl"
    directory = (ROOT / "eval").resolve()
    source = (directory / name).resolve()
    if source.parent != directory:
        raise ValueError("題庫不可跳脫 eval 目錄")
    cases = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
    bot = AcAssistant(llm_name=args.llm)
    outputs, results = [], []
    for case in cases:
        start = perf_counter()
        out = dict(bot.customer_search(case["question"]))
        out["category"] = bot.triage(case["question"]).category
        latency = (perf_counter() - start) * 1000
        outputs.append(out)
        results.append({"id": case["id"], "question": case["question"], "lane": out["lane"],
                        "category": out["category"], "articles": [a["doc_id"] for a in out["articles"]], "latency_ms": latency})
    payload = {"metrics": score(cases, outputs, bot.docs), "usage": getattr(bot.llm, "usage", None), "results": results}
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
