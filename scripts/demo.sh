#!/usr/bin/env bash
# Start the reproducible demo: throw-away PostgreSQL + API + dashboard with THREE SYNTHETIC surveys: two
# sensors-only surveys of the same road and one video survey whose detections are a labelled TEST DOUBLE.
# Prints the URL; the local demo accounts are in $DIR/stack.json (generated per run, never committed). Ctrl-C stops.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="${1:-$(mktemp -d /tmp/margatlas_demo_stack_XXXX)}"
PORT="${PORT:-8765}"
[ -d "$ROOT/frontend/dist" ] || (cd "$ROOT/frontend" && npm ci --no-audit --no-fund && npm run build)
cd "$ROOT/processing"
echo "demo state: $DIR (accounts in $DIR/stack.json)"
exec uv run --extra backend --extra reports python ../scripts/dashboard_stack.py --dir "$DIR" --port "$PORT" --seed-history --seed-video
