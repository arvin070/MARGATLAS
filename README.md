# MARGATLAS

Low-cost smartphone road surveying and infrastructure hazard intelligence (Road Safety Hackathon 2027,
Team Magnum Opus, Chennai Institute of Technology; also scoped against KKH-18).

> **Status: M01 (contracts), M02 (Android capture app, emulator-verified) and M03 (ingestion, timestamp
> synchronisation, survey quality) M04 (travelled path, length, chainage)
> M05 (camera calibration, orientation, ground projection) and a
> baseline M06 (road-damage detection, targets not met) the M07 asset pipeline (no class
> validated yet — no labelled data) a fusion prototype (simulation-verified) M08 carriageway width, M09 multi-frame tracking M10 offset-corrected geolocation, M11 motion/vibration evidence, M12 multimodal hazard fusion, M13 hazard assessment (all synthetic-tested; no field validation) the M14 backend (FastAPI + PostgreSQL; PostGIS path untested here) the M15 dashboard (React/MapLibre; tested against the real backend with synthetic data) M16 GIS export / reports (GeoJSON, KML, KMZ, HTML, PDF; synthetic data, read back with GDAL) M17 survey history (synthetic repeated surveys; no forecasts) and M18 evaluation / privacy / security (see docs/EVALUATION.md: no field validation exists; M06 detection targets not met on the public dataset) done.** No trained model exists yet. All data in this repository is **synthetic**
> and labelled as such; no field survey has been run.
> See [docs/STATUS.md](docs/STATUS.md).

## Repository layout

| Path | Contents | Module |
|---|---|---|
| `processing/` | Python package `margatlas`: contracts, validator, synthetic generator, ingestion ([docs/INGEST.md](docs/INGEST.md)), alignment/chainage ([docs/ALIGNMENT.md](docs/ALIGNMENT.md)), calibration ([docs/CALIBRATION.md](docs/CALIBRATION.md)), damage detection ([docs/DAMAGE.md](docs/DAMAGE.md)), assets ([docs/ASSETS.md](docs/ASSETS.md)), fusion prototype ([docs/FUSION.md](docs/FUSION.md)), width ([docs/WIDTH.md](docs/WIDTH.md)), tracking ([docs/TRACKING.md](docs/TRACKING.md)), geolocation ([docs/POSITIONING.md](docs/POSITIONING.md)), motion ([docs/MOTION.md](docs/MOTION.md)), hazard fusion ([docs/HAZARD_FUSION.md](docs/HAZARD_FUSION.md)), assessment ([docs/ASSESSMENT.md](docs/ASSESSMENT.md)), backend ([docs/BACKEND.md](docs/BACKEND.md)), GIS export and reports ([docs/EXPORTS.md](docs/EXPORTS.md)), survey history ([docs/HISTORY.md](docs/HISTORY.md)), CLI | M01, M03–M14, M16, M17 |
| `schemas/` | Portable JSON Schema (draft 2020-12) generated from the Pydantic contracts | M01 |
| `fixtures/` | Tiny **synthetic** valid/invalid survey packages and JSONL record fixtures | M01 |
| `tests/` | Cross-language contract tests (fixtures checked against exported JSON Schema) | M01 |
| `scripts/` | Setup, quality gate, fixture regeneration | M01 |
| `docs/` | Architecture, contracts, data exchange, environment, status, roadmap | M01 |
| `mobile/` | Kotlin Android capture app ([docs/MOBILE.md](docs/MOBILE.md)) | M02 |
| `backend/` | pointer only: the backend lives in `processing/src/margatlas/backend/` ([docs/BACKEND.md](docs/BACKEND.md)) | M14 |
| `frontend/` | React/TypeScript/MapLibre dashboard ([docs/DASHBOARD.md](docs/DASHBOARD.md)) | M15 |

## Setup (EndeavourOS / Arch Linux)

```bash
git clone <this repo> margatlas && cd margatlas
scripts/setup_endeavouros.sh            # reports tools; add --install to pacman-install git/uv/ffmpeg
```

The script installs a uv-managed CPython 3.12 (the system Python 3.14 is not used: later ML/geo
wheels target 3.12), runs `uv sync --locked` from `processing/uv.lock`, copies `.env.example` to
`.env`, and runs the full quality gate.

Manual equivalent:

```bash
cd processing
uv python install 3.12
uv sync --locked
uv run pytest
```

## Everyday commands (run inside `processing/`)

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

## Ground rules (apply to every module)

* Recorded, inferred, synthetic and human-verified data are kept apart (`data_status`) and never mixed.
* SI units in field names; WGS84 `[lon, lat]`; UTM for metric work; monotonic `t_mono_ns` + UTC anchors.
* Every inferred value keeps evidence, provenance, algorithm/model version, quality flags and uncertainty.
  Unknown is `null` with a reason, never an invented number.
* Raw survey data is never modified and never committed (`.gitignore` blocks `data/`, `surveys/`, `*.mp4`).
* Data stays local by default. Engineers make the final engineering decisions (`ReviewEvent`).
* Capture is mounted, hands-free, offline, started/stopped while stationary.

Docs: [ARCHITECTURE](docs/ARCHITECTURE.md) · [CONTRACTS](docs/CONTRACTS.md) ·
[DATA_EXCHANGE](docs/DATA_EXCHANGE.md) · [MOBILE](docs/MOBILE.md) · [INGEST](docs/INGEST.md) · [ALIGNMENT](docs/ALIGNMENT.md) · [CALIBRATION](docs/CALIBRATION.md) · [DAMAGE](docs/DAMAGE.md) · [ASSETS](docs/ASSETS.md) · [FUSION](docs/FUSION.md) · [WIDTH](docs/WIDTH.md) · [WIDTH_VALIDATION](docs/WIDTH_VALIDATION.md) · [TRACKING](docs/TRACKING.md) · [POSITIONING](docs/POSITIONING.md) · [MOTION](docs/MOTION.md) · [HAZARD_FUSION](docs/HAZARD_FUSION.md) · [ASSESSMENT](docs/ASSESSMENT.md) · [ASSESSMENT_RULES](docs/ASSESSMENT_RULES.md) · [BACKEND](docs/BACKEND.md) · [ENVIRONMENT](docs/ENVIRONMENT.md) ·
[ROADMAP](docs/ROADMAP.md) · [STATUS](docs/STATUS.md)
