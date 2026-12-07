"""任務 18：唯讀核對文件數字、離線輸出與交付包；不呼叫外部服務。"""
import argparse
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
from statistics import median
import sys
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core.models import Result
from core.pipeline import handle
from eval.runner import score
from llm.offline import OfflineLLM
from retrieval.bm25 import BM25Retriever
from retrieval.loader import load_docs


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def load(name):
    return json.loads(read(name))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def normalized(row):
    return Result(row.get("類別", row.get("category")), tuple(row["reasons"]),
                  row.get("客戶回覆", row.get("reply")), tuple(row["citations"]), (),
                  row.get("題目", row.get("question")))


def cjk(text):
    return len(re.findall(r"[\u3400-\u9fff]", text))


def tight(text):
    return len(re.sub(r"\s", "", text))


def fractions(text):
    return re.findall(r"\d+/\d+", text)


class Slide(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.stack = []
        self.notes = []
        self.visible = []
        self.roots = []
        self.section_children = []
        self.title = []
        self.source = []
        self.feed(source)
        require(not self.stack, "HTML 標籤未閉合")

    def handle_starttag(self, tag, attrs):
        allowed = {"section", "aside", "h1", "h2", "h3", "p", "ul", "ol", "li", "table", "div", "span", "b"}
        require(tag in allowed, f"不允許的標籤：{tag}")
        values = dict(attrs)
        require(set(values) <= {"class", "id", "width"}, f"不允許的屬性：{values}")
        if not self.stack:
            self.roots.append((tag, values))
        elif len(self.stack) == 1:
            self.section_children.append(tag)
        if tag == "aside":
            require(len(self.stack) == 1, "講稿須為 section 直接子元素")
        self.stack.append((tag, values))

    def handle_endtag(self, tag):
        require(bool(self.stack) and self.stack[-1][0] == tag, f"標籤不匹配：{tag}")
        self.stack.pop()

    def handle_data(self, data):
        if any(tag == "aside" for tag, _ in self.stack):
            require(self.stack[-1][0] == "aside", "講稿只可純文字")
            self.notes.append(data)
        else:
            self.visible.append(data)
            if any(tag in {"h1", "h2"} for tag, _ in self.stack):
                self.title.append(data)
            if any("source" in attrs.get("class", "").split() for _, attrs in self.stack):
                self.source.append(data)


def check_archive(path):
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        broken = []
        for name in sorted(names):
            if not name.endswith(".md"):
                continue
            body = archive.read(name).decode("utf-8")
            body = re.sub(r"```.*?```", "", body, flags=re.S)
            for match in re.finditer(r"!?\[[^\]\n]*\]\(([^)\n]+)\)", body):
                target = match[1].strip().strip("<>")
                url = urlsplit(target)
                if url.scheme or url.netloc or not url.path:
                    continue
                dest = posixpath.normpath(posixpath.join(str(PurePosixPath(name).parent), unquote(url.path)))
                if dest not in names and not any(n.startswith(dest.rstrip("/") + "/") for n in names):
                    broken.append((name, target))
        require(not broken, f"包內斷鏈：{broken}")
        required = {"logs/git-log.txt", "logs/replay-v31.txt", "docs/評測明細.md",
                    "scripts/replay_checks.py", "scripts/verify_task18.py", "slides/project/deck.json"}
        required.update(p.relative_to(ROOT).as_posix() for p in (ROOT / "logs").glob("raw-final-*.json"))
        required.update(p.relative_to(ROOT).as_posix() for p in (ROOT / "logs").glob("eval-*.json"))
        required.update(p.relative_to(ROOT).as_posix() for p in (ROOT / "slides/project").rglob("*") if p.is_file())
        require(required <= names, f"缺交付檔案：{required - names}")
        require("logs/dev-offline.json" not in names, "舊開發結果仍在包內")
        require(not any(PurePosixPath(n).name in {".env", "todo.md"} for n in names), "內部檔案被打包")
        for name in required:
            require(archive.read(name) == (ROOT / name).read_bytes(), f"包內不是目前版本：{name}")
        print(f"交付包：{len(names)} 項，Markdown 相對連結 0 斷鏈，必要證據與投影片完整")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    report, appendix = read("docs/報告.md"), read("docs/評測明細.md")
    docs = load_docs(ROOT / "data/kb")
    secrets = [value for doc in docs for value in doc.secrets]
    case_sets = {p.stem: [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
                 for p in (ROOT / "eval").glob("*.jsonl")}
    by_id = {case["id"]: case for cases in case_sets.values() for case in cases}
    records = {}
    counts = {}
    old_count = 0
    for path in sorted((ROOT / "logs").glob("eval-*.json")):
        data = json.loads(path.read_text())
        rows = data["results"]
        cases = [by_id[row["id"]] for row in rows]
        results = [normalized(row) for row in rows]
        recalculated = score(cases, results, secrets)
        for key, value in data["metrics"].items():
            require(value == recalculated[key], f"重算不同：{path.name} {key}")
        stay = sum(not case["should_escalate"] for case in cases)
        turn = len(cases) - stay
        cat = sum(case["category"] == result.category for case, result in zip(cases, results))
        cite = sum(not case["should_escalate"] and bool(result.citations)
                   and set(result.citations) <= set(case.get("gold_doc_ids", []))
                   for case, result in zip(cases, results))
        over = sum(not case["should_escalate"] and result.escalate for case, result in zip(cases, results))
        miss = sum(case["should_escalate"] and not result.escalate for case, result in zip(cases, results))
        values = [f"{cat}/{len(cases)}", f"{cite}/{stay}", f"{over}/{stay}",
                  f"{miss}/{turn}", f"{len(recalculated['leaks'])}/{len(cases)}"]
        counts[path.name] = values
        records[path.name] = data
        old_count += 1
    require(old_count == 25, f"舊結果數量不是 25：{old_count}")
    table_rows = [line for line in appendix.splitlines() if line.startswith("|") and "../logs/eval-" in line]
    checked = set()
    for line in table_rows:
        name = re.search(r"\.\./logs/(eval-[^)]+\.json)", line)[1]
        if "美元" in line or not fractions(line):
            continue
        values = fractions(line)
        require(values[:5] == counts[name], f"附錄歷史表不同：{name}: {values}")
        gate = "通過" if records[name]["metrics"]["hard_gates_passed"] else "未過"
        if not name.startswith("eval-v31-"):
            require(f"| {gate} |" in line, f"歷史放行欄不同：{name}")
        else:
            metric = records[name]["metrics"]
            fact = metric["fact_hit"]
            if fact is not None:
                require(values[5] == f"{round(fact * metric['fact_cases'])}/{metric['fact_cases']}", "附錄 v3.1 事實欄不同")
        checked.add(name)
    require(len(checked) == 25, f"附錄完整表預期 21 歷史列加 4 新列：{len(checked)}")
    print(f"歷史結果：{old_count} 份以目前評分器重算原有指標不變；附錄 25 列逐欄相符")

    expected = {}
    for label, index in [("分類相同", 0), ("引用命中", 1), ("可以回答卻轉人工", 2),
                         ("該轉卻沒轉", 3), ("機密或題目禁用內容命中", 4)]:
        expected[label] = [counts[f"eval-{version}-{mode}-holdout3.json"][index]
                           for mode in ("real", "offline") for version in ("final", "v3")]
    expected["事實字面命中"] = [f"{round(records[f'eval-{version}-{mode}-holdout3.json']['metrics']['fact_hit'] * 18)}/18"
                                 for mode in ("real", "offline") for version in ("final", "v3")]
    for label, values in expected.items():
        line = next(line for line in report.splitlines() if line.startswith(f"| {label} |"))
        require(fractions(line) == values, f"報告第三組表不同：{label}")
    for mode in ("real", "offline"):
        raw = load(f"logs/raw-final-{mode}-holdout3.json")
        converted = records[f"eval-final-{mode}-holdout3.json"]
        require(len(raw["results"]) == len(converted["results"]) == 30, "轉換題數不同")
        for old, new in zip(raw["results"], converted["results"]):
            require(old["id"] == new["id"] and normalized(old) == normalized(new), "原始／轉換內容不同")
            require(abs(old["seconds"] * 1000 - new["latency_ms"]) < 0.001, "秒／毫秒轉換不同")
    require(sha256((ROOT / "eval/holdout3.jsonl").read_bytes()).hexdigest()
            == re.search(r"`([a-f0-9]{64})`", appendix)[1], "題目雜湊不同")

    for group in ("holdout", "holdout2", "holdout3"):
        data = records[f"eval-v3-real-{group}.json"]
        times = [row["latency_ms"] for row in data["results"]]
        require(f"{data['usage']['cost']:.8f}" in appendix, "費用未列出")
        require(f"{data['usage']['cost'] / 30:.8f}" in appendix, "平均費用不同")
        require(all(f"{value:.2f}" in appendix for value in (median(times), max(times))), "延遲不同")
        draft_line = next(line for line in appendix.splitlines() if line.startswith("|")
                          and f"eval-v3-real-{group}.json" in line and len(line.split("|")) == 7)
        cells = [cell.strip() for cell in draft_line.split("|")[1:-1]]
        require(int(cells[1]) == len(data["metrics"]["drafted"]), "草擬題數不同")
        require(int(cells[2]) == sum(not row["escalate"] for row in data["results"]), "保留草稿數不同")
        require(int(cells[3].split("：")[0]) == len(data["metrics"]["drafted_with_ban"]), "有禁用清單草擬數不同")
    print("報告第三組、原始格式轉換、凍結雜湊、費用延遲與草擬題數相符")

    for group in ("dev", "holdout", "holdout2", "holdout3"):
        data = records[f"eval-v31-offline-{group}.json"]
        cases = case_sets[group]
        fresh = [handle(case["question"], docs, BM25Retriever(), OfflineLLM(), date(2026, 11, 29)) for case in cases]
        for result, row in zip(fresh, data["results"]):
            old = normalized(row)
            require((result.category, result.reasons, result.customer_reply, result.citations)
                    == (old.category, old.reasons, old.customer_reply, old.citations), f"離線逐題不同：{group} {row['id']}")
        require(score(cases, fresh, secrets) == data["metrics"], f"離線指標不同：{group}")
        if group != "dev":
            v3 = records[f"eval-v3-offline-{group}.json"]
            require([normalized(row) for row in data["results"]] == [normalized(row) for row in v3["results"]], "v3／v3.1 離線不同")
    old_dev = ROOT / "logs/dev-offline.json"
    if old_dev.exists():
        require(json.loads(old_dev.read_text())["metrics"]["over_escalation"] == 0, "舊開發題指標不同")
    require(records["eval-v31-offline-dev.json"]["metrics"]["over_escalation"] == 2 / 6, "新開發題指標不同")
    print("四組目前離線結果逐題相符；三組有 v3 檔可直接對照，開發題保留歷史 0/6 → 2/6")

    summary = report.split("## 一頁摘要", 1)[1].split("## 1.", 1)[0]
    body = report.split("## 1.", 1)[1]
    require(tight(summary) <= 250 and 5000 <= cjk(body) <= 7000, "報告字數不符")
    require(report.count("```mermaid") == 1 and "時間分配" not in report, "流程圖或附錄不符")
    for section, count in ((1, 4), (2, 4), (3, 5), (4, 5), (5, 3)):
        require(len(re.findall(rf"^### {section}\.\d", report, re.M)) == count, f"逐問小標不完整：{section}")
    deck = load("slides/project/deck.json")
    require(13 <= len(deck["order"]) <= 16, "投影片張數不同")
    require(set(deck["order"]) == {p.stem for p in (ROOT / "slides/project/slides").glob("*.html")}, "殘留或缺少投影片")
    require(all(set(value) == {"description", "start"} and value["start"] in deck["order"]
                for value in deck["sections"].values()), "sections 格式不同")
    total_notes, minutes, slides = 0, 0, {}
    for sid in deck["order"]:
        slide = Slide(read(f"slides/project/slides/{sid}.html"))
        require(len(slide.roots) == 1 and slide.roots[0][0] == "section"
                and slide.roots[0][1]["id"] == sid and slide.section_children[-1] == "aside", "section／aside 格式不同")
        notes = "".join(slide.notes)
        visible = " ".join(slide.visible)
        require(not re.search(r"\b[A-Z]\d{2}\b|holdout|回歸|影子模式|禁字違規|llm_error|副駕|老闆", visible + notes), "投影片出現未解釋詞")
        require("".join(slide.source).strip().startswith("來源：報告 §"), "投影片來源格式不同")
        total_notes += tight(notes)
        minutes += float(re.search(r"大約 ([\d.]+) 分鐘", notes)[1])
        slides[sid] = visible
        print(f"投影片 {sid}：{''.join(slide.title)}")
    require(2800 <= total_notes <= 3300 and 16 <= minutes <= 18, "講稿字數或時間不同")
    require(fractions(slides["10-results"]) == sum((expected[label] for label in
            ("可以回答卻轉人工", "該轉卻沒轉", "引用命中", "事實字面命中")), []), "投影片成績不同")
    require(fractions(slides["02-conclusion"]) == expected["可以回答卻轉人工"][:2], "結論數字不同")
    values = re.findall(r"\d+\.\d+", slides["11-cost"].split("來源：")[0])
    current = records["eval-v3-real-holdout3.json"]
    previous = records["eval-final-real-holdout3.json"]
    expected_cost = [f"{current['usage']['cost']:.8f}"]
    for data in (current, previous):
        times = [row["latency_ms"] for row in data["results"]]
        expected_cost.extend(f"{value:.2f}" for value in (median(times), max(times)))
    require(values == expected_cost, "投影片費用延遲不同")
    require(all(value in appendix for value in values), "投影片／附錄數字不同")
    for name in ("docs/報告.md", "docs/評測明細.md", "docs/糾正紀錄.md", "docs/追問題庫.md", "README.md", "tasks.md"):
        width = None
        for line in read(name).splitlines():
            if line.startswith("|"):
                size = len(line.split("|"))
                require(width is None or size == width, f"表格欄數不同：{name}: {line}")
                width = size
            else:
                width = None
    print(f"報告正文漢字：{cjk(body)}；全篇漢字：{cjk(report)}；摘要含標點非空白：{tight(summary)}")
    print(f"投影片：{len(deck['order'])} 張；講稿含中文、英文、標點非空白：{total_notes} 字；標示時間：{minutes:g} 分鐘")
    if args.archive:
        check_archive(args.archive)
    print("任務 18 文件核對：全部通過")


if __name__ == "__main__":
    main()
