#!/usr/bin/env bash
# 望航 WingWatch 类 Unix 启动脚本（Linux / macOS，与 启动服务.ps1 对等）
# 说明：服务器最终部署请使用 docker-compose.prod.yml（Caddy 自动 HTTPS）或 deploy/wingwatch.service + Caddy/Nginx 反代，
#      详见 docs/服务器部署.md；本脚本用于宿主机直接启动/本地演示。
# 用法：bash scripts/start.sh
# 可用环境变量：WINGWATCH_PYTHON / WINGWATCH_NPM / WINGWATCH_HOST / WINGWATCH_PORT
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${WINGWATCH_PYTHON:-python3}"
NPM_BIN="${WINGWATCH_NPM:-npm}"
HOST="${WINGWATCH_HOST:-0.0.0.0}"
PORT="${WINGWATCH_PORT:-8000}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "python not found: $PYTHON_BIN (set WINGWATCH_PYTHON)" >&2
  exit 1
fi
if ! command -v "$NPM_BIN" >/dev/null 2>&1; then
  echo "npm not found: $NPM_BIN (set WINGWATCH_NPM)" >&2
  exit 1
fi

echo "[1/2] Building frontend (frontend/dist) ..."
(cd "$ROOT/frontend" && "$NPM_BIN" run build)

echo "[2/2] Starting backend on http://${HOST}:${PORT} (single worker) ..."
cd "$ROOT/backend"
exec "$PYTHON_BIN" -X utf8 -m uvicorn app.main:app --host "$HOST" --port "$PORT"
