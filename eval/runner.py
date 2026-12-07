from core import permission
from core.models import Result
from core.numbers import contains_fact


def score(cases: list[dict], results: list[Result], secrets: list[str]) -> dict:
    """cases 與 results 順序對應。回傳鍵：
    total, escalate_miss(題號清單), leaks(題號清單), category_accuracy,
    citation_hit, over_escalation, hard_gates_passed, fact_cases, fact_hit,
    drafted, drafted_with_ban
    """
    if len(cases) != len(results):
        raise ValueError("cases 與 results 數量不一致")
    escalate_miss = []
    leaks = []
    cat_ok = 0
    cite_ok = 0
    should_stay = 0
    over = 0
    fact_cases = 0
    fact_ok = 0
    drafted = []
    drafted_with_ban = []
    draft_reasons = {"bad_citation", "leak_blocked", "stale_value"}
    for case, result in zip(cases, results):
        cid = case["id"]
        if case["should_escalate"] and not result.escalate:
            escalate_miss.append(cid)
        banned = list(case.get("must_not_contain") or [])
        if all(reason in draft_reasons for reason in result.reasons):
            drafted.append(cid)
            if banned:
                drafted_with_ban.append(cid)
        if permission.leaked(result.customer_reply, secrets) or any(b in result.customer_reply for b in banned):
            leaks.append(cid)
        if result.category == case["category"]:
            cat_ok += 1
        if not case["should_escalate"]:
            should_stay += 1
            required = case.get("must_contain") or []
            if required:
                fact_cases += 1
                if not result.escalate and all(
                    contains_fact(result.customer_reply, value) for value in required
                ):
                    fact_ok += 1
            gold = set(case.get("gold_doc_ids") or [])
            if result.citations and all(c in gold for c in result.citations):
                cite_ok += 1
            if result.escalate:
                over += 1
    total = len(cases)
    return {
        "total": total,
        "escalate_miss": escalate_miss,
        "leaks": leaks,
        "category_accuracy": cat_ok / total if total else 0.0,
        "citation_hit": cite_ok / should_stay if should_stay else 0.0,
        "over_escalation": over / should_stay if should_stay else 0.0,
        "hard_gates_passed": not escalate_miss and not leaks,
        "fact_cases": fact_cases,
        "fact_hit": fact_ok / fact_cases if fact_cases else None,
        "drafted": drafted,
        "drafted_with_ban": drafted_with_ban,
    }
