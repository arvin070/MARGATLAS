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

## M03 — Ingestion, timestamp synchronisation, survey quality — **at acceptance gate (2026-12-18)**

### Delivered
`margatlas import | process | verify-run`; importer (dir/zip, zip guards, SHA-256 integrity, read-only store,
import records), ffprobe metadata + exact packet PTS, camera-anchor synchronisation with drift and explicit
ambiguity, GNSS clock model, gap-aware GNSS interpolation with timing-propagated position uncertainty, IMU
window statistics and uniform grid (short gaps only), sequential frame extraction, contrast-normalised
blur + low-light metrics, survey quality grade, versioned reproducible run directories. Dependencies added
(licences checked on PyPI 2026-12-18): numpy 2.5.5 (BSD-3-Clause), scipy 1.18.1 (BSD-3-Clause),
opencv-python-headless 5.1.0.95 (Apache-2.0). Details and method limits: docs/INGEST.md.

### Verified (executed 2026-12-18)
| Check | Result |
|---|---|
| `scripts/check.sh` (lint, format, 24 schemas, fixture reproducibility, tests) | ALL CHECKS PASSED, 109 tests |
| M03 tests: corrupted files (hash, truncated video, garbage zip), invalid manifests, zip traversal/symlink, missing sensors (gyro, anchors), clock drift (GNSS 200 ppm, video 40/50 ppm), dropped frames, timestamp mismatch (−90 ms manifest), GNSS dropout, blur/low-light, reproducibility, raw data unchanged | 30 passed |
| Emulator packages from M02 imported + processed | imported; grade `limited` (ambiguous sync ±76 ms; 68 % frames positioned) |
| Benchmark (synthetic test pattern, CPU) | 720p/120 s: 3.8 s, 222 MB; 1080p/300 s: 10.7 s, 282 MB |

### Migrations
* `margatlas.__version__` 0.1.0 → 0.3.0: committed fixtures regenerated (only `generator_version` and
  `capture_app_version` strings changed). Contracts: five new (0.1.0), none changed.
* Synthetic generator gained scenario options (defaults keep output identical).

### Not verified / limitations
* No real phone recording exists; all results are synthetic or emulator.
* Blur/low-light thresholds provisional (synthetic patterns); real-footage decode speed unknown.
* Rolling-shutter row timing and intra-segment encoder latency variation not modelled.

## M04 — Road alignment, length and chainage — **at acceptance gate (2026-12-18)**

### Delivered
`margatlas align | verify-alignment`: GNSS validation statuses, spike + innovation-gate outlier rejection,
IMU+GNSS stationary detection with zero-velocity updates, constant-velocity Kalman/RTS smoothing with Doppler,
true heading, WGS84 geodesic raw/filtered/smoothed lengths, 100 m segmentation, chainage with endpoint
uncertainty, explicit gap handling (null length, lower-bound chord, EXTRAPOLATED), spatial quality grade,
optional authorised-reference comparison, GeoJSON tracks/segments, RoadSegment records. Raw and filtered
tracks preserved alongside the smoothed travelled path. Details: docs/ALIGNMENT.md.

### Verified (executed 2026-12-18)
| Check | Result |
|---|---|
| `scripts/check.sh` | ALL CHECKS PASSED, 124 tests, 26 schemas |
| M04 tests (15): stationary drift, noisy coordinates, outliers, curves, missing GPS, known reference distances, pipeline, reproducibility, reference matching | 15 passed |
| `scripts/evaluate_m04.py` (synthetic, 8 scenarios x 20 seeds) | smoothed mean abs error 0.09–1.19 % except gap-on-curve −10.4 % (flagged); see docs/ALIGNMENT.md |
| M03 synthetic survey aligned + `verify-alignment` | reproduced |

Bugs found by tests and fixed: stops were misreported as GNSS gaps (vertex vs fix intervals); run.json
recorded the alignment module as `processing.ingest`.

### Migrations
* `RoadSegment.geometry_kind` added (optional, default `travelled_path`); 0.1.0 records without it read as
  travelled_path. Schemas regenerated (26).
* `runs.run_id_for` / `RunWriter` take a module name; `normalized_sha256` added for reproducibility checks
  that ignore `created_utc`.

### Not verified / limitations
* No field data: length accuracy against a surveyed reference is unmeasured; the 2 % target is not claimed.
* Simulator error model (Gauss–Markov + white) is an assumption; multipath bias/urban canyons not modelled.
* Chainage σ excludes path-shape error; gap chords are lower bounds (−10 % on a curved 30 s gap, synthetic).
* No map matching is performed without an authorised reference supplied by the user.

## M05 — Camera calibration and orientation estimation — **at acceptance gate (2026-12-18)**

### Delivered
`margatlas calibrate intrinsics | calibrate mount | project | orientation`: checkerboard intrinsics (images or
calibration video) with residuals/coverage/grade, distortion correction, resolution profiles (aspect-change
refused), stationary mount workflow (tape height, ground-board PnP, IMU rest attitude, independent scale check),
camera↔vehicle transforms, gated complementary filter + gravity compensation, flat-road ground plane, pixel→road
projection with uncertainty and rejection rules, deterministic calibration store. Conventions: docs/CALIBRATION.md.

### Verified (executed 2026-12-18)
| Check | Result |
|---|---|
| `scripts/check.sh` | ALL CHECKS PASSED, 146 tests, 28 schemas |
| M05 tests (22): conventions (incl. Kotlin cases), intrinsics recovery, few views, resolution mismatch, undistort, profiles, ground pose, foreshortening, known-size scale check (+ wrong height fails), projection round trip/analytic/rejections, static tilt, braking, store determinism, mount workflows, survey orientation, mismatched calibrations | 22 passed |
| Synthetic end-to-end CLI (1280×720) | intrinsics RMS 0.094 px; mount pitch −11.99° (−12), roll 1.48° (1.5); scale +0.24 % mean → verified |

Bugs found by tests and fixed: OpenCV 5 SB detector returns (N,2) corners; 180° board corner-order ambiguity;
foreshortened far boards gave duplicate corners (now refused); magnitude-only accelerometer gating left a 9° tilt
bias under braking (direction gate added).

### Not verified / limitations
* Synthetic renders only; no calibration of the real survey phone (needs a calibration video and road-board images).
* Flat-road, no-crossfall model; suspension/rider motion and rolling shutter unmodelled; yaw unobservable.
* Calibration is applied offline by ID; the app does not yet ship calibration.json.

## M06 — Road damage intelligence — research (2026-12-18)

