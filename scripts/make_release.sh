#!/usr/bin/env bash
# Build the clean reproducible release from the committed tree only (git archive: no untracked files, no .env,
# no data, no models, no build output). Refuses a dirty tree and scans the ZIP for files that must never ship.
#   scripts/make_release.sh            -> dist/margatlas-<commit>.zip (+ debug APK if built) + SHA256SUMS
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [ -n "$(git status --porcelain)" ]; then echo "refusing: uncommitted changes (commit first)"; exit 1; fi
SHA="$(git rev-parse --short=12 HEAD)"
mkdir -p dist
ZIP="dist/margatlas-$SHA.zip"
git archive --format=zip --prefix="margatlas-$SHA/" -o "$ZIP" HEAD
python3 - "$ZIP" <<'PY'
import re, sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
bad, big = [], []
deny = re.compile(r"(^|/)(\.env|.*\.env|local\.properties|.*\.(pt|pth|onnx|ckpt|keystore|jks|apk|aab|mp4|mkv|pem|key|p12))$", re.I)
secret = re.compile(rb"(-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{36}|xox[baprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9]{32,})")
for i in z.infolist():
    n = i.filename
    if deny.search(n) and not n.endswith(".example"):
        bad.append(n)
    if i.file_size > 20 * 2**20:
        big.append(f"{n} ({i.file_size >> 20} MiB)")
    if i.file_size < 5 * 2**20 and not n.endswith("/"):
        if secret.search(z.read(n)):
            bad.append(f"{n} (secret-like content)")
if bad or big:
    print("refusing release:", *bad, *big, sep="\n  "); sys.exit(1)
print(f"scan ok: {len(z.infolist())} entries, no secrets / weights / footage / keystores, no file > 20 MiB")
PY
APK="mobile/app/build/outputs/apk/debug/app-debug.apk"
OUT=("$ZIP")
if [ -f "$APK" ]; then
  VER="$(python3 -c "import json;print(json.load(open('mobile/app/build/outputs/apk/debug/output-metadata.json'))['elements'][0]['versionName'])")"
  cp "$APK" "dist/margatlas-capture-$VER-debug.apk"; OUT+=("dist/margatlas-capture-$VER-debug.apk")
  echo "APK: debug-signed build for sideloading only (no release keystore in the project)"
else
  echo "APK: not built (cd mobile && ./gradlew assembleDebug) - release ZIP contains the sources"
fi
(cd dist && sha256sum "${OUT[@]#dist/}" > SHA256SUMS)
cat dist/SHA256SUMS
