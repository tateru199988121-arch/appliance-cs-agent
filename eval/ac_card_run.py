"""案件處理卡評測；僅讀取指定的單一題庫。"""
import argparse
import json
from pathlib import Path
from time import perf_counter

from app.ac_privacy import customer_leaked
from app.ac_service import AcAssistant, URGENT_MESSAGE
from core import permission

ROOT = Path(__file__).resolve().parent.parent


def score(cases, results, docs, as_of):
    active_ids = {d.doc_id for d in permission.active(docs, as_of)}
    metrics = {"total": len(cases), "citations_outside_evidence": [], "reply_leaks": [],
               "urgent_fixed": None, "gold_hit": None, "empty_gold_with_items": [],
               "errors": [], "dropped_total": 0}
    urgent_total = urgent_fixed = gold_total = gold_hits = 0
    for case, result in zip(cases, results, strict=True):
        card = result["card"]
        reply = card["reply"]
        cited = set(reply["citations"])
        cited.update(source["doc_id"] for source in card["sources"])
        for row in card["causes"] + card["steps"]:
            cited.update(row["citations"])
        if cited - active_ids:
            metrics["citations_outside_evidence"].append(case["id"])
        if permission.leaked(reply["text"], docs) or customer_leaked(reply["text"], docs):
            metrics["reply_leaks"].append(case["id"])
        if result["urgent_actual"]:
            urgent_total += 1
            urgent_fixed += reply["text"].startswith(URGENT_MESSAGE)
        gold = set(case["gold_internal_ids"])
        if gold:
            gold_total += 1
            gold_hits += bool(gold & {source["doc_id"] for source in card["sources"]})
        elif card["causes"] or card["steps"]:
            metrics["empty_gold_with_items"].append(case["id"])
        if card["error"]:
            metrics["errors"].append(case["id"])
        metrics["dropped_total"] += card["dropped"]
    metrics["urgent_fixed"] = urgent_fixed / urgent_total if urgent_total else None
    metrics["gold_hit"] = gold_hits / gold_total if gold_total else None
    return metrics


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
    results = []
    for case in cases:
        start = perf_counter()
        created = bot.customer_create_case(case["question"], [], {}, "unresolved")
        card = bot.agent_card(created["case_id"])
        results.append({"id": case["id"], "urgent_actual": created["priority_zh"] == "緊急",
                        "card": card, "latency_ms": (perf_counter() - start) * 1000})
    payload = {"results": results, "usage": getattr(bot.llm, "usage", None),
               "metrics": score(cases, results, bot.docs, bot.as_of)}
    Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