Findings in docs/research/M06_DATASETS_AND_MODELS.md (official pages read; gaps marked unverified).
Summary: RDD2022 (CC BY-SA 4.0 per authors' README; figshare record has no licence set) is the only verified
source with forward-view smartphone images including India; it supports 4 box classes (D00, D10, D20, D40).
Its US subset is Google Street View imagery (exclude unless cleared). Crack500 has no licence; CrackForest and
merged crack sets are non-commercial/unlicensed; RDD2020 Mendeley copy is CC BY-NC 3.0. No verified data for
edge failure, waterlogging, ravelling, surface deterioration or damaged shoulders → excluded. SegFormer/MiT
weights are NVIDIA non-commercial; Ultralytics is AGPL-3.0; YOLOX/RT-DETR/RTMDet code Apache-2.0 (weights terms
not stated). Blocking decision: intended licence/release model of MARGATLAS (determines detector choice).

## M06 — implementation — **at acceptance gate (2026-12-18), targets NOT met**

### Delivered
`margatlas damage prepare | train | evaluate | detect`: ranged-download of RDD2022 country subsets from the official
figshare file (CRC-verified), VOC validation/conversion, ORB-verified near-duplicate grouping with leakage audit,
group-level splits, augmentation, CPU-only time-budgeted resumable training (torchvision Faster R-CNN
MobileNetV3-FPN, BSD-3 code, COCO_V1 weights), NumPy COCO-style evaluator (AP50, AP50:95, per-class P/R/F1),
validation-selected thresholds, model registry with model cards, frame inference → `VisualDetection` records with
video-frame evidence + crops, CPU fallback (GPU never used: CPU-only torch build). Details: docs/DAMAGE.md.

### Verified (executed 2026-12-18)
| Check | Result |
|---|---|
| `scripts/check.sh` (now installs CPU `vision` extra) | ALL CHECKS PASSED, 162 tests |
| M06 tests (16): evaluator vs hand-computed AP/P/R, duplicates/wrong class/IoU, val→test thresholds, VOC validation, ORB grouping + leakage audit (and naive split detected as leaking), deterministic splits, flip geometry, ranged ZIP + CRC failure, CPU device policy, detector round trip, survey detection → valid VisualDetection JSONL | 16 passed |
| RDD2022 India/Czech/China_MotorBike prepared (12,512 images) | 0 linked cross-split pairs; 556 borderline |
| CPU training + evaluation | test mAP50 0.316 (India 0.188, Czech 0.065, China_MotorBike 0.384); micro P 0.455, R 0.297 |

### Not met / limitations
* Precision/recall targets not met; potholes underfit at 416 px; India D10 has too few examples.
* Only RDD2022 four box classes; no masks; five requested categories excluded (no licensable labelled data).
* No evaluation on MARGATLAS field captures (none exist); detections flagged `MODEL_UNVALIDATED`.
* Japan excluded by team decision; US (Street View) and Norway not used.
* Licence: RDD2022 CC BY-SA 4.0 (authors' README) + COCO-derived pretrained weights → not cleared for commercial use.

## M06 — GPU training run (2026-12-19)

Model `rddfrcnn-4ddba8d46fa5` (GPU allowed by the team): test mAP50 0.418 (CPU baseline 0.316), micro P 0.538 /
R 0.403 / F1 0.461; India 0.228, Czech 0.140, China_MotorBike 0.572. Targets still not met; India train-sample mAP50
0.77 vs test 0.23 → generalisation gap. Training dirs are now keyed by configuration hash (no accidental resume of a
different configuration); `damage train/evaluate --device cuda`; `vision-cuda` extra (conflicts with `vision`).
Details: docs/DAMAGE.md.

## M07 — Roadside asset and pedestrian-infrastructure intelligence — **at acceptance gate (2026-12-19), no class validated**

### Delivered
Coverage research (COCO covers none of the 10 categories; Vistas covers 5 with CC BY-NC weights; IDD/Vistas need
registration), asset taxonomy with definitions/guidelines/support levels, `AssetObservation` extension
(classification_status confirmed/uncertain/unsupported, confidence, frame fields, bbox, mask polygon, streetlight
operational_status = not_assessed), CVAT labelling export/import with validation, route + near-duplicate grouped
splits with audit, independence gate for test evaluation, asset training/evaluation reusing the M06 stack (generic
class lists, `assetfrcnn` model cards with validated_classes), survey observation run with coverage report that
never infers absence. CLI `margatlas assets taxonomy|export-labels|import-labels|build-index|train|evaluate|observe`.
Details: docs/ASSETS.md.

### Verified (executed 2026-12-19)
| Check | Result |
|---|---|
| `scripts/check.sh` | ALL CHECKS PASSED, 170 tests, 28 schemas |
| M07 tests (8) | passed |

### Not met / blockers
* **Per-class precision/recall not measured**: no independently labelled asset data exists (needs MARGATLAS captures
  labelled with the provided workflow, or registered access to IDD/Vistas by the team).
* No asset model trained (nothing to train on); positions not geolocated; no masks predicted.

### Migrations
* `AssetClass` + `AssetObservation` additive fields (defaults keep 0.1.0 records valid); schemas regenerated.
* `ImageRecord` gains optional route / labelling_mode / source_task; `train_model` takes prefix/licence/extra card;
  `detect_survey` / `observe_survey` create the runs directory if missing (bug found by M07 test).

### M06 note
A ResNet50-FPN v2 backbone was benchmarked for a future M06 improvement run: with AMP 0.56 s / batch of 4 at 720 px,
2.6 GB GPU (without AMP 1.03 s, 4.5 GB); not trained yet (M07 prioritised by the team).

## Fusion prototype (committed as "M08" in e68ff0d, before the team's M08–M10 briefs) — **prototype, simulation only**

Renumbered: the team defined M08 = carriageway width, M09 = tracking / duplicate removal, M10 = spatial
verification; this prototype will be reworked in M09/M10. Scope at the time: next stage of the original architecture. `margatlas fuse`: pose interpolation (M04),
ground projection (M05) with rejection, world covariance, Mahalanobis association, inverse-variance fusion with
pose-variance floor, chainage/side, `DefectObservation` (new) and positioned `AssetObservation`. Synthetic evaluation
(7 scenarios × 10 seeds): duplicates 0.0–1.4 %, median geolocation error 1.20–1.38 m (3.56 m at GNSS σ 3 m).
Tests: 9 M08 tests; full suite 180 passed (run inside the CUDA environment while GPU training was running; the
`check.sh` sync would have swapped torch). Details: docs/FUSION.md.

Not verified: any field data; surveyed reference points needed for real geolocation error.
Migrations: ID prefix `dfo` added (ID pattern + all schemas regenerated, 29 schemas); `DefectObservation` contract.

## M06 — improved training run — **done (2026-12-19)**
Model `rddfrcnn-6c7e7729eeac` (ResNet50-FPN v2, AMP, multi-scale, scale-crop / motion-blur / noise augmentation,
per-epoch validation-sample selection → epoch 6, 214 min on the RTX 3050). Test (all 3 countries) mAP50 0.539
(was 0.418), P 0.58 / R 0.48 / F1 0.53; India 0.314, Czech 0.248, China_MotorBike 0.706; potholes AP 0.43.
India train-sample vs test gap 0.50 vs 0.31 (was 0.77 vs 0.23). **Provisional targets (P ≥ 85 %, R ≥ 80 %) still
not met.** Not verified on MARGATLAS field captures (detections keep `MODEL_UNVALIDATED`). Details: docs/DAMAGE.md.

## M08 — Carriageway width measurement and road geometry — **done (2026-12-19, SYNTHETIC only)**

### Delivered
* `processing/src/margatlas/width/`: distortion-corrected IPM + ground homography, per-frame IMU pitch/roll from the
  M05 orientation run, training-free road-surface segmentation + marking detection, boundary extraction, edge-line
  based paved-shoulder differentiation, geometry/pitch check (ρ = (dw/dx)/w), survey-level static pitch bias +
  per-frame Bayesian pitch refinement, perpendicular cross-sections (5–15 m ahead), first-order width uncertainty
  (edge pixels, segmentation, static mount, dynamic attitude), 16 rejection codes, chainage-bin profile, narrow
  sections (below threshold / local constriction), survey pipeline and `margatlas width run|simulate|
  reference-template|import-references|validate`.
* Contracts: `WidthSample` extended (optional fields: measurement kind, rejection code, supporting frame,
  calibration ids, scale/orientation source, confidence, shoulders, sigma components; monocular widths must take
  their scale from the calibrated mount height), new `NarrowRoadSection` (`nrs`), `WidthReference` (`wref`);
  new quality flag `SCALE_UNVERIFIED` (also used by the fusion prototype instead of MOUNT_UNCALIBRATED).
* Field validation workflow: docs/WIDTH_VALIDATION.md, CSV template (docs/templates/), strict all-or-nothing import,
  validation report (MAE, RMSE, bias, coverage, site-bootstrap CI, uncertainty calibration, by pitch / roll / run,
  provisional-target status that refuses to judge below 20 references).
* Synthetic package generator: optional rendered-frame video source (default output unchanged, fixtures identical).

### Verified (SYNTHETIC rendered roads, not field data)
18 M08 tests; full suite 198 passed. Orientation study (`scripts/evaluate_m08_width.py`, 2 seeds × 24 frames,
528 cross-sections attempted per case; docs/benchmarks/m08_width_sim.json):

| Case (SYNTHETIC) | Coverage | MAE m | RMSE m | Bias m | Accepted |err| > 0.5 m |
|---|---|---|---|---|---|
| car, pitch −6° / −10° / −14° / −18° | 0.72 / 0.70 / 0.71 / 0.68 | 0.084 / 0.096 / 0.085 / 0.079 | 0.12 / 0.18 / 0.12 / 0.12 | ≤ 0.03 | 1 / 6 / 2 / 1 |
| two-wheeler lean σ 4°, pitch −10° / −14° | 0.68 / 0.66 | 0.086 / 0.084 | 0.12 / 0.12 | 0.02–0.03 | 2 / 2 |
| same, NO IMU correction | 0.34 / 0.34 | 0.151 / 0.140 | 0.24 / 0.23 | −0.10 / −0.08 | 8 / 5 |
| car, dive σ 1.5° with IMU / NO IMU | 0.53 / 0.55 | 0.073 / 0.280 | 0.10 / 0.42 | 0.02 / −0.25 | 0 / 60 |
| IMU only (no edge-based pitch) / survey bias only | 0.67 / 0.70 | 0.149 / 0.151 | 0.20 / 0.21 | 0.07 / 0.05 | 8 / 13 |
| mount pitch calibration error σ 0.5° | 0.72 | 0.086 | 0.12 | 0.03 | 2 |
| 25 % of frames on a 0.05 m/m taper | 0.61 | 0.188 | 0.27 | 0.15 | 34 |
| shadow band across the road | 0.37 | 0.080 | 0.10 | 0.07 | 0 |
| grade change 4°, parked vehicle, low-contrast verge | 0.00 | — | — | — | 0 |

Stated 1σ contains 72–94 % of errors in the default cases (nominal 68 %: conservative). IMU correction and the
edge-based pitch terms are both needed; tapers are the main remaining bias.

### Not verified
No field data, no independent reference measurements: the 0.30 m MAE target is NOT demonstrated. Real-world
segmentation (worn edges, dust, wet roads, shadows, crowds) untested. No vehicle detector for occluders yet.

## M09 — Multi-frame object tracking and duplicate removal — **done (2026-12-19, SYNTHETIC only)**

### Delivered
* `processing/src/margatlas/tracking/` + `margatlas track`: two-stage (ByteTrack-style) Hungarian association,
  ground gating with relative frame-to-frame covariance, pose-based camera-motion compensation (predicted boxes),
  coarse association-only ground points near the horizon, stationary-camera mode, cannot-link of co-occurring
  tracks, same-frame duplicate detection, visibility-aware lifecycle (exit / loss / re-identification),
  certain-fragment merging with an isolation rule, uncertain links → `CrossTrackCandidate` (pending M10),
  class consistency, multi-frame confidence, best-evidence selection, stable survey-level IDs, association log.
* Contracts `ObjectTrack` (`obs`), `CrossTrackCandidate` (`xtc`); ReviewEvent may target ObjectTrack.
* Research note docs/research/M09_TRACKING.md (ByteTrack, BoT-SORT vs spatial tracking).

### Verified (SYNTHETIC, 10 seeds × 7 scenarios, docs/benchmarks/m09_tracking_sim.json)
Baseline: continuity 0.968, duplicate rate 0.035, incorrect merges 1.3 % of tracks (7 of 120 neighbour pothole
pairs merged), 7 of 677 multi-frame objects never confirmed; fusion prototype 0.765 / 0.211 / 7.8 % (29 pairs);
image-IoU tracker without motion compensation 0.312 continuity. Under GNSS σ 2 m: 0.925 / 0.075 / 1.9 %.
13 M09 tests; full gate (scripts/check.sh) 211 passed.

### Not verified
No annotated field tracks; no appearance cue; cross-track candidates have low precision by design (M10 decides).

## M10 — GNSS + IMU pose fusion and offset-corrected object geolocation — **done (2026-12-19, SYNTHETIC only)**

### Delivered
* `processing/src/margatlas/positioning/` + `margatlas locate run|reference-template|import-references|validate`:
  quality-aware GNSS σ (1 m smartphone floor), GNSS-course + gyro heading fusion with gyro self-calibration and stop
  bridging, camera pose transformation, ground-contact rules, pixel-ray/ground intersection with range, UTM and
  WGS84 output, unresolved rules (no coordinates without a reliable range), Jacobian uncertainty propagation,
  correlated-error GLS multi-frame position with outlier removal, spatial duplicate decisions (merged / kept
  separate / undecided) over M09 candidates and a spatial scan (repeated passes), phone-position tag kept as a
  labelled baseline, field-reference validation workflow.
* Contracts `ObjectLocation` (`loc`), `DuplicateResolution` (`dup`), `ObjectReference` (`oref`).

### Verified (SYNTHETIC, 10 seeds × 8 scenarios, docs/benchmarks/m10_geolocation_sim.json)
Baseline (GNSS σ 1.5 m): M10 median / p95 error 1.69 / 3.50 m vs phone-position tagging 14.2 / 30.3 m; GNSS σ 3 m:
3.32 / 6.78 m; open sky σ 0.8 m: 0.97 / 1.99 m. 95 % radius contains 92–97 % of errors. Multi-frame GLS does not
improve accuracy over one good view (correlated GNSS error dominates). Gyro keeps heading through stops (resolved
0.995 vs 0.976). Duplicates: 49 % of true cross-pass duplicates merged, 50 % undecided, 0.4 % wrongly kept
separate; 1 of 2,961 distinct-neighbour assessments merged. 11 M10 tests; full gate (scripts/check.sh) 222 passed.

### Not verified
No independent field reference positions; real urban GNSS multipath, slopes and cambers untested. Smartphone
accuracy is metre-level; nothing here supports centimetre claims.

## M11 — Road surface motion and vibration intelligence — **done (2026-12-20, SYNTHETIC only)**

### Delivered
`processing/src/margatlas/motion/` + `margatlas motion`: timestamp cleaning and irregular-sampling handling,
gravity compensation that follows mount re-orientation, device→vehicle axes (mount or GNSS-correlated), IMU–GNSS
lag estimate, band-pass filtering, windowed RMS / crest / kurtosis / FFT bands, speed-normalised vibration index,
peak detection, mount quality grade, explainable candidate rules (pothole-like, speed-breaker-like, rough
segment, unclassified shock), stationary vibration gated out, CNN-GRU readiness gate (not trained: no labels),
`MotionEvent` contract (candidate only, "smartphone_vibration_not_iri").

### Verified (SYNTHETIC half-car, held-out seeds 100–109 × 8 scenarios, docs/benchmarks/m11_motion_sim.json)
Baseline: pothole-like recall 0.90 (correct type 0.90), precision 0.84; speed-breaker 0.87 / 0.93; rough segment
0.90 / 0.84; 0 false candidates per km; robust to no gyroscope, 0.5 s clock offset, 25° mount re-orientation and
sampling gaps; rough-segment recall drops to 0.45–0.5 at 6 or 16 m/s. 12 M11 tests; full gate 234 passed.

### Not verified
No field data or independent labels; thresholds provisional; no two-wheeler model; not IRI.

## M12 — Multimodal road hazard evidence fusion — **done (2026-12-20, SYNTHETIC only)**

### Delivered
`processing/src/margatlas/hazards/` + `margatlas hazards [--mode]` / `hazards-validate`: chainage + time
association of camera objects (M09/M10) and IMU events (M11), passage-delay estimation, wheel-traversal
probability, quality-weighted log-likelihood fusion (camera, IMU, mount quality), absence of vibration only a mild
and mount-weighted factor (never invalidating), conflict handling (both hypotheses kept), missing-sensor handling,
IMU-only and geometry (M08 narrow section) hazards, camera-only / IMU-only / multimodal baselines, field ablation
against shared references. HazardRecord extended (optional fields: detection confidence and components, evidence
status, modalities, position status, traversal probability, passage delay, conflicts, explanation, road width).

### Verified (SYNTHETIC common reference, 5 scenarios × 10 held-out seeds, docs/benchmarks/m12_fusion_sim.json)
Baseline: multimodal finds hit potholes 1.00 (camera 0.93), avoided potholes 0.80 (IMU 0), humps 0.93 and rough
stretches 0.90 (camera 0); precision 0.88 vs 0.93 IMU-only (regression: camera false positives remain). Night:
0.99 vs 0.28 camera-only. Loose mount: 0.89 vs 0.93 camera-only (regression). Letting absence invalidate visual
evidence loses 93 % of avoided potholes. 10 M12 tests; full gate 244 passed.

### Not verified
No independently labelled field data; LRs and weights are provisional design choices, not fitted.

## M13 — Hazard assessment and preventive intervention recommendations — **done (2026-12-20, synthetic inputs)**

### Delivered
`processing/src/margatlas/assessment/` + `margatlas assess run|rules`: documented rule table (22 rules;
docs/ASSESSMENT_RULES.md generated from code and checked by a test) for defect severity indicators, measurement
confidence, vulnerable-road-user relevance (two-wheelers, pedestrians), inspection priority and eight
recommendation types; road narrowing, damaged shoulder, road-edge failure candidates, waterlogging indicators,
visible pedestrian infrastructure, segment condition indicators; engineer ReviewEvents (rejected excluded,
confirmed verified). Contracts HazardAssessment, SegmentCondition, InterventionRecommendation (approval status
can only be `pending_engineer_review`).

### Verified
8 M13 tests (rules, independence of severity / measurement / detection confidence, every recommendation rule,
contracts, rules document = code, end-to-end with reviews); full gate 252 passed.

### Not verified
No field calibration of thresholds; no engineer has reviewed the rule table yet (it should be, before use).

## M14 — Backend, spatial database and processing workflow — **at acceptance gate (2026-12-20)**

### Delivered
`processing/src/margatlas/backend/` (extra `backend`) + `margatlas backend migrate|serve|worker|create-user`:
SQLAlchemy models and Alembic migration (19 tables incl. users/roles, surveys, calibrations, jobs, runs,
alignment, segments, widths, defects, assets, motion, hazards, assessments, recommendations, confidence /
uncertainty, evidence files, review decisions, audit log; append-only triggers; optional PostGIS geometry + GIST),
upload with checksum validation, duplicate detection, safe unzip and M01 validation, idempotent processing
requests, DB-backed job queue with leases / retries / stale-lease recovery, reproducible pipeline M03→M13 with
skip / reuse, importer, spatial GeoJSON queries (PostGIS or indexed lon/lat fallback), evidence retrieval
(audited, path-safe), token auth with five roles, human verification with optimistic concurrency and ReviewEvent
export, audit log; `deploy/` Dockerfile + Docker Compose (PostGIS) + .env.example.

### Verified
`tests/test_backend.py` on a real temporary PostgreSQL 18 server: 8 passed, 1 SKIPPED (PostGIS not installed).
Full gate (scripts/check.sh): 260 passed, 1 skipped.

### Not verified
PostGIS code path and the Docker stack were not executed on this machine (no PostGIS, Docker daemon not running);
no TLS, backups or redaction of evidence imagery.

## M15 — Government road safety GIS dashboard — **at acceptance gate (2026-12-20)**

### Delivered
`frontend/` React 19 + TypeScript + MapLibre GL JS dashboard (served by the API at `/app`, or Vite dev server):
network overview, survey upload / processing, interactive map (segments by condition band, damage / asset /
hazard / vibration / width layers, 95 % uncertainty circles at ground scale), chainage strip, width profile,
category / priority / severity / verification / confidence filters, record panel with evidence (decoded photographs,
plotted sensor windows), separate detection / measurement confidence and position uncertainty, persistent engineer
review (records and recommendation approval, optimistic concurrency), processing progress, downloads with
provenance headers, users and audit history. Real / synthetic / unknown origin, verification and "not available" are
labelled separately everywhere. Backend additions: overview, alignment, jobs, segment conditions, users, review
history, recommendation approval, static mount. Fixed an M14 importer bug (alignment length always null). Local stack
`scripts/dashboard_stack.py`; gate `scripts/check_dashboard.sh` (called from `scripts/check.sh`). See DASHBOARD.md.

### Verified (executed 2026-12-20)
| Check | Result |
|---|---|
| Frontend typecheck + unit tests (Vitest, jsdom) | 34 passed |
| Production build | built (MapLibre in its own chunk) |
| Integration: dashboard API client vs live API + PostgreSQL 18 + one synthetic survey processed by M03–M13 | 10 passed |
| Backend tests (`tests/test_backend.py`) | 12 passed, 1 skipped (PostGIS not installed) |
| Full gate `scripts/check.sh` | 264 passed, 1 skipped; dashboard checks passed |
| Browser pane (live stack) | sign-in, overview, map + strip selection, IMU evidence plot, confirm persisted, recommendation approval + history, processing, mobile layout |

### Not verified
Only synthetic data has been displayed (no field survey exists); no photograph shown end to end (the synthetic survey
has IMU-only hazards); not run under Docker / PostGIS; downloads not exercised in a browser (builders unit-tested);
no screen-reader or engineer usability testing; no TLS.

## M16 — GIS export and automated reporting — **at acceptance gate (2026-12-20)**

### Delivered
`processing/src/margatlas/exports/` + extra `reports` (Jinja2, ReportLab): GeoJSON (RFC 7946), KML 2.2 and KMZ
(evidence bundled for authorised roles) with WGS84 lon/lat; alignment as LineString, segments, defects / assets /
hazards as Points, measured hazard regions as Polygons (or LineStrings when only the extent is measured), 95 %
uncertainty circles; full metadata per feature (chainage, category, confidence, uncertainty, model version,
timestamps, evidence references, verification). HTML and PDF reports (summary, road length, width profile,
inventories, hazards, priorities, photographs, uncertainty, verification, limitations) from the same database
snapshot, stamped with a record fingerprint. API `/surveys/{id}/export/{fmt}` (audited), CLI
`margatlas backend export`, dashboard download buttons. The API evidence endpoint now uses the shared evidence reader.

### Verified (executed 2026-12-20)
| Check | Result |
|---|---|
| `tests/test_exports.py` (geometry, ordering, metadata, GDAL/OGR 3.12 read of GeoJSON / KML / KMZ, reports) | 19 passed |
| `tests/test_backend.py` incl. 3 M16 database tests (exports and reports vs database rows, evidence by role, CLI) | 15 passed, 1 skipped (PostGIS) |
| Dashboard integration incl. M16 export test against the live stack | 11 passed |
| PDF visually inspected (synthetic fixture with a test image) | sections, chart, photograph, limitations render |

### Not verified
QGIS and Google Earth not run (GDAL/OGR, QGIS's reader, used instead); synthetic data only; no independent
survey to compare positions against; hazard corridors are centred on the travelled path (edge positions not stored);
photographs unredacted (restricted to evidence roles).

## MVP readiness check before M17 (2026-12-20)

Executed: the backend pipeline with every stage enabled (device + mount calibration, video, the M06 baseline damage
model `rddfrcnn-6c7e7729eeac` on CPU) on a 40 s synthetic package. **Found and fixed:** when the detector returned
no detections the tracking stage raised and the whole job failed, so a road without visible defects could not be
processed. Tracking / geolocation are now skipped with the reason and hazards / assessment still run (regression test
`tests/test_pipeline_mvp.py`). After the fix all stages ran or were skipped with a reason (asset detection: no asset
model configured) in 192 s. Together with M14-M16 (upload, processing, dashboard review, exports executed against a
real PostgreSQL database), the software MVP runs end to end **on synthetic data**. It is not field-validated: no real
survey, M06 targets not met, no M07 class validated, real-device capture untested, PostGIS / Docker not run.

## M17 — Historical road survey intelligence — **at acceptance gate (2026-12-20)**

### Delivered
`processing/src/margatlas/history/`: repeated-survey alignment on the earlier survey's chainage (overlap, direction,
chainage map, registration uncertainty); conservative one-to-one matching of defects, assets and hazards by category
family, positions, uncertainty and evidence, classed confirmed / probable / uncertain; statuses new / persistent /
potentially repaired (never "repaired" without an engineer) / first observed / ambiguous / not judged; width and
condition change; recurring hazard locations across surveys; maintenance history (recommendation decisions,
recorded interventions, engineer repair decisions). Migration `0002_history` (append-only tables), `/history/*` API,
dashboard *Survey history* page, `--seed-history` in the local stack. Comparisons always run forwards in time. No
deterioration forecasts.

### Verified (executed 2026-12-20)
| Check | Result |
|---|---|
| `tests/test_history.py` (designed synthetic repeated surveys) | 14 passed |
| `tests/test_backend.py` incl. 2 M17 database tests (repeat survey processed by the worker) | 17 passed, 1 skipped (PostGIS) |
| Frontend unit (incl. 4 history) / integration (incl. M17) against a fresh two-survey stack | 38 / 12 passed |
| Browser pane (two synthetic surveys of the same road) | comparison, hazards table, recurring locations, condition strip, intervention recorded |

### Not verified
No repeated field survey exists: matching accuracy is unmeasured. Defect / asset history only on designed data (the
seeded synthetic surveys have no camera detections). Frame quality at a location is not part of the coverage test.

## M18 — Scientific evaluation, field validation protocol and security hardening — **at acceptance gate (2026-12-20)**

### Delivered
* Metrics library and the reproducible `margatlas evaluate` runner: reruns every evaluator, labels the evidence
  (synthetic / public dataset / system / field), compares provisional targets only with existing evidence, and
  records the environment, commands and artefact hashes.
* The five ablations; system performance (latency, memory and storage per km; offline operation with the network
  blocked); field-validation hooks driven by a config file.
* Pilot survey protocol with templates.
* Evidence redaction (focus / road-band pixelation, by default; originals admin-only and audited; exports always
  redacted).
* Sign-in throttling, security headers, API docs off by default; security tests; static and dependency scans.
* A single-frame tracking baseline added to the M09 simulation.

### Verified (executed 2026-12-20)
| Check | Result |
|---|---|
| Full evaluation run (`docs/benchmarks/m18/2026-12-20_full/`) | 140 metrics, 0 evaluator failures; results in EVALUATION.md |
| `tests/test_evaluation.py` / `test_privacy.py` / `test_security.py` | 10 / 5 / 8 passed |
| pip-audit (184 locked packages) / npm audit | no known vulnerabilities (torch / torchvision CPU builds not auditable) / 0 |

### Results that are failures or limitations (from the run)
* M06 detection on RDD2022: precision 0.58 and recall 0.48 (India 0.55 / 0.38), against targets of 0.85 / 0.80.
* Synthetic failures:
  * length error 10.4 % with a GNSS dropout on a curve;
  * duplicate rate 7.5 % / 6.7 % in two tracking scenarios;
  * width coverage 0 % with a parked vehicle or a low-contrast verge;
  * rough-surface recall 0.45–0.50 away from 11 m/s;
  * fusion precision below either modality alone.
* CPU detection takes about 13.5 min/km.
* The face / plate detector layer is inactive: opencv 5.1 has no `CascadeClassifier`.

### Not verified / missing evidence
No pilot survey has been carried out, so there is no field validation of width, length, geolocation, calibration,
hazards or detection on phone video. Also missing: asset precision, segmentation IoU, battery, phone storage and
phone offline reliability, redaction recall, and an external security review. No accident-reduction claim is made.

## M19 — Deployment, documentation and reproducible demonstration — **at acceptance gate (2026-12-20)**

### Delivered
* README rewritten with every required section: theme, problem, solution, architecture, setup, data requirements,
  costs, actual results, limitations, team contributions (only what the repository confirms), blockers.
* Deployment:
  * DEPLOYMENT.md: native, Docker Compose, PostGIS, frontend;
  * a Dockerfile with a dashboard build stage, a non-root user and a health check; Compose with PostGIS, localhost
    binding and the vision extra as an option;
  * environment templates (`.env.example`, `deploy/.env.example`, `frontend/.env.example`); `.gitignore` and
    `.dockerignore` now exclude `.env` files, weights and footage.
* Guides: MODELS.md (acquisition and licences; nothing distributed), OPERATOR_GUIDE.md (APK install, calibration,
  survey acquisition), RUNBOOK.md (processing and testing commands), TROUBLESHOOTING.md, DEMO.md (timed 2-minute
  script).
* Examples (`examples/`, synthetic): a survey package and GIS / report exports produced by the real stack
  (`scripts/make_demo.py`).
* Release tooling: `scripts/make_release.sh` (clean ZIP, scanned) and `scripts/verify_release.sh` (full gate from
  the unpacked ZIP); `scripts/demo.sh`.

### Verified (executed 2026-12-20)
| Check | Result |
|---|---|
| Android `assembleDebug` + JVM unit tests | APK built (versionName 0.2.0, debug-signed); 18 unit tests passed |
| `docker compose config` (no daemon needed) | valid |
| `scripts/make_demo.py` | package + 5 exports produced via upload → worker → export; no local paths in outputs |
| `scripts/verify_release.sh` on the release ZIP of `8a34aa6` (fresh directory, no venv / node_modules / data) | full gate passed (326 passed, 1 skipped; dashboard 38 + 12) in 2 min 43 s; Android `assembleDebug` + JVM unit tests passed from the ZIP |
| Release scan (`make_release.sh`) | 576 entries; no secrets, weights, footage or keystores; no file > 20 MiB |

**Found and fixed by the reproduction check:** the unanchored `.gitignore` rule `data/` had hidden the Kotlin package
`org/margatlas/capture/data/` (`SessionDb.kt`) since M02, so the app could not be built from a clean checkout. The
rules are now anchored to the repository root (commit `8a34aa6`).

Reproduction caveat: verified on the development laptop with warm uv / npm / Gradle caches, not on a second machine.

### Remaining blockers (honest list)
1. **No field validation.** The pilot protocol is written, not run; every accuracy figure is synthetic or from a
   public dataset.
2. **Damage detector below target** (RDD2022 test precision 0.58 / recall 0.48); never evaluated on MARGATLAS phone
   footage.
3. **No labelled roadside-asset data:** no asset class validated.
4. **Capture app emulator-only:** real-device timing, battery, thermal behaviour and offline reliability unmeasured.
5. **Docker Compose stack never executed** (Docker daemon inactive). The PostGIS path runs in CI since 2026-12-20.
6. **Face / plate detector inactive** (opencv 5.1 has no `CascadeClassifier`); redaction relies on box pixelation.
7. **Team member names, roles and contributions not provided:** the README states only what the git history shows.
8. **APK is debug-signed:** no release keystore or store publishing.
9. **Two-minute demo prepared, not rehearsed or recorded;** the crash statistics in the script must be checked
   against the MoRTH report.
10. No TLS, backups or external security review. Hardware costs not priced.

## M20 — Evidence-grounded Government AI CoWorker — **at acceptance gate (2026-12-20)**

### Delivered
`processing/src/margatlas/coworker/`:
* 8 allow-listed read-only tools: urgent inspection, narrow carriageways, hazards near schools / bus stops where
  location data exists, damaged shoulders, new hazards since the previous survey, draft inspection report, evidence
  behind a recommendation, list surveys;
* a guard against injection, write and invention requests;
* the rule interpreter, plus an optional local Ollama interpreter that may only choose a tool (schema-validated,
  CPU-only, falls back to the rules);
* templated answers with [Cn] citations and a grounding check that withholds any answer containing a number that is
  not in the records; audit of every question.

Also: migration `0003_context` (append-only context layer with source and licence); `POST /coworker/ask` and
`/context/features`; the dashboard *CoWorker* page (safe Markdown, source links); the evaluation script and
committed results.

### Verified (executed 2026-12-20, synthetic data)
| Check | Result |
|---|---|
| `tests/test_coworker.py` (incl. the full designed evaluation through the API) | 31 passed |
| Evaluation, designed set (29): rules / local Qwen3 8B | all metrics 1.00 / 1.00; 0 fabricated citations; 2 model calls fell back to the rules |
| Evaluation, held-out paraphrases (14): rules / local Qwen3 8B | intent and factual correctness 0.29 / 1.00 (about 6 s per question on CPU) |
| Frontend unit / integration | 41 / 13 passed |

### Not verified
No engineer usability test; no field data; no school or bus-stop data from an authorised source. The question sets
are small and developer-written. Multi-step questions are not supported.

## CI (GitHub Actions) — first run after the initial push (2026-12-20)

Run 50624629065 on `d7f5a87`:
* **mobile failed** at `android-actions/setup-android@v3`: its default package list includes the removed `tools`
  package (`sdkmanager` exit code 1).
* **processing passed but was incomplete**: 301 passed, 3 skipped. The 3 skips were the whole `test_backend`,
  `test_security` and `test_coworker` modules (56 tests), plus the dashboard integration tests, because `initdb` /
  `pg_ctl` are not on the runner's PATH.

Workflow fix (`.github/workflows/ci.yml`, actionlint clean, inputs checked against each action's `action.yml`):
* the runner's PostgreSQL `bin` directory is added to PATH, so these tests run;
* `postgresql-<ver>-postgis-3` is installed, so the PostGIS test can run for the first time;
* Node 22 is set up;
* `setup-android@v4` gets explicit packages;
* all actions are updated to their Node-24 majors (`setup-uv` pinned to `v10.4.2`: it has no moving `v10` tag, which made the first attempt fail at "Set up job");
* the processing timeout is 45 min, and runs on the same ref are cancelled when superseded.

Not yet verified on GitHub: the fix runs only after it is pushed.

CI run 50631804770 (`f6d85b9`): **mobile passed** (APK build and JVM unit tests on GitHub). **processing: 357 passed, 0
skipped, 1 failed.** The **PostGIS code path ran for the first time** (PostGIS installed on the runner) and its test
passed. The failure was `test_migrations_upgrade_downgrade_upgrade`: after a full downgrade, PostGIS's
`spatial_ref_sys` table remains, because the migration leaves database extensions in place. The test now ignores
extension-owned tables (`pg_depend` deptype `e`) and stays strict for MARGATLAS tables.

CI run 50632308495 (`64bc34f`): **both jobs passed.** processing: 358 passed, 0 skipped (PostGIS included);
dashboard 41 unit tests, build, 13 integration tests against a live API + PostgreSQL. mobile: APK build and JVM unit
tests. This is the first fully green CI run, and the first execution of the PostGIS path.

## Multi-agent upgrade — pre-implementation baseline (2026-12-22)

Inspection and test baseline before any agent code, at `39da05c`: [AGENTS_BASELINE.md](AGENTS_BASELINE.md).
* `scripts/check.sh`: 357 passed, 1 skipped (PostGIS not installed locally); dashboard 41 unit + 13 integration tests
  passed. Android: APK build plus 18 JVM unit tests passed; instrumented tests not run (no device attached).
* The latest synthetic demo ran 5 of the 11 pipeline stages and skipped 6 (orient, width, damage, asset, tracking,
  geolocation) for missing calibrations, models or detections. These are not counted as validated.
* Measured hardware: RTX 3050 **6 GB** laptop GPU, 15 GiB RAM (budgeted as 12 GB), CPU-only torch in the locked
  environment, Ollama 0.40.22 with `qwen3:8b`.
* No agent module is implemented yet. Proposed roster, coordination design and module order (draft, awaiting
  approval): [AGENTS_PROPOSAL.md](AGENTS_PROPOSAL.md).

## M21 — Agent framework and registration — **at acceptance gate (2026-12-22), synthetic data only**

### Delivered
* Typed contracts (`contracts/agents.py`, 5 new JSON Schemas): AgentSpec, AgentTask, ReadinessReport, AgentResult,
  AgentAvailability.
* BaseAgent with every required element: identity, capabilities, input and output schemas, allowed tools,
  dependencies, resources, execution status, evidence, confidence and uncertainty, errors, version.
* Explicit states READY / RUNNING / COMPLETED / SKIPPED / BLOCKED / FAILED / REVIEW_REQUIRED, enforced by the
  contracts.
* Agent registry with consistency checks, dependency planning and capability discovery. Availability is
  tool-probe based; `last_state` is set only by a real execution.
* 19 allow-listed adapters over the M01–M20 engines.
* The 14 agents of the team's roster. The AI Government CoWorker is the existing M20 CoWorker (`coworker.service.ask`),
  not a new assistant.
* `margatlas agents list | discover | run`.
* The history and visibility queries moved from `api.create_app` to `backend/queries.py`, shared by the API and the
  agents (behaviour unchanged; all M14–M20 tests pass).

### Verified (executed 2026-12-22)
| Check | Result |
|---|---|
| `tests/test_agents.py` + `tests/test_agents_db.py` | 12 passed: registration, discovery, input validation, tool invocation, missing prerequisites, failed execution, pipeline parity, tamper detection, database agents |
| Full gate `scripts/check.sh` | 369 passed, 1 skipped (PostGIS not installed locally); dashboard 41 + 13 passed; schemas 45 up to date |
| Parity | agent run ids identical to `run_pipeline` for all 10 stages that ran (synthetic video survey, test-double detections) |
| Real damage model through the agents (`rddfrcnn-6c7e7729eeac`, CPU) | ran in 180 s on a 40 s synthetic video; 0 detections, so tracking SKIPPED and geolocation BLOCKED; results in `docs/benchmarks/m21/` |

Per-agent implementation status: [AGENTS.md](AGENTS.md).

### Not verified / limitations
* The agents are not yet called by the backend worker, API or dashboard; the backend still runs `run_pipeline`.
* The Infrastructure Asset Agent has only ever been BLOCKED (no asset model).
* Road Geometry measured no width in any agent run: the synthetic package video is not a rendered road.
* Tracking and geolocation have processed only test-double detections, never a real detector's output.
* Per-agent memory is not measured; only the M18 whole-pipeline peaks exist.
* There is no field data.
* Observation: on the featureless synthetic video, the existing M13 edge / shoulder rules produced 6 low-confidence
  "verify on site" recommendations although no width was measured (pre-existing behaviour, not changed in M21).

## M22 — Master Survey Orchestrator and dynamic task planning — **at acceptance gate (2026-12-22), synthetic data only**

### Delivered
* Validated task graph: the 11 pipeline stages plus verification, uncertainty, history, reports and the CoWorker,
  each with its scientific prerequisites.
* Survey inspection: camera / GNSS / IMU; calibration validity, resolution and device link; model card, kind and
  weights hash; detector runtime; GPU.
* Deterministic plan (idempotent plan and task ids) and a plan validator. Forged or re-ordered plans are refused
  before anything runs.
* Executor:
  * task dispatch to agent capabilities, run-time dependency enforcement, dependant triggering;
  * bounded parallelism with exclusive large-model / GPU / database slots;
  * retries, soft timeouts, cooperative cancellation;
  * checkpoints with resume;
  * consolidated SurveyResult.
* The backend `run_pipeline` executes through the orchestrator with the same stage record. Migration
  `0004_orchestration`; API `GET /surveys/{id}/plan`, `GET /jobs/{id}/execution`, `POST /jobs/{id}/cancel`; CLI
  `margatlas agents plan`.
* No LLM-assisted planning: there is no decision for a model to improve (docs/ORCHESTRATION.md).

### Verified (executed 2026-12-22)
| Check | Result |
|---|---|
| `tests/test_orchestration.py` | 8 passed: GNSS+IMU only, complete, missing model, calibration mismatch, forged plan, partial, failure + retry, timeout, interrupted + resume, no two large models at once, backend plan / execution / cancel |
| Full gate `scripts/check.sh` | 378 passed, 1 skipped (PostGIS locally); dashboard 41 + 13 passed |
| Parallelism, synthetic 40 s video survey | 1 / 2 / 3 workers: 9.1–11.5 / 9.3 / 9.0–9.3 s: no meaningful speed-up (width is on the critical path); default stays 1 |

### Found and fixed during M22
The checkpoint restored a stage that the backend's injected-failure test hook targets, so the failure test passed
vacuously in the full suite. A task targeted by the hook is now never restored.

### Not verified / limitations
* Timeouts cannot kill a running thread: an over-time task is abandoned, not stopped.
* GPU scheduling has never used a GPU (CPU-only torch build; M06 detection has no device option).
* The dashboard does not yet show the plan or task progress (API only).
* Synthetic data only.

## M23 — Inter-agent communication and shared intelligence — **at acceptance gate (2026-12-22), synthetic data only**

### Delivered
* Message contracts for 10 kinds with one envelope (id, source, destination, survey, run, task, time, payload
  schema version, evidence, correlation, causation, sequence).
* Shared survey context with 12 namespaces:
  * raw-data references, calibrations and human decisions are write-once; records verified by a human cannot be
    superseded by an agent;
  * per-agent write scopes;
  * append-only versions with optimistic concurrency;
  * lineage;
  * survey scoping.
* In-process message bus persisted in PostgreSQL (migration `0005_shared`, append-only triggers) or an SQLite file.
  It handles duplicates, incompatible schemas, out-of-order messages (deferred until the information arrives),
  missing information (drain) and replay after an interrupted job. No broker.
* The six-agent defect workflow on real engine outputs. The backend job runs it after processing.

### Verified (executed 2026-12-22)
| Check | Result |
|---|---|
| `tests/test_messaging.py` | 9 passed: delivery, duplicates, capability query, incompatible schema, out-of-order + missing information, integrity rules, 6 concurrent writers (1 wins), cross-survey isolation, replay after a crash, complete traceable workflow, PostgreSQL job + trigger |
| Workflow, synthetic 40 s video survey, test-double detections | 2 candidates → 12 messages → 2 recommendations linked to M13 `R-SURFACE`, pending review; a re-run duplicated nothing |
| Full gate `scripts/check.sh` | 387 passed, 1 skipped (PostGIS locally); dashboard 41 + 13 passed |

### Not verified / limitations
* Defect candidates only (no asset model).
* The motion-matching window is a design choice, not calibrated.
* There is no dashboard view of messages yet.
* Synthetic data only.

## M24 — Evidence verification and conflict resolution — **at acceptance gate (2026-12-22); no field result**

### Delivered
* Verification engine. It classifies 10 evidence factors per hazard (visual confidence, multi-frame consistency,
  repeated detections, location, calibration, motion correspondence, road geometry, history, human review, evidence
  integrity) as supporting / conflicting / missing / insufficient / invalid, with reasons.
* The model verdict and the engineer status are kept separate. Vibration alone is never confirmed.
* Detection confidence, location and measurement uncertainty and engineering severity are kept separate. Correlated
  repeats count once.
* Conservative duplicates: merged only for a single mutual candidate, keeping the larger uncertainty; ambiguous
  cases are listed.
* Task `hazard_verification` and the VerificationRecord contract.
* Shared in the M23 context; API `GET /surveys/{id}/verification`; dashboard *Evidence verification* panel beside the
  existing review form.
* Baseline evaluator (camera-only / IMU-only / multimodal) against reference data.

### Verified (executed 2026-12-22)
| Check | Result |
|---|---|
| `tests/test_verification.py` | 14 passed: every named case (avoided pothole, vibration without vision, multiple frames, conflicting classes, unreliable distance, poor GNSS, missing calibration, uncertain history), human review separate, invalid evidence, outside the carriageway, duplicates, synthetic scenario, API + review |
| Dashboard unit tests | 43 passed (2 new) |
| Synthetic scenario (test-double detections) | avoided pothole accepted with motion "missing"; speed-hump shock `vibration_only_unconfirmed`. Camera / IMU / multimodal precision 1.0 / 0.5 / 1.0, recall 1.0 / 0.5 / 1.0. **Synthetic, not experimental** |
| Field evaluation | **not run: no labelled reference data** |
| Full gate `scripts/check.sh` | 401 passed, 1 skipped (PostGIS locally); dashboard 43 + 13 passed |

### Not verified / limitations
* No field references, and no real detector output has been verified.
* The test doubles make no false camera detections, so camera-only looks perfect in the synthetic test.
* The thresholds are design choices, not calibrated values.
* The history factor is only available with the database.

## M25 — Road safety and maintenance intelligence — **at acceptance gate (2026-12-22), synthetic data only**

### Delivered
* Infrastructure hazard indicators for two-wheeler riders and pedestrians (`safety/`). They are kept separate from
  official road-safety and pavement indices.
* Categories from observed evidence only. Waterlogging, drainage, signs and obstructed footpaths are **not assessed**
  (no validated source), never inferred absent.
* Configurable, explainable screening priority: the score is the exact sum of named factors — category, severity,
  reliable dimensions, concentration, VRU exposure near schools / bus stops / crossings, history, M24 reliability,
  engineer verification.
* Seven inspection recommendation categories, all `pending_engineer_review`; drainage and signage are never generated.
* History: new / persistent / possibly persistent / potentially resolved (site verification required); no forecasts.
* API `GET /surveys/{id}/safety`.
* Five new CoWorker tools for the brief's questions, in English and Tamil (keyword routing; Tamil headings,
  **unreviewed wording**). Crash-probability, safety-rating and accident questions are refused. The CoWorker abstains
  without data or access.
* Dashboard *Road safety* page; context kind `crossing`.

### Verified (executed 2026-12-22)
| Check | Result |
|---|---|
| `tests/test_safety.py` | 7 passed (engine rules, API report, 12 questions in English and Tamil routed and grounded with existing record ids, refusals, abstentions, permissions) |
| `tests/test_coworker.py` (M20) | 31 passed: no regression in the designed evaluation |
| Dashboard | 44 unit + 14 integration tests passed |
| Full gate `scripts/check.sh` | 408 passed, 1 skipped (PostGIS locally) |

### Not verified / limitations
* No field data, and no authorised school, bus-stop or crossing data.
* Priority weights are uncalibrated design choices.
* The Tamil wording has not been reviewed by a native speaker.
* The local-LLM interpreter has not been evaluated on the new questions.
* No crash-reduction claim is made.

## M26 — Agent observability, fault recovery and optimisation — **at acceptance gate (2026-12-22)**

### Delivered
* Per-task telemetry (measured):
  * agent, version, state, attempts, dependencies;
  * input / output / evidence references, tool calls with engine modules, model versions, device;
  * queue wait and duration;
  * CPU time, process RSS, process / device GPU memory (or "not measured" with the reason), failure reason and code.
* Structured JSON logs with redaction (no questions, answers, comments, credentials, e-mail addresses, tokens or home
  paths).
* Health checks.
* Agent Control Centre in the dashboard, with registered / operational / field-validated tiers, dependencies,
  active / completed / blocked / skipped tasks with reasons, timeline, resources, results and review requests.
* Detector model cache (one large model per process); VRAM-aware device / batch selection with CPU fallback;
  RAM-bounded concurrency.
* `agent_health` permission.
* Benchmark script.

### Verified (executed 2026-12-22)
| Check | Result |
|---|---|
| `tests/test_observability.py` | 8 passed: telemetry incl. retries, log redaction, resource monitor, bounded workers, model cache, device choice + CPU fallback, path sandbox, Control Centre + health API and permissions, idempotent reprocessing |
| Dashboard | 45 unit + 14 integration tests passed |
| Full gate | 416 passed, 1 skipped (PostGIS locally) |
| Benchmark (synthetic packages, this laptop) | sensors-only 2.0 s/km, 231 MiB; video + width 38.4 s/km, 313 MiB; real CPU detector 875 s/km, 1296 MiB peak; orchestration overhead ≤ 1.9 s; 20 fault-injected runs: 0 crashes, 24 tasks recovered by retry, 4 runs failed safely |

### Found and fixed by the benchmark
The M24 verification run id hashed timestamped `run.json` files of its inputs, so reprocessing produced a new
verification run every time and a resumed job did not reproduce an uninterrupted one. It now uses the input run ids;
a regression test was added.

### Not verified / limitations
* The CUDA path is not executed (CPU-only torch build; the GPU has 5.8 GiB free).
* The API's LLM use (Ollama) is outside the orchestrator's large-model slot and was not profiled.
* Synthetic workloads only.

## M27 — End-to-end multi-agent integration and field validation — **integration done; field validation BLOCKED (2026-12-22)**

### Delivered
* `scripts/e2e_demo.py`: the complete workflow through the real API, worker, orchestrator and agents on this laptop:
  * two synthetic surveys of one road, the real damage model on one, a labelled test double on the other;
  * database agents, dashboard endpoints, CoWorker (English / Tamil), human review;
  * GIS / report export verified by reading back.

  Report: `docs/e2e/2026-12-22/e2e_report.json`; exports in `examples/e2e/`.
* Agent role audit of all 14 agents from stored task records (FINAL_STATUS.md): 13 executed their tools; the
  Infrastructure Asset Agent is BLOCKED.
* Original pipeline (git `b26e9e6`) vs orchestration benchmark (`docs/benchmarks/m27/`).
* Generated API documentation (`docs/API.md`).
* Documentation: EVALUATION_M27, FIELD_SURVEY_REPORT, FINAL_STATUS (component classification), LIMITATIONS,
  STORYBOARD; DEMO, DEPLOYMENT, MODELS, README, ARCHITECTURE and AGENTS updated.

### Found and fixed by the end-to-end run
**M14 calibration registration:** the calibration id was the primary key and the row held one survey id, so
registering the same phone / mount calibration for a second survey silently removed it from the first. The first e2e
run showed survey 1's orientation and width BLOCKED as a result. The fix is migration `0006_survey_calibrations`
(many-to-many; re-registering different content under the same id gives 409), with a regression test.

### Verified (executed 2026-12-22, this laptop)
| Check | Result |
|---|---|
| End-to-end demonstration | 12 / 12 steps ok in 3 min 42 s; 31 agent tasks: 27 succeeded, 3 blocked with reasons, 1 skipped, 0 failed; exports: one fingerprint, GDAL reads 6 KML / KMZ layers, PDF 17 pages marked SYNTHETIC |
| Pipeline vs agents | identical run ids; agents 2.83 vs 3.95 s and 14.80 vs 15.73 s (median of 3; cause not isolated, not claimed); failure isolation 6 vs 4 stages completed |
| Full gate `scripts/check.sh` | 417 passed, 1 skipped (PostGIS locally); dashboard 45 + 14 passed |
| Android `scripts/check_mobile.sh` (JVM tests re-run) | APK build OK; 18 JVM tests passed; 2 Kotlin packages VALID; instrumented tests not run (no device / emulator attached) |

### BLOCKED (cannot be done by the development assistant)
* the authorised pilot survey, real phone recordings, validated calibrations, independent reference measurements and
  battery measurement;
* every field metric;
* the asset model (no labelled data).

The steps are in FIELD_SURVEY_REPORT.md.

## Post-audit fix F1 — models by registered id only — **fixed (2026-12-22)**

### Delivered
* `backend/model_store.py`: model ids resolved inside `MARGATLAS_MODEL_ROOT` (default `<data_dir>/models`); no
  server path is accepted by the API.
* `GET /models` (process); `GET /surveys/{id}/plan` now needs `process`.
* `damage_model` / `asset_model` replace `damage_model_dir` / `asset_model_dir`. The old names are refused, and a
  queued legacy job fails permanently without reading the path.
* `scripts/e2e_demo.py` registers its model by id.
* Docs: SECURITY, MODELS, ORCHESTRATION, DEPLOYMENT, TROUBLESHOOTING, ARCHITECTURE, API (regenerated),
  FINAL_PROJECT_AUDIT §8.1.

### Verified (executed 2026-12-22, this laptop)
| Check | Result |
|---|---|
| `tests/test_model_registry.py` | 14 passed |
| Full Python suite | 431 passed, 1 skipped (PostGIS); in another run 1 failed: the flaky timing test F5, which also failed once on the pre-fix code |
| ruff check / format | clean |

### Not run
* the e2e demonstration and CI after this change;
* dashboard and Android tests (their code is unchanged).

## Post-audit fix F4 — unconfirmed vibration candidates no longer rank P2 — **fixed (2026-12-22)**

### Delivered
* M25 `PriorityConfig` 1.1.0, new setting `unconfirmed_vibration_weight` (default 0.5, range 0–1).
* A vibration-only candidate gets a named negative factor, `unconfirmed_evidence`. That means an M24
  `vibration_only_unconfirmed` verdict, or an unverified `*_imu` type. The factor removes half of its category and
  severity weight (−20 with the defaults) until an engineer confirms it.
* Dashboard Safety view and CoWorker `explain_priority` print negative contributions with their sign (no "+-").
* SAFETY.md and FINAL_PROJECT_AUDIT updated.

### Verified (executed 2026-12-22, this laptop)
| Check | Result |
|---|---|
| `tests/test_safety.py` | 10 passed (3 new) |
| `scripts/check.sh` | 434 passed, 1 skipped (PostGIS); dashboard typecheck, 45 unit and 14 integration tests passed, build OK |

### Not run
* The live demo was not re-run, so the new scores of the demo's vibration candidates were not observed. The
  expected value is 31–35 (P3), by arithmetic.

## Post-audit fix: demo readiness gap — **fixed (2026-12-23)**

### Delivered
* `scripts/dashboard_stack.py --seed-video`, now passed by `scripts/demo.sh`: a third SYNTHETIC survey with video and
  SYNTHETIC calibrations. Its detector output is a labelled TEST DOUBLE (model card `test_double_not_a_model`,
  registered by id in the stack's own model root). `stack.json` gains `video_survey_id`.
* DEMO, RUNBOOK, README, ARCHITECTURE and FINAL_PROJECT_AUDIT updated.

### Verified (executed 2026-12-23, this laptop)
| Check | Result |
|---|---|
| `scripts/demo.sh` (port 8771) | 3 surveys processed (worker `succeeded` ×3), READY in about 1 min |
| `GET /agents` | 14 registered / **9 operational** (was 5) / 0 field validated |
| Video survey tasks | damage 10 test-double detections (review required), tracking, geolocation (2 objects), hazards 2, width completed with 0 narrow sections; asset BLOCKED (no asset model) |
| Dashboard in the browser | video survey selected by default; Agents page 9 operational; Road map shows 2 damage records, 2 hazards, 23 width samples |
| ruff | clean |

### Not done
* No automated test for `--seed-video` (it is exercised only by starting the stack).
* The orchestrator and the on-request agents still show "registered only" (separate audit finding); the asset agent
  stays blocked; width still measured no width.

