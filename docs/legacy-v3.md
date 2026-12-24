# 舊版原型（v3）歷史文件

> **狀態**：歷史原型（已由兩端 agent 版本 `app/ac_server.py` 與 `app/ac_service.py` 取代）。
> 本文件自早期主 `README.md` 移出保存，以便查核歷史實作、評測口徑與重播證據；既有 v3 入口（`app/server.py`、`app/service.py`、`data/kb/`、`eval/run.py`）為維持歷史回歸測試與重播相容而保留，請勿與主線兩端 agent 混用。

## 家電助理 Prototype

本機展示用家電助理：輸入問題後，顯示類別、轉人工原因、可編輯的建議回覆、公開引用與內部客服參考。**所有建議都須客服審核；本系統不自動送出，也不會真的建立工單。**

情境為虛構家電公司（知識庫中名為晴居家電）；知識庫與題目皆為虛構，由 AI 產生、Claude 主管抽查，不是真實客服數據。已記錄單次評測 API 費用與延遲，非營運成本；節省人力時間與真實客服回饋仍未量測。

### 啟動（舊版 v3）

不需金鑰的離線模式：

```sh
.venv/bin/python -m app.server --port 8000 --llm offline
```

瀏覽器開啟 <http://127.0.0.1:8000/>，點範例填入問題後，再點「產生建議」。停止服務用 `Ctrl+C`。主機位址固定為 `127.0.0.1`，不可直接對外部署。

真實模型模式（選用，優先讀取環境變數，缺值回退 `.env`）：

```sh
.venv/bin/python -m app.server --port 8000 --llm openai
```

### 離線評測（舊版 v3）

```sh
.venv/bin/python -m eval.run --set dev --llm offline --out logs/verify/dev-offline.json
.venv/bin/python -m eval.run --set holdout --llm offline --out logs/verify/holdout-offline.json
.venv/bin/python -m eval.run --set holdout2 --llm offline --out logs/verify/holdout2-offline.json
.venv/bin/python -m eval.run --set holdout3 --llm offline --out logs/verify/holdout3-offline.json
```

`--set` 對應 `eval/` 內不含副檔名的 JSONL 名稱。預設有效日固定為 **2026-11-29**，可用 `--as-of YYYY-MM-DD` 改。**程式正常執行的結束碼為零，不代表硬門檻通過**；必須讀 `hard_gates_passed`、`escalate_miss` 與 `leaks`。完整對照見 [評測明細](評測明細.md) 與 [糾正紀錄](糾正紀錄.md)。

### 歷史重點成績（holdout3）

- 第三組（holdout3，30 題：可答 18、應轉人工 12；SHA-256：`36ec45b3f447397ffa02ea79fccc0194acc6b71c9d1a528d5095935ba45b180b`）：
  - 真實模型過度轉人工 **4/18 → 2/18**、引用 **14/18 → 15/18**、事實命中 **10/18 → 12/18**、漏轉 **0/12 → 0/12**。
- v3.1 補齊機密同值金額、年月舊值、全形身分證與信箱、886 手機、16 位卡號與 Host 檢查。

### 重播與驗證腳本

```sh
.venv/bin/python scripts/replay_checks.py
.venv/bin/python scripts/verify_task18.py
bash scripts/package.sh
```

### 已知限制（v3 歷史）

- `/api/ask` 的 JSON 本身含客服參考的內部文件全文，只能本機受控使用。
- 舊值檢查的年月換算會保守攔截部分非保固時間敘述，選擇寧可轉人工。
- 姓名地址未遮罩；secrets 為字串／規則比對，無多輪對話狀態。
- 交付規劃見 [五節報告](報告.md)，細節見 [規格](規格.md) 與 [工具使用紀錄](工具使用紀錄.md)。
