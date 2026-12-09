#!/usr/bin/env bash
# Start the mock tools (:8081) and the agent (:8000) without Docker. Ctrl-C stops both.
# Reads LLM_* settings from .env. Tool failures/delays default to the kit's values; override via env,
# e.g. FAILURE_RATE=0 MIN_DELAY_MS=0 MAX_DELAY_MS=0 scripts/serve_local.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
if [ -f "$ROOT/.env" ]; then set -a; . "$ROOT/.env"; set +a; fi
export FAILURE_RATE="${FAILURE_RATE:-0.15}" MIN_DELAY_MS="${MIN_DELAY_MS:-1000}" MAX_DELAY_MS="${MAX_DELAY_MS:-3000}"
export MOCK_TOOLS_URL="http://localhost:8081"

(cd "$ROOT/mock-tools" && exec "$PY" app.py) &
MOCK_PID=$!
(cd "$ROOT/agent" && exec "$PY" -m uvicorn service_desk.app:app --port 8000) &
AGENT_PID=$!
trap 'kill $MOCK_PID $AGENT_PID 2>/dev/null; wait 2>/dev/null' EXIT INT TERM
echo "mock-tools pid $MOCK_PID (FAILURE_RATE=$FAILURE_RATE, delay ${MIN_DELAY_MS}-${MAX_DELAY_MS} ms), agent pid $AGENT_PID"
wait
