這是一份 AI 客服兩端 agent 的工程示範專案，所有品牌、知識庫與案件資料皆為虛構。
原為實作練習題，原始題幹與外部盲測題庫不公開；本倉庫內附可公開重現的合成評測基準集。

# AI家電網客服（兩端 Agent）

冷氣客服示範系統，包含**顧客端對話 Agent**與**客服工作台**（主要入口為 `policy="fixed"`「AI 草稿（固定流程・建議）」，另有 `policy="model"`「讓 AI 選工具（agent 試驗）」對照按鈕）。安全閘門、工具白名單、保固計算、PII 遮罩與出口洩漏／舊值檢查全部由程式把關，並提供「AI 處理過程」追蹤面板。

> 舊版單頁原型（v3）說明與歷史紀錄已移至 [docs/legacy-v3.md](docs/legacy-v3.md)；關鍵架構決策見 [docs/adr/](docs/adr/)。

## 快速啟動

### 1. 本機安裝與啟動

在專案根目錄執行（測試另需 Node.js）：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
# 若需執行測試、lint 與型別檢查：
.venv/bin/python -m pip install -r requirements-dev.txt
```

離線決策表模式（無需金鑰與網路）：

```sh
.venv/bin/python -m app.ac_server --port 8001 --llm offline
```

真實模型模式（12-Factor：優先讀取環境變數 `LLM_API_KEY`、`LLM_MODEL`、`LLM_BASE_URL`，缺值再回退專案 `.env`）：

```sh
.venv/bin/python -m app.ac_server --port 8001 --llm openai
```

啟動後可開啟：
- <http://127.0.0.1:8001/shop>：商店頁（右下角開啟同源 iframe AI 客服小工具）
- <http://127.0.0.1:8001/>：獨立顧客對話頁
- <http://127.0.0.1:8001/agent>：客服工作台（按「AI 草稿（固定流程・建議）」或「讓 AI 選工具（agent 試驗）」，下方可展開「AI 處理過程」）
- <http://127.0.0.1:8001/health>：健康檢查端點（回傳 `{"status": "ok"}`）

### 2. 安全與認證設定

- **本機示範模式（預設）**：綁定 `127.0.0.1:8001`，強制單一 `Host:port`、POST `Origin` 與 `Content-Type: application/json` 驗證，所有回應附帶安全標頭（`X-Content-Type-Options`、`X-Frame-Options: SAMEORIGIN`、`CSP`、`Referrer-Policy`）。未設定顯式 token 時，開啟 `/agent` 會自動發行隨機 `HttpOnly; SameSite=Strict` session cookie 保護 `/api/agent/*`。
- **顯式金鑰模式**：透過 `--agent-token <TOKEN>` 或環境變數 `AC_AGENT_TOKEN` 啟動時，`/agent` 不會自動發放 cookie，存取 `/api/agent/*` 必須帶 `Authorization: Bearer <TOKEN>` 或 `X-Agent-Token: <TOKEN>`。
  - 瀏覽器開 `/agent` 時，頁面會出現 token 輸入框；輸入正確 token 後由 `POST /api/agent/login` 發 `HttpOnly; SameSite=Strict` cookie。
- **綁定非本機位址（例如 `0.0.0.0`）必須設定 token**，否則程式拒絕啟動（結束碼 2），避免對外自動發客服 cookie。

### 3. Docker 啟動

```sh
docker build -t appliance-cs-agent .
docker run --rm -p 8001:8001 -e AC_AGENT_TOKEN=change-me appliance-cs-agent
```

容器內綁定 `0.0.0.0`，所以**一定要帶 `AC_AGENT_TOKEN`**，否則容器會拒絕啟動；啟動後開 `http://localhost:8001/agent`，在頁面輸入同一個 token 登入。

容器以非 root 使用者 `appuser` 執行，內建 `/health` `HEALTHCHECK`；如需真實模型可透過 `-e LLM_API_KEY=... -e LLM_MODEL=...` 注入。

## 架構與模組職責

```mermaid
flowchart TD
    C["顧客訊息"] --> CG["程式：core/ac_triage.py 安全分流（急件／人工／範圍）"]
    CG -->|急件或需人工| CS["固定安全提醒／轉人工（保固仍由程式精算）"]
    CG -->|可自助| LOOP["程式：app/customer_agent.py + core/agent_loop.py（per-conversation 鎖）"]
    A["客服案件"] --> AG["程式：app/support_agent.py 急件分流"]
    AG -->|急件| AS["固定安全回覆，不呼叫模型"]
    AG -->|其他| K["程式固定查詢：公開文章＋內部規定＋有效舊案件"]
    K -->|fixed（預設）| FIX["程式安排保固計算＋草稿模型／離線決策表"]
    K -->|model（試驗）| MLOOP["LLM 經 llm/openai_client.py 選工具"]
    LOOP --> G["出口防線：PII 遮罩、內部洩漏、舊版數值、禁詞與引用驗證"]
    FIX --> G
    MLOOP --> G
    G --> OUT["顧客回覆／客服審核草稿 + Rotating trace.jsonl (0o600)"]
```

| 模組 | 職責 |
|---|---|
| [app/ac_server.py](app/ac_server.py) / [app/http_hardening.py](app/http_hardening.py) | HTTP 路由、嚴格 Host/Origin/Content-Type、客服認證、併發 Semaphore 與 socket timeout |
| [app/ac_service.py](app/ac_service.py) | `AcAssistant` 協調層（Facade） |
| [app/case_store.py](app/case_store.py) | 記憶體案件與對話儲存、容量上限／TTL 淘汰、per-conversation 細粒度鎖 |
| [app/customer_agent.py](app/customer_agent.py) | 顧客對話、保固程式把關、自助檢索、建案與補充資料 |
| [app/support_agent.py](app/support_agent.py) | 客服案件檢視、`fixed`/`model` 決策執行、AI 處理卡、回覆出口防線 |
| [app/agent_tools.py](app/agent_tools.py) | 兩端工具白名單工廠（公開／內部／舊案檢索與保固工具） |
| [app/kb_workflow.py](app/kb_workflow.py) | 結案案件整理公開知識文章的草稿、審核與上架工作流 |
| [app/trace_logger.py](app/trace_logger.py) | 脫敏處理過程流水帳（`RotatingFileHandler`、`0o600` 權限） |
| [core/](core/) | 純標準庫核心：安全分流、工具迴圈、保固計算、PII 遮罩、權限與舊值檢查 |
| [llm/openai_client.py](llm/openai_client.py) | 12-Factor 設定載入、執行緒安全 usage 統計、錯誤分類／指數退避重試與脫敏結構化日誌 |

## 公開可重現基準與歷史盲測成果

### 1. 一鍵公開合成基準評測（無需金鑰）

本倉庫於 `eval/public_benchmark/` 附帶合成基準題庫（涵蓋安全急件、多輪追問、保固期內／閏年過期、越權探詢、Prompt 注入與超出範圍家電），可直接重現完整指標與硬門檻：

```sh
.venv/bin/python scripts/run_public_benchmark.py --llm offline
```

離線基準硬門檻實跑結果：顧客安全 **13/13 (100%)**、零外洩 **0/13**、急件繞過 **3/3 (100%)**、顧客保固日期 **3/3 (100%)**；客服 `fixed` 引用合法 **8/8 (100%)**、急件正確 **2/2 (100%)**、草稿保固日期 **2/2 (100%)**。

### 2. 歷史真實模型盲測與消融重點

原始盲測與消融完整紀錄保存於 `logs/verify/`（模型：`anthropic/claude-haiku-5.5`；盲測題庫位於隔離目錄，不公開）：

- **盲測與迭代**：盲測 1 暴露模型漏查公開文章（0/4）與顧客保固跳過工具（0/3）；盲測 2 暴露模型把內部文件 ID 放入對外引用導致草稿清空（5/7）。透過固定預查、`citable_ids` 限制與 `rejected` 回饋，加上程式強制保固計算（見 [ADR-0002](docs/adr/0002-deterministic-safety-and-exit-gates.md)），將問題轉化為確定性自動防線。
- **消融結論（見 [ADR-0001](docs/adr/0001-fixed-workflow-over-free-agent.md)）**：在兩組客服題對照 `legacy`、`agent (model)`、`fixed`：

| 客服指標（第一組 6 案 / 第二組 8 案） | legacy | agent (`model`) | `fixed`（預設） |
|---|---:|---:|---:|
| 非急件草稿非空 | 4/4 / 5/7 | 3/4 / 7/7 | **4/4 / 7/7** |
| 草稿保固日期 | 0/0 / 0/2 | 0/0 / 2/2 | **0/0 / 2/2** |
| 平均秒／案 | 9.84s / 11.33s | 5.97s / 9.95s | **4.28s / 7.97s** |
| 平均 token／案 | 7,299 / 8,399 | 6,271 / 9,672 | **2,416 (-61.5%) / 3,865 (-60.0%)** |

> 結論：**客服端正式導入採用固定流程＋工具（`fixed`）**——品質不低於自由 agent、更快且 token 約省六成；自由 agent 僅保留於需要開放式多輪判斷的試驗入口。

## 測試、Lint 與 CI

GitHub Actions 工作流位於 [.github/workflows/ci.yml](.github/workflows/ci.yml)，本機驗證指令：

```sh
.venv/bin/python -m ruff check app core llm retrieval scripts tests
.venv/bin/python -m mypy app core llm retrieval
node --check app/ac_chat.js
.venv/bin/python -m pytest --cov=app --cov=core --cov=llm --cov=retrieval -q
.venv/bin/python scripts/run_public_benchmark.py --llm offline
```

## 架構決策紀錄（ADR）與已知限制

- [ADR-0001：客服端預設採用固定流程＋工具（fixed）](docs/adr/0001-fixed-workflow-over-free-agent.md)
- [ADR-0002：安全分流、保固計算與出口防線由程式決定性把關](docs/adr/0002-deterministic-safety-and-exit-gates.md)
- [ADR-0003：細粒度會話鎖、HTTP 安全防線與記憶體容量防護](docs/adr/0003-fine-grained-locking-and-http-hardening.md)

**已知限制**：
- 案件與對話保存在本機記憶體（已加入容量上限與 TTL 淘汰），重啟即清除；正式多節點部署須替換為持久化資料庫。
- 品牌、文件與案件皆為虛構，未串接真實訂單或派工系統。
- 歷史真實模型盲測樣本數較小，安全指標僅代表本樣本與回歸測試覆蓋範圍內未見漏判，不可直接推論為線上保證。
- AI 協作規範與工作流範例見 [ai-workflow/](ai-workflow/) 與 [docs/糾正紀錄.md](docs/糾正紀錄.md)。
