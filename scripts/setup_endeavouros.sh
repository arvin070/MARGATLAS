#!/usr/bin/env bash
# MARGATLAS developer setup for EndeavourOS / Arch Linux.
#   scripts/setup_endeavouros.sh            -> report what is present/missing, set up Python env
#   scripts/setup_endeavouros.sh --install  -> also install missing M01 system packages with pacman (sudo)
# Later modules add their own requirements (Android SDK for M02, PostGIS for the backend, Node for the
# dashboard); they are reported here but only M01 requirements are installed.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
INSTALL=0; [[ "${1:-}" == "--install" ]] && INSTALL=1

need_m01=(git uv ffmpeg)            # pacman package names for M01
missing=()
for p in "${need_m01[@]}"; do pacman -Qi "$p" >/dev/null 2>&1 || missing+=("$p"); done
if ((${#missing[@]})); then
  if ((INSTALL)); then sudo pacman -S --needed "${missing[@]}"
  else echo "Missing M01 packages: ${missing[*]}  (rerun with --install or: sudo pacman -S --needed ${missing[*]})"; exit 1; fi
fi

echo "== tool report"
printf '%-14s %s\n' uv "$(uv --version)" ffmpeg "$(ffmpeg -version | head -1)" git "$(git --version)"
if command -v nvidia-smi >/dev/null; then
  nvidia-smi --query-gpu=name,driver_version,memory.total,memory.used --format=csv,noheader | sed 's/^/gpu            /'
else echo "gpu            nvidia-smi not found (CPU-only processing is supported)"; fi
for t in java adb node pnpm psql docker; do
  printf '%-14s %s\n' "$t" "$(command -v "$t" >/dev/null && echo present || echo 'absent (needed in later modules)')"
done
pacman -Qi postgis >/dev/null 2>&1 && echo "postgis        present" || echo "postgis        absent (needed for backend module)"

echo "== python environment (uv-managed CPython 3.12, locked dependencies)"
cd "$ROOT/processing"
uv python install 3.12
uv sync --locked
[[ -f "$ROOT/.env" ]] || { cp "$ROOT/.env.example" "$ROOT/.env"; echo "created .env from .env.example"; }
echo "== verify"
"$ROOT/scripts/check.sh"
