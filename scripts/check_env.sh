#!/usr/bin/env bash
# 檢查 .env：只列出哪些變數有值，絕不印出值本身；並依金鑰開頭猜廠商。
# 用法：scripts/check_env.sh [.env 路徑]
set -euo pipefail
cd "$(dirname "$0")/.."
F="${1:-.env}"
[ -f "$F" ] || { echo "找不到 $F" >&2; exit 1; }

echo "檔案：$F（權限 $(stat -f '%Lp' "$F" 2>/dev/null || stat -c '%a' "$F")）"
for v in LLM_PROVIDER LLM_API_KEY LLM_MODEL LLM_BASE_URL; do
  val="$(grep -E "^${v}=" "$F" | tail -1 | cut -d= -f2- || true)"
  if [ -n "${val}" ]; then echo "  ${v}=<已填>"; else echo "  ${v}=<空>"; fi
done

key="$(grep -E '^LLM_API_KEY=' "$F" | tail -1 | cut -d= -f2- || true)"
prov="$(grep -E '^LLM_PROVIDER=' "$F" | tail -1 | cut -d= -f2- || true)"
case "${key}" in
  sk-ant-*)        guess="anthropic" ;;
  sk-or-*)         guess="openai（OpenRouter，LLM_BASE_URL=https://openrouter.ai/api/v1）" ;;
  sk-proj-*|sk-*)  guess="openai" ;;
  AIza*)           guess="Gemini（需另外處理）" ;;
  "")              guess="（金鑰未填）" ;;
  *)               guess="無法判斷，依考場說明" ;;
esac
echo "依金鑰開頭推測廠商：${guess}"
[ -z "${prov}" ] || echo "LLM_PROVIDER 已填：${prov}"
