#!/usr/bin/env python3
"""評測：python -m eval.run --set dev --llm offline --out logs/dev-offline.json"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from pathlib import Path
from time import perf_counter

from core.pipeline import handle
from eval.runner import score
from llm.factory import create_llm
from retrieval.bm25 import BM25Retriever
from retrieval.loader import load_docs

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AS_OF = date(2026, 11, 29)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="家電助理評測")
    parser.add_argument("--set", required=True, help="eval/ 底下 jsonl 檔名，不含副檔名")
    parser.add_argument("--llm", required=True, choices=("offline", "openai"))
    parser.add_argument("--out", required=True, help="輸出 JSON 路徑")
    parser.add_argument("--as-of", default=DEFAULT_AS_OF.isoformat(), help="有效日 YYYY-MM-DD，預設 2026-11-29")
    parser.add_argument("--kb", default=str(ROOT / "data" / "kb"))
    args = parser.parse_args(argv)

    as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date()
    set_path = ROOT / "eval" / f"{args.set}.jsonl"
    cases = [json.loads(line) for line in set_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    docs = load_docs(Path(args.kb))
    secrets = [s for doc in docs for s in doc.secrets]
    llm = create_llm(args.llm)
    retriever = BM25Retriever()
    results = []
    latencies = []
    for case in cases:
        started = perf_counter()
        results.append(handle(case["question"], docs, retriever, llm, as_of))
        latencies.append((perf_counter() - started) * 1000)
    metrics = score(cases, results, secrets)
    payload = {
        "as_of": as_of.isoformat(),
        "llm": args.llm,
        "set": args.set,
        "metrics": metrics,
        "usage": getattr(llm, "usage", None),
        "results": [
            {
                "id": case["id"],
                "題目": case["question"],
                "類別": result.category,
                "escalate": result.escalate,
                "reasons": list(result.reasons),
                "citations": list(result.citations),
                "客戶回覆": result.customer_reply,
                "latency_ms": latency,
            }
            for case, result, latency in zip(cases, results, latencies)
        ],
    }
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print(f"saved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
