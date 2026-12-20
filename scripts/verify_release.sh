#!/usr/bin/env bash
# Reproduce from a clean setup: unpack a release ZIP into a fresh temporary directory (no .venv, no node_modules,
# no data, no models) and run the complete quality gate there.
#   scripts/verify_release.sh dist/margatlas-<commit>.zip
set -euo pipefail
ZIP="$(realpath "$1")"
WORK="$(mktemp -d /tmp/margatlas_verify_XXXX)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
unzip -q "$ZIP"
cd margatlas-*/
echo "== clean tree: $(pwd)"
test ! -e processing/.venv && test ! -e frontend/node_modules && test ! -e .env && echo "no environment, no secrets present"
cp .env.example .env
time scripts/check.sh
echo "RELEASE REPRODUCED"
