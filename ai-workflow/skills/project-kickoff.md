---
name: project-kickoff
description: 新專案或新考題開工流程。使用者說「開新專案」「開始」「開考」、貼上一份新需求，或在一個沒有 tasks.md 的新資料夾開始做事時使用：先自動從範本補齊工作環境，再記時間、存需求原文、拆需求表、定架構與介面樁、先寫紅燈測試。
---

# 新專案開工

照順序做，不要先問問題（只有真正影響結果的歧義才問）：

0. **自動補齊範本（使用者不用開終端機）**：如果目前資料夾沒有 `tasks.md` 或 `.claude/hooks/guard.py`，直接執行：
   `rsync -a --ignore-existing --exclude new-project.sh --exclude README-範本說明.md --exclude .git ~/Desktop/ai-project-template/ ./`
   接著 `python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt`、`[ -f .env ] || cp .env.example .env`、`mkdir -p docs data/raw`、還不是 git repo 就 `git init` 並 commit `chore: 由範本建立專案骨架`。已存在的檔案一律不覆蓋。做完告訴使用者：Hook 從**下一個新對話**才會生效。
1. **時間**：`date +%H:%M` 記開始；有截止時間寫進 `todo.md` 最上方。
2. **需求原文**：存 `docs/需求.md`（逐字，不改寫）；附件放 `data/raw/`，讀完所有附件。
3. **為什麼做**（提案人自己的產品才做，考題與接案跳過）：在 `docs/需求.md` 最上面寫 3 行——為什麼做、誰會用、跟現成工具或別人一晚就做得出來的版本差在哪。寫完請提案人確認方向，再派工。
4. **需求表**：每條需求一列（原文、驗收方式、測試檔、紅綠狀態），寫進 `todo.md`。同時列出：
   - 隱藏限制與陷阱（資料格式、權限、時間窗、單位）
   - 開放式題目要「比工具多想一步」的地方（關鍵日期、提早行動的選項）
   - 歧義與採用的詮釋（之後寫進 README 已知限制）
   - **考點清單**：評分者最可能檢查的地方（權限能否被反推、業務時間窗、資料陷阱），每點都要對應一條測試
   - 考試的**允許工具清單**照抄考卷；沒列的工具不用
5. **環境**：`scripts/check_env.sh`（只看有沒有填，不印值）；有外部 API 就跑 `scripts/smoke_llm.py`，輸出存 `logs/`。
6. **架構**：依題型選一種（資料處理用 pipeline、有介面用分層、要用工具的用 agent loop＋工具層），寫 5 行設計說明與流程圖。原則：計算與權限交給程式，LLM 只負責理解與組織語言。**用資料夾劃邊界**：每一層一個最上層資料夾，名字直接寫出用途（例如 `core/` 純計算、`llm/` 呼叫模型、`cli/` 介面），再寫一條 import 邊界測試（例如 `tests/test_boundaries.py` 掃描 `core/` 不准 import `llm/`），讓員工一看資料夾就懂規則、違規時測試直接紅燈。
7. **介面樁與紅燈測試**：先建 `raise NotImplementedError` 的介面樁，再依需求原文寫測試；**期望值在實作前從原文手算**，推導（哪一句需求、怎麼算）寫在測試 docstring，之後不准為了配合實作改。評測集也從原文推，不取自系統輸出。跑一次確認紅燈（原因必須是「還沒做」，不是 import 錯），commit `test: …紅燈`。
8. **派工**：依全域 `~/.claude/CLAUDE.md` 的用量規則分給 Codex（`/codex-task`）和 Grok（`/grok-task`）；Claude 只派工與驗收。
8b. **考試、面試、作品集**：建 `ai-workflow/`（複製 CLAUDE.md、AGENTS.md、`.claude/hooks/`、用到的 Skill，加一張去機密的任務單範例），README 留一節「AI 協作方法」；打包時一起放進去。Skill、Hook、MCP 能展示就用。
9. **階段回報**：每個階段結束給一段 3 行回報（完成、下一步、剩餘時間），並更新 `todo.md`「目前狀態」。
