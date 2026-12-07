---
name: grok-task
description: 把一件工作（寫程式、寫測試、查資料、寫文件）寫成任務單交給 Grok。Grok 沒有 CLI，會自己讀專案資料夾；由提案人轉交。使用者說「派給 Grok」「給 Grok 做」，或依用量規則該分給 Grok 時使用。
---

# 派工給 Grok

1. **確認前提**：專案根目錄有 `GROK.md`（沒有就從 `~/Desktop/ai-project-template/GROK.md` 複製）；有 `handoff/grok/` 資料夾。
2. **寫任務單** `handoff/grok/task-NN.md`（NN 接續最大編號）。Grok 看不到我們的對話，所以要**自給自足**：
   - 專案資料夾的絕對路徑、背景一段話
   - 要做什麼（條列）、**可以新增／修改的檔案**（只列這些）、不准碰的檔案
   - 參考哪些檔案（讀就好）
   - 名稱或格式上的決定（寫死，不讓他猜）、禁止出現的字
   - 完成條件（打勾清單），最後一項固定是「寫好 `handoff/grok/report-NN.md`」
3. **給提案人一段可直接貼給 Grok 的話**：
   > 到 `<專案絕對路徑>`，先讀 `GROK.md`，再照 `handoff/grok/task-NN.md` 做。做完照 GROK.md 的格式寫回報。
   同時告訴提案人：為什麼這件派給 Grok（例如 Codex 用量已較高）。
4. **在 `tasks.md` 記一列**：任務、給 Grok、狀態「等提案人轉交」。
5. **收件**（提案人說 Grok 做完）：讀 `report-NN.md`，逐條核對完成條件；程式類就用 `verifier` 子代理跑測試，文件類就搜尋禁用字並抽查指令是否真的能跑。
   - 通過 → `tasks.md` 打勾、commit。
   - 不過 → 寫 `task-NN-fix.md`，說明哪條沒過、為什麼，再請提案人轉交。能變成自動檢查的錯（測試、lint、禁用字掃描）就一併要求補上，並記進 `docs/糾正紀錄.md`。
6. **Grok 不能用**（提案人說沒額度）→ 同一張任務單改派 Codex（`/codex-task`）。
