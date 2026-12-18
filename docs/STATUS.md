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
* 2026-12-18 (during M02): validator adds warning `FRAME_TIME_UNCERTAIN` (PTS mapping uncertainty > 2 frame
  intervals). No contract change; existing packages unaffected. Python tests now 79.

## M02 — Android capture app — **at acceptance gate (2026-12-18), emulator-verified only**

### Delivered
`mobile/` Kotlin/Compose app: stationary preflight (permissions, GPS, camera, sensors, GNSS fix, IMU+GNSS
stationarity, storage, thermal, mount confirmation, mount height, tilt), start/stop with motion challenge,
CameraX rear video (FHD target, 30 fps target, fallback, no audio), Camera2 SENSOR_TIMESTAMP anchors,
raw GNSS (GPS_PROVIDER) and 100 Hz-requested accelerometer/gyroscope with measured rates, monotonic events,
Room session index, crash recovery to `partial_error`, auto-stop (storage, thermal, camera error,
interruption), checksummed manifest (atomic write), offline ZIP export. See docs/MOBILE.md.

### Verified (executed 2026-12-18)
| Check | Command | Result |
|---|---|---|
| Build | `cd mobile && ./gradlew assembleDebug` | success |
| JVM unit tests | `./gradlew testDebugUnitTest` | 18 run, 0 failed |
| Kotlin → Python contract round trip | `scripts/check_mobile.sh` | 2 unit-test packages VALID |
| Instrumented (emulator `margatlas_api34`, API 34) | `scripts/check_mobile.sh` | 5 run, 0 failed |
| Emulator-written packages (interruption; 6 s video) | pulled + `margatlas validate` | VALID, labelled synthetic |
| Python gate after validator change | `scripts/check.sh` | 79 passed |

Emulator-only measurements (not field data): 1280×720 H.264 (FHD unsupported by emulated camera),
168 encoded frames / 169 camera anchors, 29.91 fps median, IMU 100.0 Hz, GNSS 1 Hz, first camera anchor
189 ms after the CameraX Start callback (hence PTS 0 is anchored to camera timestamps, ±250 ms bound).

Bug found and fixed by tests: camera callback executor terminated after activity finish → relaunched
activity could not record.

### Not verified / blockers
* **No real phone attached**: real-device rates, video/sensor offset, GNSS quality, vibration, thermal,
  low storage, incoming-call interruption and SAF export UI are untested. Procedure: docs/MOBILE.md
  "Device test procedure" (steps 1–11).
* PTS uncertainty 250 ms is a conservative bound, not a measurement.
* `calibration.json` not produced on the phone (M05); calibration ID only kept in notes.
* CI `mobile` job written, never run (no remote).
