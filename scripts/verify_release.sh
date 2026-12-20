#!/usr/bin/env bash
# Reproduce from a clean setup: unpack a release ZIP into a fresh temporary directory (no .venv, no node_modules,
# no data, no models) and run the complete quality gate there.
#   scripts/verify_release.sh dist/margatlas-<commit>.zip
#   ANDROID_SDK=/path/to/Android/Sdk scripts/verify_release.sh ...   -> also builds the APK + JVM unit tests from the ZIP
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
if [ -n "${ANDROID_SDK:-}" ]; then
  echo "== Android build + unit tests from the clean tree"
  (cd mobile && echo "sdk.dir=$ANDROID_SDK" > local.properties && ./gradlew assembleDebug testDebugUnitTest -q && ./gradlew --stop -q)
  ls -l mobile/app/build/outputs/apk/debug/app-debug.apk
  if [ -n "${APK_OUT:-}" ]; then cp mobile/app/build/outputs/apk/debug/app-debug.apk "$APK_OUT"; fi
else
  echo "== Android build SKIPPED (set ANDROID_SDK to include it)"
fi
echo "RELEASE REPRODUCED"
