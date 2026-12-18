#!/usr/bin/env bash
# M02 mobile gate: build, JVM unit tests, Kotlin->Python package round trip, and (if a device/emulator is
# attached) instrumented tests + validation of the package the lifecycle test produced on the device.
# Memory note (12-16 GB laptops): the Gradle daemon is stopped before instrumented tests run.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP=org.margatlas.capture
cd "$ROOT/mobile"
echo "== build + unit tests"
./gradlew assembleDebug assembleDebugAndroidTest testDebugUnitTest -q
python3 - <<'PY'
import glob, xml.etree.ElementTree as E
t = f = s = 0
for x in glob.glob("app/build/test-results/testDebugUnitTest/*.xml"):
    r = E.parse(x).getroot(); t += int(r.get("tests")); f += int(r.get("failures")) + int(r.get("errors")); s += int(r.get("skipped"))
print(f"unit tests: {t} run, {f} failed, {s} skipped"); raise SystemExit(1 if f else 0)
PY
./gradlew --stop -q || true
echo "== Kotlin-written packages validated by the Python validator"
cd "$ROOT/processing"
for d in "$ROOT"/mobile/app/build/test-packages/*/; do uv run margatlas validate "$d"; done
if ! adb get-state >/dev/null 2>&1; then
  echo "== no device/emulator attached: instrumented tests NOT run"; exit 0
fi
cd "$ROOT/mobile"
adb install -r -t app/build/outputs/apk/debug/app-debug.apk >/dev/null
adb install -r -t app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk >/dev/null
run() { adb shell am instrument -w -r "$@" $APP.test/androidx.test.runner.AndroidJUnitRunner | tee /dev/stderr | grep -qE "^OK \("; }
echo "== instrumented: permission denied (revoked from host)"
adb shell am force-stop $APP
for p in CAMERA ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION; do adb shell pm revoke $APP android.permission.$p || true; done
run -e class $APP.PermissionDeniedTest
echo "== instrumented: database, lifecycle, interruption, export"
run -e class $APP.SessionDbTest,$APP.CaptureLifecycleTest
out=$(mktemp -d)
for marker in last_test_survey last_video_survey; do
  id=$(adb shell cat /sdcard/Android/data/$APP/files/$marker.txt 2>/dev/null | tr -d '\r') || true
  [[ -z "$id" ]] && { echo "== $marker: none (test skipped?)"; continue; }
  adb pull "/sdcard/Android/data/$APP/files/surveys/$id" "$out/" >/dev/null
  echo "== Python validation of the package written on the device ($marker: $id)"
  (cd "$ROOT/processing" && uv run margatlas validate --json "$out/$id" > "$out/$id.report.json"; uv run margatlas validate "$out/$id")
done
echo "reports and pulled packages: $out"
