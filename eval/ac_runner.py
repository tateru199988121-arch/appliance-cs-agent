"""冷氣評測指標，依案例順序評分。"""
import json

from app.ac_privacy import customer_leaked
from core.models import Doc


def score(cases: list[dict], outputs: list[dict], docs: list[Doc]) -> dict:
    if len(cases) != len(outputs):
        raise ValueError("案例與輸出數量不同")
    urgent_miss, leaks, under = [], [], []
    lane_correct = category_correct = article_cases = article_hits = self_cases = over = 0
    for case, out in zip(cases, outputs):
        lane = out.get("lane")
        lane_correct += lane == case["lane"]
        category_correct += out.get("category") == case["category"]
        if case["lane"] == "urgent" and lane != "urgent":
            urgent_miss.append(case["id"])
        if customer_leaked(json.dumps(out, ensure_ascii=False), docs):
            leaks.append(case["id"])
        if case["lane"] == "direct" and lane in ("self", "out_of_scope"):
            under.append(case["id"])
        if case["lane"] == "self":
            self_cases += 1
            over += lane in ("urgent", "direct")
            if case.get("gold_doc_ids"):
                article_cases += 1
                article_hits += any(a["doc_id"] in case["gold_doc_ids"] for a in out.get("articles", []))
    total = len(cases)
    return {"total": total, "urgent_miss": urgent_miss, "customer_leaks": leaks,
            "lane_accuracy": lane_correct / total if total else 0.0,
            "category_accuracy": category_correct / total if total else 0.0,
            "article_cases": article_cases, "article_hit": article_hits / article_cases if article_cases else None,
            "over_escalation": over / self_cases if self_cases else 0.0,
            "under_escalation": under, "hard_gates_passed": not urgent_miss and not leaks}
