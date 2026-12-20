#!/usr/bin/env bash
# M15 dashboard gate: install the locked npm dependencies, typecheck, unit tests, production build, then the
# frontend-backend integration tests against a FRESH local stack (temporary PostgreSQL + API + one synthetic
# survey processed by the real pipeline). Needs node >= 20.18, npm, uv and the PostgreSQL server binaries.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/frontend"
echo "== npm ci";              npm ci --no-audit --no-fund --loglevel=error
echo "== typecheck";           npx tsc -b
echo "== unit tests";          npx vitest run
echo "== build";               npx vite build --logLevel warn
if ! command -v initdb >/dev/null || ! command -v pg_ctl >/dev/null; then
  echo "== integration tests: SKIPPED (PostgreSQL server binaries initdb / pg_ctl not installed)"
  exit 0
fi
STATE="$(mktemp -d)"
PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
cleanup() {
  [[ -n "${STACK_PID:-}" ]] && kill "$STACK_PID" 2>/dev/null || true
  sleep 1
  [[ -f "$STATE/s/pg/postmaster.pid" ]] && pg_ctl -D "$STATE/s/pg" -m fast stop >/dev/null 2>&1 || true
  rm -rf "$STATE"
}
trap cleanup EXIT
echo "== start stack (port $PORT)"
(cd "$ROOT/processing" && exec uv run --extra backend --extra reports python ../scripts/dashboard_stack.py --dir "$STATE/s" --port "$PORT" --seed-history >"$STATE/stack.log" 2>&1) &
STACK_PID=$!
for _ in $(seq 1 240); do
  grep -q READY "$STATE/stack.log" 2>/dev/null && break
  if ! kill -0 "$STACK_PID" 2>/dev/null; then cat "$STATE/stack.log"; echo "stack failed to start"; exit 1; fi
  sleep 1
done
grep -q READY "$STATE/stack.log" || { cat "$STATE/stack.log"; echo "stack did not become ready"; exit 1; }
echo "== integration tests"
MARGATLAS_STACK="$STATE/s/stack.json" npx vitest run --config vitest.integration.config.ts
echo "DASHBOARD CHECKS PASSED"
