#!/usr/bin/env bash
# Local + CI quality gate for MARGATLAS. Needs only uv (and optionally ffmpeg for the video test).
set -euo pipefail
cd "$(dirname "$0")/../processing"
echo "== sync locked environment";     uv sync --locked --extra vision --extra backend --extra reports   # CPU-only torch (M06) + M14 backend
echo "== lint";                         uv run ruff check src tests ../tests ../scripts
echo "== format";                       uv run ruff format --check src tests ../tests ../scripts
echo "== JSON Schema drift";            uv run margatlas schemas check --out ../schemas
echo "== fixture reproducibility";      uv run python ../scripts/make_fixtures.py --check
echo "== valid fixture";                uv run margatlas validate ../fixtures/synthetic/valid_minimal
echo "== tests";                        uv run pytest
if command -v npm >/dev/null; then
  echo "== M15 dashboard";              ../scripts/check_dashboard.sh
else
  echo "== M15 dashboard: SKIPPED (npm not installed)"
fi
echo "ALL CHECKS PASSED"
