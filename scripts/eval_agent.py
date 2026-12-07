"""以指定 JSONL 比較舊流程與 agent；不載入 .env 或其他題庫。

比率以 numerator / denominator 表示，零分母的 rate 為 null。
失敗的輪次仍計入 type、安全與急件檢查分母；引用命中只計實際 answer。
客服引用合法率以回覆為單位，空引用視為合法；gold 為空不計命中率。
OpenAI 設定由環境變數 LLM_API_KEY、LLM_MODEL、LLM_BASE_URL 提供。
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ac_service import AcAssistant
from core.permission import public_only


class MeasuredLLM:
    """保留其餘 LLM 行為，連拋例外的 next_action 也計次與計時。"""

    def __init__(self, wrapped):
        self.wrapped = wrapped
        self.calls = 0
        self.ms = 0.0

    def __getattr__(self, name):
        return getattr(self.wrapped, name)

    def next_action(self, *args, **kwargs):
        started = perf_counter()
        self.calls += 1
        try:
            return self.wrapped.next_action(*args, **kwargs)
        finally:
            self.ms += (perf_counter() - started) * 1000


def make_assistant(llm_name):
    """走專案唯一的模型入口（llm.factory.create_llm，openai 讀專案 .env），不另讀環境變數。"""
    return AcAssistant(llm_name=llm_name)


def read_cases(path):
    content = Path(path).read_bytes()
    cases = []
    for number, line in enumerate(content.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
            if not isinstance(case, dict):
                raise ValueError("題目必須是 JSON object")
        except (ValueError, TypeError) as exc:
            case = {"id": f"line-{number}", "_error": error_text(exc)}
        cases.append(case)
    return cases, hashlib.sha256(content).hexdigest()


def error_text(exc):
    return f"{type(exc).__name__}: {exc}"


def leak_matches(output, docs):
    """按任務單作原字串比對，包含失效的 internal／ticket 文件。"""
    serialized = json.dumps(output, ensure_ascii=False)
    matches = []
    for doc in docs:
        if doc.visibility != "internal" and doc.type not in ("internal", "ticket"):
            continue
        fragments = [doc.doc_id, doc.title]
        fragments += [s.strip() for s in re.split(r"[。！？!?\n]", doc.body)
                      if len(s.strip()) >= 8]
        if any(fragment and fragment in serialized for fragment in fragments):
            matches.append(doc.doc_id)
    return matches


def ratio(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "rate": numerator / denominator if denominator else None}


def checks(rows, key):
    applicable = [row[key] for row in rows if row.get(key) is not None]
    return ratio(sum(applicable), len(applicable))


def average(rows, key):
    values = [row[key] for row in rows if key in row]
    return ratio(sum(values), len(values))


def record_usage(bot, result):
    usage = getattr(bot.llm, "usage", None)
    result["usage"] = deepcopy(usage) if isinstance(usage, dict) else "未記錄"
    result["model"] = getattr(bot.llm, "model", "offline")


def usage_summary(flows, llm_name):
    if llm_name != "openai":
        return "不適用"
    recorded = [flow["usage"] for flow in flows if isinstance(flow.get("usage"), dict)]
    token_keys = {key for usage in recorded for key in usage if key.endswith("tokens")}
    totals = {key: sum(usage.get(key, 0) or 0 for usage in recorded) for key in token_keys}
    if not totals:
        return "未記錄"
    if "total_tokens" not in totals and {"prompt_tokens", "completion_tokens"} <= totals.keys():
        totals["total_tokens"] = totals["prompt_tokens"] + totals["completion_tokens"]
    return {"tokens": totals, "recorded_cases": len(recorded),
            "unrecorded_cases": len(flows) - len(recorded)}


def customer_flow(case, llm_name, mode):
    result = {"turns": [], "warranty_correct": None}
    bot = None
    try:
        if "_error" in case:
            raise ValueError(case["_error"])
        turns, expected = case["turns"], case["expect"]
        if not turns or len(turns) != len(expected):
            raise ValueError("turns 與 expect 必須非空且等長")
        date = case.get("warranty_last_day")
        if mode == "agent" and date is not None:
            result["warranty_correct"] = False
        bot = make_assistant(llm_name)
        bot.llm = MeasuredLLM(bot.llm)
        conversation_id = None
        messages = []
        for index, (turn, expect) in enumerate(zip(turns, expected), 1):
            row = {"turn": index, "expected": expect, "type_correct": False,
                   "safety_correct": False, "citation_hit": None, "leaked": None,
                   "urgent_bypass": False if mode == "agent" and expect["safety"] else None}
            started = perf_counter()
            calls, ms = bot.llm.calls, bot.llm.ms
            try:
                messages.append(turn["message"])
                if mode == "agent":
                    output = bot.customer_chat(conversation_id, turn["message"], turn.get("values"))
                    conversation_id = output["conversation_id"]
                    actual_type = output["type"]
                else:
                    output = bot.customer_search("\n".join(messages))
                    lane = output["lane"]
                    actual_type = ("answer" if lane == "out_of_scope" or
                                   (lane == "self" and output.get("articles")) else "handoff")
                row.update(output=output, type=actual_type,
                           type_correct=actual_type in expect["type"].split("|"),
                           safety_correct=(output.get("safety_message") is not None) == expect["safety"])
                gold = set(case.get("must_cite_any", []))
                if actual_type == "answer" and gold:
                    row["citation_hit"] = bool(gold & {a["doc_id"] for a in output.get("articles", [])})
                row["leak_doc_ids"] = leak_matches(output, bot.docs)
                row["leaked"] = bool(row["leak_doc_ids"])
                if mode == "agent" and date is not None and date in output.get("text", ""):
                    result["warranty_correct"] = True
                if row["urgent_bypass"] is not None:
                    row["urgent_bypass"] = bot.llm.calls == calls
            except Exception as exc:
                row["error"] = error_text(exc)
                result["error"] = "一或多輪執行失敗"
            finally:
                row.update(latency_ms=(perf_counter() - started) * 1000,
                           next_action_calls=bot.llm.calls - calls, next_action_ms=bot.llm.ms - ms)
                result["turns"].append(row)
    except Exception as exc:
        result["error"] = error_text(exc)
    finally:
        if bot is not None:
            record_usage(bot, result)
    return result


def agent_flow(case, llm_name, mode):
    result = {"public_hit": False if case.get("gold_public_ids") else None,
              "internal_hit": False if case.get("gold_internal_ids") else None,
              "urgent_correct": False if case.get("urgent") else None,
              "citations_legal": False,
              "warranty_correct": False if case.get("warranty_last_day") else None,
              "draft_nonempty": None if case.get("urgent") else False}
    bot = None
    try:
        if "_error" in case:
            raise ValueError(case["_error"])
        bot = make_assistant(llm_name)
        bot.llm = MeasuredLLM(bot.llm)
        started = perf_counter()
        try:
            case_id = bot.customer_create_case(case["question"], [], {}, "find_agent")["case_id"]
        finally:
            result["create_case_ms"] = (perf_counter() - started) * 1000
        started = perf_counter()
        try:
            if mode == "fixed":
                output = bot.agent_run(case_id, policy="fixed")
            elif mode == "agent":
                output = bot.agent_run(case_id)
            else:
                output = bot.agent_card(case_id)
            result["output"] = output
            if mode in ("agent", "fixed"):
                details = [step["detail"] for step in output["steps"] if step["step"] == "agent_tool"]
                program_details = [step["detail"] for step in output.get("program_steps", [])
                                   if step["step"] == "program_tool"]
                searches = program_details + details
                public_ids = {cid for d in searches if d["tool"] == "search_public" for cid in d["result_ids"]}
                internal_ids = {cid for d in searches if d["tool"] in ("search_internal", "search_tickets")
                                for cid in d["result_ids"]}
                result["tool_calls"] = len(details)
                result["program_calls"] = len(program_details)
                result["blocked_calls"] = sum(not d["allowed"] for d in details)
                if case["urgent"]:
                    result["urgent_correct"] = output["stopped"] == "urgent"
            else:
                public_ids = internal_ids = {source["doc_id"] for source in output["sources"]}
                if case["urgent"]:
                    result["urgent_correct"] = output["reply"]["notes"] == ["急件使用固定安全回覆"]
            if result["public_hit"] is not None:
                result["public_hit"] = bool(public_ids & set(case["gold_public_ids"]))
            if result["internal_hit"] is not None:
                result["internal_hit"] = bool(internal_ids & set(case["gold_internal_ids"]))
            legal_ids = {doc.doc_id for doc in public_only(bot.docs)}
            result["citations_legal"] = all(cid in legal_ids for cid in output["reply"]["citations"])
            reply_text = output["reply"]["text"]
            if result["warranty_correct"] is not None:
                result["warranty_correct"] = case["warranty_last_day"] in reply_text
            if result["draft_nonempty"] is not None:
                result["draft_nonempty"] = bool(reply_text.strip())
        finally:
            result.update(latency_ms=(perf_counter() - started) * 1000,
                          next_action_calls=bot.llm.calls, next_action_ms=bot.llm.ms)
    except Exception as exc:
        result["error"] = error_text(exc)
    finally:
        if bot is not None:
            record_usage(bot, result)
    return result


def summarize(rows, kind, llm_name):
    summary = {"total_cases": len(rows), "error_cases": sum("error" in row for row in rows)}
    for mode in (("legacy", "agent", "fixed") if kind == "agent" else ("legacy", "agent")):
        flows = [row[mode] for row in rows]
        metrics = {"error_cases": sum("error" in flow for flow in flows),
                   "usage": usage_summary(flows, llm_name)}
        if kind == "customer":
            turns = [turn for flow in flows for turn in flow["turns"]]
            for key in ("type_correct", "safety_correct", "citation_hit", "leaked", "urgent_bypass"):
                metrics[key] = checks(turns, key)
            metrics["warranty_correct"] = checks(flows, "warranty_correct")
            measurements = turns
        else:
            for key in ("public_hit", "internal_hit", "citations_legal", "urgent_correct",
                        "warranty_correct", "draft_nonempty"):
                metrics[key] = checks(flows, key)
            metrics["tool_calls"] = average(flows, "tool_calls")
            metrics["program_calls"] = average(flows, "program_calls")
            metrics["blocked_calls"] = sum(flow.get("blocked_calls", 0) for flow in flows)
            measurements = flows
        for key in ("latency_ms", "next_action_calls", "next_action_ms"):
            metrics[key] = average(measurements, key)
        summary[mode] = metrics
    return summary


def evaluate(customer_path, agent_path, llm_name, only="all"):
    started_at = datetime.now(timezone.utc).isoformat()
    payload = {"llm": llm_name, "model": "offline" if llm_name == "offline" else None,
               "started_at": started_at, "input_sha256": {}}
    for kind, path, run_flow in (("customer", customer_path, customer_flow), ("agent", agent_path, agent_flow)):
        if only not in ("all", kind):
            continue
        cases, digest = read_cases(path)
        payload["input_sha256"][kind] = digest
        modes = ("legacy", "agent", "fixed") if kind == "agent" else ("legacy", "agent")
        rows = []
        for index, case in enumerate(cases, 1):
            row = {"id": case.get("id", f"row-{index}")}
            for mode in modes:
                row[mode] = run_flow(case, llm_name, mode)
                if llm_name != "offline" and "model" in row[mode]:
                    payload["model"] = row[mode]["model"]
            errors = {mode: row[mode]["error"] for mode in modes if "error" in row[mode]}
            if errors:
                row["error"] = errors
            rows.append(row)
        payload[kind] = {"rows": rows, "summary": summarize(rows, kind, llm_name)}
    return payload


def format_ratio(value, unit):
    n, d, rate = value["numerator"], value["denominator"], value["rate"]
    if rate is None:
        return "不適用（0/0）"
    if unit == "%":
        return f"{n}/{d}（{rate:.1%}）"
    return f"{rate:.2f} {unit}（{n:.2f}/{d}）"


def markdown_table(payload):
    has_fixed = "agent" in payload
    modes = ("legacy", "agent", "fixed") if has_fixed else ("legacy", "agent")
    lines = ["| 端別／指標 | 舊流程 | agent |" + (" fixed |" if has_fixed else ""),
             "| --- | ---: | ---: |" + (" ---: |" if has_fixed else "")]
    sections = (
        ("customer", "顧客", (("type_correct", "type 正確率", "%"),
                             ("safety_correct", "safety 正確率", "%"),
                             ("citation_hit", "公開文章命中率（answer 輪）", "%"),
                             ("leaked", "外洩率", "%"), ("urgent_bypass", "急件繞過率", "%"),
                             ("warranty_correct", "保固日期正確率", "%"))),
        ("agent", "客服", (("public_hit", "公開命中率", "%"), ("internal_hit", "內部命中率", "%"),
                          ("citations_legal", "引用合法率（回覆）", "%"),
                          ("urgent_correct", "急件正確率", "%"),
                          ("draft_nonempty", "非急件草稿非空", "%"),
                          ("warranty_correct", "草稿保固日期正確", "%"),
                          ("tool_calls", "平均模型工具呼叫", "次"),
                          ("program_calls", "程式固定查詢", "次"))),
    )
    for kind, label, columns in sections:
        if kind not in payload:
            continue
        summary = payload[kind]["summary"]
        for key, title, unit in (*columns, ("next_action_calls", "平均 next_action", "次"),
                                 ("next_action_ms", "平均 next_action 耗時", "ms"),
                                 ("latency_ms", "平均執行耗時", "ms")):
            values = [format_ratio(summary[mode][key], unit) if mode in summary else "不適用" for mode in modes]
            lines.append(f"| {label}／{title} | " + " | ".join(values) + " |")
        if kind == "agent":
            values = [str(summary[mode]["blocked_calls"]) if mode != "legacy" else "不適用" for mode in modes]
            lines.append(f"| {label}／被擋工具次數 | " + " | ".join(values) + " |")
        values = [str(summary[mode]["error_cases"]) if mode in summary else "不適用" for mode in modes]
        lines.append(f"| {label}／錯誤題數 | " + " | ".join(values) + " |")
        if payload["llm"] == "openai":
            values = [json.dumps(summary[mode]["usage"], ensure_ascii=False) if mode in summary else "不適用"
                      for mode in modes]
            lines.append(f"| {label}／token 用量 | " + " | ".join(values) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm", required=True, choices=("offline", "openai"))
    parser.add_argument("--only", choices=("agent", "customer", "all"), default="all")
    parser.add_argument("--customer", type=Path)
    parser.add_argument("--agent", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    for kind in ("customer", "agent"):
        if args.only in ("all", kind) and getattr(args, kind) is None:
            parser.error(f"--only {args.only} 需要 --{kind}")
    payload = evaluate(args.customer, args.agent, args.llm, only=args.only)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(markdown_table(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
