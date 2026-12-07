# 任務 55：依真實模型盲測結果修 agent（客服端漏查公開文章、保固日期被備案吃掉）

先讀 `AGENTS.md`、`docs/ac/規格.md` E 節（含 2026-12-01 實跑補的規則）、`app/ac_service.py` 的 `customer_chat`、`agent_run` 與工具。

## 盲測發現（logs/verify/agent-frozen-real.json，2026-12-01 01:00，真實模型只跑一次）
1. 客服端 6 案中 4 案模型**沒呼叫 search_public** 就 finish，回覆引用內部文件 → 被把關清空（notes「引用不符」「含內部資料」）。公開命中 0/6（舊流程 6/6）。
2. 顧客端保固題 U08：check_warranty 有算出結果，但模型的 answer 被把關擋下，改用備案文字「請參考下方文章…」，**程式算好的保固日期沒有給顧客**。

## 要做什麼（先寫紅燈測試再改）
1. 客服端程式把關：finish 前本次若還沒呼叫過 `search_public`，finish 不合格（reason_zh「尚未查公開文章」），不執行。與既有「尚未查內部規定」並存；兩者都缺時 reason_zh 為「尚未查公開文章」。急件不進 agent，不受影響。
2. 顧客端：answer 被把關擋下或因任何原因改用備案文字時，若**本對話**已有成功的 check_warranty 結果（無 error），備案 text 改為：
   「依購買日 {purchase_date} 計算，保固到 {last_day}，目前{在／已超過}期限；在期限內也不代表維修都不收費，是否屬保固範圍由客服核對。」＋「請參考下方文章；若沒解決，隨時找客服。」
   articles 必須含 FAQ-119。這段文字由程式組成，不經模型。
3. 規格 `docs/ac/規格.md` E2、E3 對應處補上兩條，標「2026-12-01 依真實模型盲測補」。
4. 新增 `tests/test_ac_agent_blindfix.py`：照劇本假模型驗兩條（含「兩者都缺」的 reason_zh、保固備案句與 FAQ-119、沒有 check_warranty 時備案維持原句）。docstring 寫依據「任務 55 盲測發現第 N 點」。
5. 若既有劇本測試因新規則失敗（finish 前沒查 search_public 的劇本），**不要改既有測試**，在回報逐一列出測試名稱與原因，由主管用 spec: commit 處理。

## 可以改／新增
`app/ac_service.py`、`docs/ac/規格.md`（只 E2、E3）、新增 `tests/test_ac_agent_blindfix.py`
不准改：既有測試、`core/`（另一位員工在改 `core/ac_triage.py`）、`llm/`、html／js、`scripts/`、`todo.md`。不讀 .env。不 commit。不連網。

## 完成條件
- 新測試全綠；`.venv/bin/python -m pytest -q` 結果與失敗清單如實回報。

不要 commit，完成後回報改了哪些檔案與測試輸出。
