# Runbook: setup, processing and testing commands (M19)

All commands are run from the repository root unless noted. They have been tested on EndeavourOS (Arch Linux) with
uv 0.13.15, Python 3.12, Node 20.18, PostgreSQL 18 and ffmpeg.

## Setup from a clean checkout

```bash
scripts/setup_endeavouros.sh            # reports missing tools (add --install to pacman-install git/uv/ffmpeg) and sets up Python; or manually:
cd processing && uv sync --locked --extra vision --extra backend --extra reports && cd ..
cd frontend && npm ci && cd ..
```

## Quality gate (everything below in one command)

```bash
scripts/check.sh                        # lint, format, schema drift, fixtures, pytest, dashboard (unit + build + integration)
scripts/check_dashboard.sh              # dashboard only (starts a throw-away PostgreSQL + API + 2 synthetic surveys)
scripts/check_mobile.sh                 # Android build + JVM unit tests (+ instrumented tests if an emulator is attached)
```

## Individual test suites

```bash
cd processing
uv run pytest                                    # all Python tests (PostgreSQL tests need initdb / pg_ctl on PATH)
uv run pytest tests/test_security.py -v          # authentication, roles, IDOR, injection, throttling, redaction
uv run pytest tests/test_exports.py -v           # GIS exports read back with GDAL/OGR, reports
cd ../frontend && npm test                       # dashboard unit tests
MARGATLAS_STACK=/tmp/mstack/stack.json npm run test:integration   # against a running scripts/dashboard_stack.py
```

## Demo / local stack (synthetic data only)

```bash
cd processing
uv run --extra backend --extra reports python ../scripts/dashboard_stack.py --dir /tmp/mstack --port 8765 --seed-history --seed-video
# --seed-video: synthetic video survey, TEST-DOUBLE detections (needs ffmpeg)
# READY -> http://127.0.0.1:8765/app/ ; local test accounts in /tmp/mstack/stack.json (never commit it); Ctrl-C stops
```

## Processing a survey

Recommended: through the backend (dashboard *Surveys* → *Upload* → *Process*, or the API). The worker runs M03 →
M13, skips stages whose inputs are missing (with the reason) and imports the results.

```bash
cd processing
uv run margatlas validate <package_dir>                     # M01 validation (also run on upload)
uv run margatlas import <package.zip>                       # into the local data store (CLI workflow)
uv run margatlas process <package_dir>                      # M03 ingest / sync / quality -> run directory
uv run margatlas align <package_dir> --ingest-run <M03 run dir>   # M04 path, length, chainage, segments
# M05-M13: calibrate / orientation / width / damage detect / track / locate / motion / hazards / assess
#          (module docs list the arguments: CALIBRATION, WIDTH, DAMAGE, TRACKING, POSITIONING, MOTION, HAZARD_FUSION, ASSESSMENT)
uv run --extra backend --extra reports margatlas backend export <survey_id> --format kmz --out exports/ [--evidence]
uv run margatlas evaluate --out eval_run/ [--quick] [--field field.json] [--damage-model <dir>]   # M18 evaluation
```

## Synthetic data

```bash
uv run margatlas synth /tmp/synthetic_survey --duration 90  # a SYNTHETIC package (labelled; never a field result)
uv run --extra backend --extra reports python ../scripts/make_demo.py   # regenerates examples/ (needs PostgreSQL binaries)
```

## Module CLI reference (run inside `processing/`; arguments in each module's doc)

```bash
uv run margatlas validate ../fixtures/synthetic/valid_minimal       # human-readable report
uv run margatlas validate --json <package_dir>                       # machine-readable report
uv run margatlas records ../fixtures/records/valid_records.jsonl     # validate JSONL contract records
uv run margatlas synth /tmp/pkg --video                              # SYNTHETIC package (needs ffmpeg)
uv run margatlas import <package_dir|zip>                            # validate + store read-only (M03)
uv run margatlas process <survey_id>                                 # sync, associate, frame quality (M03)
uv run margatlas verify-run <run_dir> <survey_id>                    # reproducibility check (M03)
uv run margatlas align <survey_id>                                   # travelled path, length, chainage (M04)
uv run margatlas calibrate intrinsics|mount ...                      # camera + mount calibration (M05)
uv run margatlas project / orientation ...                           # pixel->road, IMU attitude (M05)
uv run margatlas damage prepare|train|evaluate|detect ...            # road-damage detection (M06)
uv run margatlas assets taxonomy|export-labels|import-labels|...     # roadside assets (M07)
uv run margatlas fuse <survey_id> --ingest-run ... --detections ...  # geolocate + fuse detections (prototype)
uv run margatlas width run <survey_id> --ingest-run ... --orientation-run ...  # carriageway width (M08)
uv run margatlas track <survey_id> --ingest-run ... --detections ...      # tracking + duplicates (M09)
uv run margatlas locate run <survey_id> --tracking-run ... --orientation-run ...  # object geolocation (M10)
uv run margatlas motion <survey_id> --alignment-run ...                  # vibration evidence (M11, not IRI)
uv run margatlas hazards <survey_id> --alignment-run ... --positioning-run ... --motion-run ...  # (M12)
uv run margatlas assess run <survey_id> --hazards-run ...                  # assessment + recommendations (M13)
uv run --extra backend margatlas backend migrate|serve|worker|create-user  # API + jobs (M14)
uv run --extra backend python ../scripts/dashboard_stack.py --dir /tmp/mstack --seed-synthetic  # local stack (M15)
../scripts/check_dashboard.sh                                              # dashboard gate (M15)
uv run margatlas schemas export                                      # regenerate ../schemas
uv run python ../scripts/make_fixtures.py                            # regenerate ../fixtures
../scripts/check.sh                                                  # lint + format + drift + tests
../scripts/check_mobile.sh                                           # Android build/tests + package round trip
```

Exit status is 0 when valid, 1 when invalid.

