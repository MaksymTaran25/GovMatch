#!/bin/bash
# Watchdog: start Server 1 if it isn't listening. launchd runs this every minute
# (StartInterval), which achieves KeepAlive semantics without KeepAlive.
cd "$(dirname "$0")/.." || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
PORT="${GOVMATCH_PORT:-8000}"
# Loopback by default: the API has no login. Set GOVMATCH_HOST=0.0.0.0 to let another
# machine (a second server on the same network) reach it.
HOST="${GOVMATCH_HOST:-127.0.0.1}"
if curl -s -m 3 "http://localhost:$PORT/api/health" >/dev/null 2>&1; then exit 0; fi
if lsof -ti ":$PORT" >/dev/null 2>&1; then exit 0; fi   # starting up (MLX load)
mkdir -p data/logs
echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: starting server on $HOST:$PORT" >> data/logs/backend.log
nohup uv run uvicorn app.main:app --host "$HOST" --port "$PORT" >> data/logs/backend.log 2>&1 &
exit 0
