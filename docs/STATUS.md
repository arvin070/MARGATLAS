# Status

## M01 — repository, contracts, validator, fixtures — **at acceptance gate (2026-12-18)**

### Delivered
* Monorepo: `processing/ schemas/ fixtures/ tests/ scripts/ docs/` implemented; `mobile/ backend/
  frontend/` hold only READMEs (later modules, nothing implemented).
* Contracts v0.1.0 (Pydantic + 19 JSON Schemas): SurveyManifest, DeviceCalibration, VideoSegment (+
  PtsMapping), FramePTS, CameraFrameTimestamp, GNSSSample, IMUSample, SessionEvent, PoseEstimate,
  RoadSegment, WidthSample, VisualDetection, AssetObservation, HazardRecord, EvidenceReference,
  Uncertainty, Provenance, ReviewEvent, RunRecord.
* Streaming survey-package validator, JSONL record validator (duplicate IDs), deterministic synthetic
  generator, CLI, EndeavourOS setup script, `.env.example`, `scripts/check.sh`, GitHub Actions workflow.

### Verified (actually executed on the dev laptop, 2026-12-18)
| Check | Command | Result |
|---|---|---|
| Unit + fixture + portable-schema tests | `cd processing && uv run pytest` | 78 passed, 0 skipped |
| Lint / format | `uv run ruff check …` / `ruff format --check …` | clean |
| Schema drift | `uv run margatlas schemas check` | 19 up to date |
| Fixture reproducibility | `uv run python ../scripts/make_fixtures.py --check` | byte-for-byte |
| Clean setup | fresh `git clone` → `scripts/setup_endeavouros.sh` | all checks passed |
| Valid fixture | `margatlas validate fixtures/synthetic/valid_minimal` | VALID (info: SYNTHETIC_DATA) |
| Invalid fixtures (14 packages) | parametrized test | each fails with its expected code |
| Invalid records (7 files) | parametrized test | each fails with a specific message |
| Video path | `test_package_with_video_and_camera_anchors` (ffmpeg n9.1) | passed |

Covered failure classes: wrong/non-monotonic timestamps, float-seconds instead of integer ns, naive or
non-UTC datetimes, UTC seconds-vs-ms, units (cm mount height, deg/s gyro, mg accel, uncertainty unit
mismatch), coordinates (latitude range, [lon, lat] per-position ranges, non-UTM local CRS), missing
evidence, duplicate IDs (in-file and cross-file), duplicate file paths, wrong ID prefix, path traversal
and symlink escape, tampered files (SHA-256), missing files, unlabelled synthetic data, mock GNSS in a
`recorded` package, missing recording stop.

### Not verified / limitations
* CI workflow (`.github/workflows/ci.yml`) has **not been run** — no remote was pushed (not permitted).
* All data is synthetic; nothing here demonstrates field accuracy. No models, datasets or targets measured.
* In-range lat/lon swaps (e.g. both values valid) are not detectable by contracts alone.
* Cross-field rules are Pydantic-only (documented in CONTRACTS §12); Kotlin/TS must re-implement or call
  the Python validator.
* Repository license not chosen; PostGIS not installed; Docker daemon inactive (not needed yet).

### Migrations
* None (first contract version 0.1.0).

## M02 — Android capture — not started
