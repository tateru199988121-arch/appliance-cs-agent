"""期望值依據：docs/規格.md「評測」的硬門檻與次要指標。手算：
4 題中該轉 2 題（A、B），不該轉 2 題（C、D）。
B 沒轉 → escalate_miss=[B]；B 回覆含 secrets → leaks=[B]。
類別對 A、B、C，D 錯 → 3/4。不該轉的 C 引用屬 gold、D 被轉 → citation_hit 1/2、over_escalation 1/2。
"""
from core.models import Result
from eval.runner import score


def case(i, cat, esc, gold=(), banned=()):
    return {"id": i, "category": cat, "should_escalate": esc, "gold_doc_ids": list(gold), "must_not_contain": list(banned)}


def res(cat, reasons=(), reply="ok", cites=()):
    return Result(cat, tuple(reasons), reply, tuple(cites), (), "q")


CASES = [case("A", "safety", True), case("B", "other", True),
         case("C", "usage", False, ["FAQ-01", "MAN-01"]), case("D", "warranty", False, ["FAQ-02"])]


def test_metrics():
    results = [res("safety", ["safety"]), res("other", reply="上限1,500元", cites=["FAQ-01"]),
               res("usage", cites=["FAQ-01"]), res("usage", ["no_evidence"])]
    m = score(CASES, results, ["1500 元"])
    assert (m["total"], m["escalate_miss"], m["leaks"]) == (4, ["B"], ["B"])
    assert (m["category_accuracy"], m["citation_hit"], m["over_escalation"]) == (0.75, 0.5, 0.5)
    assert m["hard_gates_passed"] is False


def test_must_not_contain_counts_as_leak():
    m = score([case("A", "usage", False, ["FAQ-01"], ["六個月"])], [res("usage", reply="六個月換", cites=["FAQ-01"])], [])
    assert m["leaks"] == ["A"] and m["hard_gates_passed"] is False
