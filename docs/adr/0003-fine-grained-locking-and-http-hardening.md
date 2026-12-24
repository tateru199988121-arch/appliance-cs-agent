# ADR-0003：細粒度會話鎖、HTTP 安全防線與記憶體容量防護

- **狀態**：已採納（Accepted）
- **日期**：2026-12-22

## 背景

工程審查發現系統存在四類高風險維運與安全缺陷：
1. `customer_chat()` 全程持有全域 `RLock` 執行 LLM 網路呼叫，單一慢請求即癱瘓全站所有 API（實測阻塞唯讀 `metrics()` 逾 260ms）。
2. HTTP 層缺少嚴格 `Host:port`、`Origin`、`Content-Type: application/json`、基本安全標頭與客服端 `/api/agent/*` 認證隔離，存在本機跨站 CSRF 與 DNS rebinding 風險。
3. `OpenAILLM.build()` 忽略 `os.environ`（違反 12-Factor）且 `usage` 計數無執行緒鎖。
4. 原生 `ThreadingHTTPServer` 無併發上限／socket timeout，記憶體字典無限增長，`trace.jsonl` 無輪替與權限保護。

## 決策

1. **細粒度會話鎖（`app/case_store.py` + `app/customer_agent.py`）**：將鎖粒度由全域降為 per-conversation `RLock`；所有 LLM I/O（`_triage_text`、`agent_loop.run`）一律在全域鎖之外執行，確保不同顧客與客服讀取 API 互不阻塞，同時維持單一對話的順序一致性。
2. **多層 HTTP 安全防線（`app/server.py`、`app/ac_server.py`、`app/http_hardening.py`）**：
   - 統一加掛 `X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`（相容 `/shop` 同源內嵌 iframe）、`Referrer-Policy` 與 `Content-Security-Policy`。
   - 真實伺服器模式強制單一 `Host` 並精準比對實際監聽埠；所有 POST 驗證同源 `Origin` 與 `Content-Type: application/json`。
   - 客服端 `/api/agent/*` 採 Token／`HttpOnly; SameSite=Strict` Session Cookie 驗證（支援 `AC_AGENT_TOKEN` / `--agent-token` 顯式憑證模式；本機示範未設顯式 token 時自動於開啟 `/agent` 發放隨機本機 session cookie，兼顧面試一鍵展示與跨站隔離）。
   - 客製 `HardenedThreadingHTTPServer` 設定 `daemon_threads=True`、`allow_reuse_address=True`、`request_queue_size=128`、`socket_timeout=15s` 與 `BoundedSemaphore` 並發上限（超載回 503）。
3. **12-Factor 與彈性重試（`llm/openai_client.py`）**：`build()` 優先讀 `os.environ`，缺值回退 `.env`；`usage` 加 `threading.Lock`；區分 401/429/5xx/JSON 格式錯並以脫敏結構化日誌記錄耗時與狀態。
4. **儲存上限與日誌輪替（`app/case_store.py`、`app/trace_logger.py`）**：案件與對話加入容量上限與 TTL 淘汰；`trace.jsonl` 改用 `RotatingFileHandler` 並強制權限 `0o600`。

## 後果

- **正面**：消除單點全域鎖瓶頸與跨站 CSRF 風險，可直接容器化部署並通過自動化 CI 驗證。
- **權衡**：案件與對話仍以本機記憶體為主（含 TTL／上限），跨程序或多節點部署仍需替換為外部持久化資料庫（如 SQLite/PostgreSQL）。
