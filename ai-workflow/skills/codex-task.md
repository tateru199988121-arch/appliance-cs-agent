---
name: codex-task
description: 把一條需求寫成任務單，用 codex exec 派給 Codex 實作，完成後審查 diff、親自跑測試。使用者說「派給 Codex」「派工」或要平行實作多個模組時使用。
---

# 派工給 Codex

0. **分工規則**：依全域 `~/.claude/CLAUDE.md`，寫程式與寫測試都由 Codex／Grok 做，Claude 只派工與驗收；測試可先派給 Grok（`/grok-task`）或另一張 Codex 任務單寫。任務單放 `handoff/codex/task-NN.md`（舊專案沿用 `handoff/codex-task-NN.md` 也可以），派工前告訴提案人用的模型與推理等級。
1. **前提**：該需求的測試已寫好且確認紅燈；介面樁已存在。
2. **寫任務單** `handoff/codex-task-NN.md`（格式見 `handoff/codex-task-template.md`）：目標需求原文、要變綠的測試、可改與不准改的檔案（`tests/` 一律不准改）、介面簽名與資料格式、模糊地帶的決定（寫死）、完成條件、最後一句「不要 commit，完成後回報改了哪些檔案與測試輸出」。多個任務平行時，每張只准改自己的檔案。
2b. **重構、遷移、效能優化類任務**（改寫成別的語言、換套件、加速）任務單另外要寫：
   - **先量再改**：先跑 profile 或計時，附上數字，找出真正卡住的地方（常常不是你以為的那段）；只改那一小段瓶頸，不整個重寫，也不改成提案人看不懂的語言。
   - **新舊對照**：舊實作先留著，用同一批輸入（含真實資料樣本）跑新舊兩版，輸出必須完全一致；寫成測試（例如 `tests/test_parity_*.py`）。對照沒過不准切換。
   - **完成條件附前後數字**：時間、記憶體或費用，改善前後各一組。
   - 不准把廠商的原始碼或反組譯結果交給 AI 改寫，只能依開源程式與自家規格重寫。
3. **派工**（Bash 背景執行，不要寫 `&`，等完成通知，不要輪詢）：
   `test -f handoff/codex-task-NN.md && codex exec -C "$PWD" -s workspace-write -o logs/codex-NN.md - < handoff/codex-task-NN.md > logs/codex-NN.stdout 2>&1`
   - 不准用 `--dangerously-bypass-approvals-and-sandbox`。Codex 沙箱不能綁 port，server 測試自己跑。
   - 退回修正：`codex exec resume --last -c sandbox_mode="workspace-write" -o logs/codex-NN-fix.md - < handoff/codex-task-NN-fix.md`
4. **審查**：交給 `verifier` 子代理（Haiku，省主 Claude 用量）跑全部測試和下面兩條機械檢查；自己只看它的摘要。兩條機械檢查，有輸出就直接退回（不必讀程式）：
   - 改到測試：`git diff --name-only HEAD -- tests/`
   - 偷關檢查：`git diff HEAD | grep -nE '^\+.*(noqa|type: ignore|pytest\.mark\.skip|xfail)'`
   然後讀 `logs/codex-NN.md`、看 `git diff`、**親自跑全部測試**（不信回報）、檢查有沒有改測試或寫死答案，有沒有偷加 `skip`、`noqa`、`type: ignore`，或用註解替權宜寫法辯護。Codex 指出測試本身算錯時，**從需求原文重算**（不是看 Codex 的輸出）確認後才改，用 `spec:` commit、訊息寫「依據：…」並記 `docs/糾正紀錄.md`；Hook 會擋下其他改斷言的 commit。
   - **verifier（Haiku）只算機械檢查**。對錯要再做一步**抽樣重算**：挑 2–3 個結果用不依賴這份實作的方法重算比對；規格漏洞與權限反推由主 Claude（或 advisor／opus 子代理）判斷，不交給較弱的模型。
5. **收件**：綠燈且合理 → todo.md 打勾、commit `feat: …`（Hook 會檢查測試與 todo.md）。不過 → 寫 fix 任務單退回；同一個錯退兩輪就自己診斷或直接修。退回時先想：這個錯能不能變成測試或 lint 規則？能就寫進 fix 任務單一起做，並記進 `docs/糾正紀錄.md`（同一類錯第二次出現必須改成自動檢查）。
6. **Codex 不能用**（額度、登入、報錯）→ 改由 Claude 子 agent 或自己實作，仍然先測試後程式。
