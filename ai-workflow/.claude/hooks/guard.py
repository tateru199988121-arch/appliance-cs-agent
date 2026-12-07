#!/usr/bin/env python3
"""Claude Code hooks：把 CLAUDE.md 的流程規則變成工具強制執行。

用法（在 .claude/settings.json 設定）：
  guard.py post-edit   改完 .py 自動跑測試，失敗就把錯誤回報給 Claude（不擋，但 Claude 一定看得到）
  guard.py pre-commit  git commit 前：測試沒過擋下（"test:"／"spec:" commit 除外）；feat/fix/test/refactor 沒一起改 todo.md 也擋；
                       刪改既有測試的斷言（期望值）只准用 "spec:" commit，且訊息要寫「依據：需求原文出處」（防止先射箭再畫靶）
  guard.py stop        每輪結束：有未 commit 的 .py 修改就要求 Claude 處理一次（不會無限迴圈）
只用標準庫；測試用專案的 .venv（沒有就用 python3）。
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def sh(args, timeout=60):
    try:
        p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "（逾時）"
    except FileNotFoundError as exc:
        return 127, str(exc)


def has_tests():
    return os.path.isdir(os.path.join(ROOT, "tests")) or os.path.exists(os.path.join(ROOT, "pytest.ini"))


def run_pytest():
    """回傳 (是否通過, 摘要)。沒有測試資料夾視為通過。"""
    if not has_tests():
        return True, "（沒有 tests/，略過）"
    py = os.path.join(ROOT, ".venv", "bin", "python")
    if not os.path.exists(py):
        py = sys.executable
    code, out = sh([py, "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider"], timeout=300)
    lines = [l for l in out.strip().splitlines() if l.strip()]
    if code == 5:  # 沒有收集到任何測試
        return True, "（沒有測試）"
    return code == 0, "\n".join(lines[-25:])


def read_input():
    try:
        return json.load(sys.stdin)
    except Exception:
        return {}


def post_edit(data):
    tin = data.get("tool_input") or {}
    path = tin.get("file_path") or (data.get("tool_response") or {}).get("filePath") or ""
    if not path.endswith(".py"):
        return 0
    ok, summary = run_pytest()
    if ok:
        return 0
    sys.stderr.write("【hook：改完 %s 後測試失敗】請先修好再繼續：\n%s\n" % (os.path.relpath(path, ROOT), summary))
    return 2


def commit_message(cmd):
    m = re.search(r"""(?:\s-[a-zA-Z]*m|--message=?)\s*(?:"((?:[^"\\]|\\.)*)"|'([^']*)'|(\S+))""", cmd)
    if m:
        return (m.group(1) or m.group(2) or m.group(3) or "").strip()
    m = re.search(r"<<\s*'?(\w+)'?\s*\n(.*?)\n\1", cmd, re.S)  # heredoc 寫法
    return m.group(2).strip() if m else ""


def removed_assertions():
    """相對 HEAD，tests/ 裡被刪掉或改掉的斷言行（含已暫存與未暫存）。新增測試不算。"""
    code, diff = sh(["git", "diff", "HEAD", "-U0", "--", "tests/"])
    if code != 0:
        return []
    out, current = [], ""
    for line in diff.splitlines():
        if line.startswith("--- "):
            current = line[6:] if line.startswith("--- a/") else ""
        elif line.startswith("-") and current and re.search(r"\bassert\b|==|pytest\.approx|expected", line):
            out.append("%s: %s" % (current, line[1:].strip()[:120]))
    return out


def pre_commit(data):
    cmd = (data.get("tool_input") or {}).get("command") or ""
    if not re.search(r"\bgit\s+commit\b", cmd):
        return 0
    msg = commit_message(cmd)
    problems = []
    if not msg.startswith(("test:", "spec:")):
        ok, summary = run_pytest()
        if not ok:
            problems.append("測試沒過（只有 \"test:\" 開頭的紅燈 commit 可以帶失敗測試）：\n" + summary)
    if os.path.exists(os.path.join(ROOT, "todo.md")) and re.match(r"(feat|fix|test|refactor)\b", msg):
        _, staged = sh(["git", "diff", "--cached", "--name-only"])
        _, dirty = sh(["git", "status", "--porcelain", "--", "todo.md"])
        add_all = re.search(r"\bgit\s+add\s+(-A|--all|\.)(\s|$)", cmd)
        todo_ok = ("todo.md" in staged.split()) or ("todo.md" in cmd) or (add_all and dirty.strip())
        if not todo_ok:
            problems.append("這個 commit（%s）沒有一起更新 todo.md：做完一件事要把對應項目打勾、更新「目前狀態」，和程式放同一個 commit。" % msg.split(":")[0])
    changed_asserts = removed_assertions()
    if changed_asserts and not (msg.startswith("spec:") and "依據" in msg):
        problems.append("這次改到既有測試的斷言（期望值）：\n" + "\n".join(changed_asserts[:8]) +
                        "\n期望值只能依需求原文改，不能為了配合實作改。真的是原本算錯：先手算一次，"
                        "commit 訊息用 \"spec: …\" 並寫「依據：<需求原文哪一句／哪份資料>」，再記一列到 docs/糾正紀錄.md。")
    if not problems:
        return 0
    sys.stderr.write("【hook：commit 被擋下】\n" + "\n\n".join(problems) + "\n")
    return 2


def stop(data):
    if data.get("stop_hook_active"):
        return 0
    code, status = sh(["git", "status", "--porcelain"])
    if code != 0:
        return 0
    changed = [l[3:] for l in status.splitlines() if l[:2].strip() and l[3:].endswith(".py") and not l.startswith("??")]
    if not changed:
        return 0
    ok, summary = run_pytest()
    reason = ("還有未 commit 的 .py 修改：%s。測試%s。請確認測試全綠、更新 todo.md「目前狀態」並 commit；"
              "如果是刻意先不 commit，說明原因即可。" % (", ".join(changed[:8]), "全綠" if ok else "失敗：\n" + summary))
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    handler = {"post-edit": post_edit, "pre-commit": pre_commit, "stop": stop}.get(mode)
    sys.exit(handler(read_input()) if handler else 0)
