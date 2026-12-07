# AGENTS.md：給 Codex 的專案規則

- 任務單在 `handoff/codex/task-NN.md`；只做任務單寫的事。
- 用 `.venv/bin/python` 執行；測試：`.venv/bin/python -m pytest -q`。
- 不准改測試的判斷邏輯、不准寫死答案、不准 commit。
- `handoff/grok/` 是 Grok 的工作區，不要改。
- 不准用註解替權宜寫法辯護；做不到就寫在回報裡。不准加 `skip`、`noqa`、`type: ignore`，除非任務單允許。
- 完成後回報：改了哪些檔案、完成條件逐條是否達成、測試輸出最後幾行。
