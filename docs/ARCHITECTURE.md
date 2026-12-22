# Architecture

```
Android (Kotlin, offline)            Laptop (local, sequential, bounded memory)                     Review
───────────────────────────          ──────────────────────────────────────────────                 ───────────────
CameraX video + Camera2 anchors ┐    validate ─► ingest/time-align ─┬─► vision (detect, redact) ┐    FastAPI + PostGIS
GNSS (LocationManager)          ├─►  package    (FramePTS, poses)   ├─► geometry (width, length) ├─► tracking + geoloc ─► hazard ─► React/MapLibre
IMU (SensorManager)             │    (M01)                          └─► motion (IMU)            ┘    + evidence fusion   priority   engineer ReviewEvents
device/mount/calibration meta   ┘                                                                                                 └► GeoJSON/KML/KMZ, reports
```

## Implemented (M01)

* `processing/src/margatlas/contracts/` — versioned Pydantic contracts (source of truth):
  * `common.py` — IDs (ULID / deterministic), UTC + monotonic time types, `[lon, lat]` geometry,
    UTM EPSG, `Unit`, `Uncertainty`, `DataStatus`, `ReviewStatus`, `QualityFlag`,
    `EvidenceReference`, `ModelRef`, `Provenance`.
  * `capture.py` — `SurveyManifest`, `DeviceCalibration`, `VideoSegment`/`PtsMapping`, `FramePTS`,
    CSV rows `GNSSSample`, `IMUSample`, `SessionEvent`, `CameraFrameTimestamp`.
  * `derived.py` — `PoseEstimate`, `RoadSegment`, `WidthSample`, `VisualDetection`,
    `AssetObservation`, `HazardRecord`, `ReviewEvent`, `RunRecord`.
  * `records.py` — JSONL record validation incl. duplicate-ID detection.
  * `__init__.py` — registry + JSON Schema export.
* `processing/src/margatlas/package/validate.py` — streaming package validator (containment, size,
  SHA-256, CSV contracts, monotonic time, recording window, GNSS/IMU/camera rates and gaps, UTC drift,
  stationary start/stop evidence, mock-location rejection, ffprobe video check).
* `processing/src/margatlas/package/synthetic.py` — deterministic, labelled synthetic package generator.
* `processing/src/margatlas/cli.py` — `margatlas validate | records | schemas | synth`.
* `schemas/` — generated JSON Schema; `fixtures/` — generated synthetic fixtures; `tests/contracts/` —
  portable schema tests with the independent `jsonschema` library.

## Implemented (M02) — `mobile/`

Kotlin/Compose app (details in [MOBILE.md](MOBILE.md)): pure-Kotlin `core/` (IDs, CSV writer with
contract column order, SHA-256, kotlinx-serialization manifest mirror, atomic manifest write, crash
recovery, stationarity + mount angles), Android recorders (`GnssRecorder` raw GPS_PROVIDER fixes,
`ImuRecorder` 100 Hz request, `CameraRecorder` CameraX video + Camera2 SENSOR_TIMESTAMP anchors),
`SessionController` (preflight gates, foreground-only recording, auto-stop on storage/thermal/camera/
interruption, finalise + Room index + ZIP export). Interface to processing = the M01 survey package; the
Kotlin output is checked by the Python validator (unit-test packages and emulator-recorded packages).

## Implemented (M03) — `processing/src/margatlas/ingest/`

`importer` (dir/zip → staged validation → read-only store), `video` (ffprobe metadata, exact packet PTS,
sequential OpenCV decode, blur/exposure metrics), `timing` (camera-anchor offset/drift with explicit
ambiguity, GNSS clock model), `align` (gap-aware GNSS interpolation with timing-propagated uncertainty, IMU
window stats, uniform IMU grid), `pipeline` (orchestration, quality grade), `runs` (deterministic run IDs,
RunRecord, byte-reproducible outputs). New contracts in `contracts/ingest.py`. Details: [INGEST.md](INGEST.md).

Data flow now implemented end-to-end: phone package → `margatlas import` → `margatlas process` →
`runs/<survey_id>/<run_id>/` (frame-level time, position and IMU association + quality flags), the input
for M04 (alignment/chainage) and M05/M06 (calibration, vision).

## Implemented (M04) — `processing/src/margatlas/alignment/`

`gnss` (validation statuses, spike rejection, IMU+GNSS stationarity), `smoother` (constant-velocity Kalman +
RTS with Doppler, ZUPT and innovation gating), `geo` (UTM via pyproj, WGS84 geodesics), `chainage` (path
parts split at gaps, chainage, Shapely segmentation), `matching` (optional authorised reference comparison
via GeoPandas/Shapely), `core` (arrays in → AlignResult), `pipeline` (M03 run + package → run directory),
`simulate` (synthetic tracks with correlated errors for tests/evaluation). Details: [ALIGNMENT.md](ALIGNMENT.md).

Data flow: package → M03 `process` → M04 `align` → `RoadSegment` records (geometry_kind `travelled_path`) with
chainage, consumed by later modules for locating detections and width samples.

## Implemented (M05) — `processing/src/margatlas/calibration/`

`frames` (all coordinate conventions), `intrinsics` (checkerboard calibration from images/video, distortion,
resolution profiles), `ground` (ground-board PnP mount pose, scale check), `orientation` (gated complementary
filter, gravity compensation), `projection` (pixel↔road with uncertainty and rejection rules), `workflow`
(calibration store, stationary mount workflow), `survey` (per-survey orientation run), `render` (synthetic
test images). Details and conventions: [CALIBRATION.md](CALIBRATION.md).

Data flow: calibration video + ground-board images → `calibrate intrinsics` / `calibrate mount` →
calibration store → `GroundProjector` (used by later width/geolocation modules) and `orientation` runs.

## Implemented (M06) — `processing/src/margatlas/damage/`

`remote_zip` (ranged, CRC-verified extraction of dataset members), `dataset` (VOC validation, ORB-verified
near-duplicate grouping, group splits, leakage audit), `model` (detector backend, augmentation, CPU training),
`evaluate` (COCO-style AP, P/R/F1, val-selected thresholds), `registry` (prepare/train/evaluate workflows, model
cards, survey detection → `VisualDetection`). Details and measured results: [DAMAGE.md](DAMAGE.md).

Data flow: M03 run frames → `damage detect` (model from `<data_dir>/models/<model_id>`) → `detections.jsonl` with
video-frame evidence, consumed by later tracking/geolocation (M06 records carry frame index and monotonic time).

## Implemented (M07) — `processing/src/margatlas/assets/`

`taxonomy` (10 categories, guidelines, support levels from model cards), `labelling` (CVAT task export, validated
import, route/near-duplicate grouped index), `pipeline` (training/evaluation via the M06 registry with an
independence gate, survey observation → `VisualDetection` + `AssetObservation` + coverage report).
Details: [ASSETS.md](ASSETS.md).

## Fusion prototype (built before the M08–M10 briefs) — `processing/src/margatlas/fusion/`

`geoloc` (pose interpolation from M04, ground point rule, world covariance, chainage/side), `fuse` (Mahalanobis
association, inverse-variance fusion with correlated-error floor), `pipeline` (runs → `DefectObservation` /
`AssetObservation` with positions), `simulate` (synthetic ground-truth evaluation). Details: [FUSION.md](FUSION.md).

Data flow now: package → M03 → M04 (+ M05 calibration) → M06/M07 detections → fusion prototype (geolocated observations; to be reworked in M09/M10)
— the inputs for hazard review priorities, the backend and exports.

## Implemented (M08) — `processing/src/margatlas/width/`

`ipm` (distortion-corrected BEV, ground homography, width uncertainty Jacobian), `attitude` (M05 IMU pitch/roll per
frame), `segment` (seeded appearance segmentation + markings), `section` (boundaries, shoulders, geometry/pitch
check, survey pitch bias, perpendicular cross-sections, rejections), `profile` (chainage bins, narrow sections),
`pipeline` (survey run → WidthSample / NarrowRoadSection), `validation` (field reference import and metrics),
`render` + `simulate` (SYNTHETIC scenes with known truth). Details: [WIDTH.md](WIDTH.md).

Inputs: package video + M03 frame times/quality, M04 poses/chainage/road segments, M05 calibration + orientation.

## Implemented (M09) — `processing/src/margatlas/tracking/`

`tracker` (two-stage Hungarian association, relative ground gating, pose-based motion compensation, cannot-link,
same-frame duplicates, visibility-aware lifecycle, stationary camera), `crosstrack` (certain-fragment merge, M10
candidates, class consistency, confidence, best evidence), `pipeline` (survey run → ObjectTrack /
CrossTrackCandidate + association log), `simulate` (SYNTHETIC ground truth with baselines). Details:
[TRACKING.md](TRACKING.md). Supersedes the association of the fusion prototype; M10 verifies uncertain links.

## Implemented (M10) — `processing/src/margatlas/positioning/`

`poses` (quality-aware GNSS σ with a smartphone floor), `heading` (gyro yaw rate about gravity-up, self-calibrated
against GNSS course, Kalman + RTS fusion), `geometry` (camera pose, ground-contact pixel, ray → ground, range,
unresolved rules, Jacobian uncertainty split into per-frame and correlated parts), `multiframe` (correlated GLS,
baselines, duplicate decisions), `pipeline` (M04 + M05 + M09 → ObjectLocation / DuplicateResolution),
`validation` (surveyed reference positions), `simulate`. Details: [POSITIONING.md](POSITIONING.md).

Data flow now: package → M03 → M04 (+ M05) → M06/M07 → M09 tracks → M10 object locations (WGS84 + UTM, covariance)
— the input for hazard priorities, the backend and exports.

## Implemented (M11) — `processing/src/margatlas/motion/`

`signal` (timestamp cleaning, resampling, gravity / orientation, device→vehicle axes, IMU–GNSS lag, filtering),
`features` (windows, FFT bands, speed model, peaks, mount quality), `rules` (explainable candidates), `analyse`,
`learning` (CNN-GRU readiness gate), `pipeline` (package IMU + M04 speed/position → MotionEvent), `simulate`
(SYNTHETIC half-car). Details: [MOTION.md](MOTION.md).

## Implemented (M12) — `processing/src/margatlas/hazards/`

`fusion` (chainage/time association, passage model, wheel-traversal probability, weighted log-LR fusion,
conflicts, baselines), `pipeline` (M04 + M08 + M10 (+ M09) + M11 → HazardRecord), `validation` (field ablation
against ObjectReference), `simulate` (common synthetic reference). Details: [HAZARD_FUSION.md](HAZARD_FUSION.md).

## Implemented (M13) — `processing/src/margatlas/assessment/`

`rules` (single rule table → docs/ASSESSMENT_RULES.md; severity, measurement confidence, VRU, priority,
recommendation rules), `engine` (I/O-free application of the rules), `pipeline` (M12 hazards + M04/M08/M09/M10/M11
context + engineer reviews → HazardAssessment / SegmentCondition / InterventionRecommendation). Details:
[ASSESSMENT.md](ASSESSMENT.md).

## Implemented (M14) — `processing/src/margatlas/backend/`

`models` + Alembic `migrations` (PostgreSQL; PostGIS geometry when available), `security` (scrypt, opaque tokens,
role matrix), `storage` (content-addressed files outside the DB), `packages` (checked, safe upload + M01
validation), `jobs` (row-locked queue, leases, retries, recovery), `pipeline` (M03 → M13 with skip / reuse),
`importer` (contract records → tables), `api` (FastAPI), `cli`; `deploy/` Docker Compose. Details:
[BACKEND.md](BACKEND.md).

## Implemented (M15) — `frontend/`

React + TypeScript + MapLibre GL JS dashboard served by the API at `/app` (or the Vite dev server with an `/api`
proxy). `api.ts` (typed client, also used by the integration tests), `provenance.ts` (origin / verification /
unavailable labelling), `mapdata.ts` (pure map preparation and filters), `components/` (overview, surveys, map +
chainage strip + width profile, record panel with evidence and review, priorities, processing, downloads, users and
audit). Backend additions: overview, alignment, jobs, segment conditions, users, review history, recommendation
approval. Details: [DASHBOARD.md](DASHBOARD.md).

## Implemented (M16) — `processing/src/margatlas/exports/`

`collect` (one database snapshot per survey with a record fingerprint), `geometry` (lon/lat, linear referencing
along segments, measured hazard regions, uncertainty circles), `gis` (GeoJSON / KML / KMZ), `evidence` (shared,
path-safe evidence reader also used by the API), `report` (HTML + PDF from one report model), `service`; API
`/surveys/{id}/export/{fmt}`, CLI `margatlas backend export`. Details: [EXPORTS.md](EXPORTS.md).

## Implemented (M17) — `processing/src/margatlas/history/`

`align` (repeat survey on the earlier survey's chainage, registration uncertainty), `match` (gated, one-to-one,
confirmed / probable / uncertain), `compare` (record statuses, width and condition change, recurring hazards,
maintenance timeline); migration `0002_history` (append-only engineer decisions and interventions); API `/history/*`;
dashboard *Survey history*. Details: [HISTORY.md](HISTORY.md).

## Implemented (M18) — `processing/src/margatlas/evaluation/`, `privacy/`

`evaluation.metrics` (detection, segmentation IoU, MAE / RMSE, coverage, length error, geodesic error percentiles,
uncertainty calibration, duplicate / merge rates), `evaluation.framework` + `suites` (`margatlas evaluate`: reruns
every evaluator, labels evidence, compares provisional targets only with the evidence that exists),
`evaluation.perf` (latency, memory, storage, offline guard); `privacy.redact` (focus / road-band pixelation, optional
detector layer); API hardening (redacted evidence by default, admin-only audited originals, sign-in throttling,
security headers, docs off). Details: [EVALUATION.md](EVALUATION.md), [SECURITY.md](SECURITY.md),
[PILOT_PROTOCOL.md](PILOT_PROTOCOL.md).

## Implemented (M19) — deployment and reproducibility

`deploy/` (Dockerfile with a dashboard build stage, Compose with PostGIS, env templates), `scripts/make_release.sh`
(clean `git archive` ZIP, scanned for secrets, weights, footage and keystores), `scripts/verify_release.sh` (full gate
from an unpacked ZIP), `scripts/make_demo.py` (examples from the real stack), `scripts/demo.sh`; guides:
DEPLOYMENT, OPERATOR_GUIDE, RUNBOOK, MODELS, TROUBLESHOOTING, DEMO.

## Implemented (M20) — `processing/src/margatlas/coworker/`

`tools` (8 allow-listed read-only tools filtered by the caller's visible surveys), `interpret` (guard, rule
interpreter, optional local Ollama interpreter that only selects a tool), `answer` (template composition, citations,
grounding check), `service`, `evaluate`; migration `0003_context` (append-only context layer with source and
licence); API `/coworker/ask`, `/context/features`; dashboard *CoWorker*. Details: [COWORKER.md](COWORKER.md).

## Implemented (M21) — `processing/src/margatlas/agents/`

`contracts.agents` (AgentSpec, AgentTask, ReadinessReport, AgentResult, AgentAvailability), `base` (BaseAgent, shared
AgentContext, input validation, explicit states), `tools` + `adapters` (19 allow-listed tools over the M01–M20 engines,
availability probes, logged calls, run reuse), `inspect` (read-only record / evidence / uncertainty scans), `roster` (13
specialists), `orchestrator` (agent 1), `registry` (registration checks, planning, capability discovery);
`backend/queries.py` (history and visibility queries shared with the API); CLI `margatlas agents`. Not yet called by
the worker, API or dashboard. Details and the per-agent status: [AGENTS.md](AGENTS.md).

## Implemented (M22) — orchestration

`agents.graph` (validated task graph; stage names = pipeline stages), `agents.planner` (survey inspection, deterministic
plan with idempotent ids, plan validation), `agents.executor` (dispatch, bounded parallelism, large-model / GPU /
database slots, retries, soft timeouts, cooperative cancellation, checkpoints, consolidated SurveyResult),
`contracts.orchestration`; `backend/pipeline.run_pipeline` now executes through the orchestrator (same stage record);
migration `0004_orchestration` (job execution record, cancel flag); API plan / execution / cancel. Details:
[ORCHESTRATION.md](ORCHESTRATION.md).

## Implemented (M23) — shared intelligence

`contracts.messaging` (10 message kinds with one envelope, shared records with lineage), `agents.shared` (versioned
append-only shared survey context: write-once raw / calibration / human records, per-agent write scopes, optimistic
concurrency, survey scoping), `agents.bus` (typed in-process bus: dedupe, schema checks, defer until information
arrives, replay after interruption), `agents.collab` (Road Damage → Geospatial → Sensor Fusion → Evidence
Verification → Uncertainty → Maintenance Planning on real engine outputs); migration `0005_shared`; SQLite file in
file mode. Details: [MESSAGING.md](MESSAGING.md).

## Implemented (M24) — `processing/src/margatlas/verification/`

`engine` (per-hazard classification of 10 evidence factors as supporting / conflicting / missing / insufficient /
invalid; model verdict vs engineer status kept apart; detection confidence, location and measurement uncertainty and
engineering severity kept apart; correlated repeats counted once; conservative duplicates keeping the larger
uncertainty), `pipeline` (task `hazard_verification`), `evaluate` (camera-only / IMU-only / multimodal baselines
against references); API `GET /surveys/{id}/verification`; dashboard *Evidence verification* panel. Details:
[VERIFICATION.md](VERIFICATION.md).

## Implemented (M25) — `processing/src/margatlas/safety/`

`engine` (hazard categories from observed evidence only, configurable explainable screening priority for two-wheeler
riders and pedestrians, seven inspection recommendation categories pending approval, history labels), `service` (DB
loader); API `GET /surveys/{id}/safety`; CoWorker tools `two_wheeler_hazards`, `pedestrian_review_locations`,
`explain_priority`, `changes_since_previous`, `maintenance_inspection_report` (English and Tamil); dashboard *Road
safety*. Details: [SAFETY.md](SAFETY.md).

## Implemented (M26) — `processing/src/margatlas/obs/`

`resources` (system snapshot, nvidia-smi / torch GPU state, per-task ResourceMonitor), `logs` (JSON lines with
redaction), `health`, `gpu` (VRAM-aware detector device / batch, CPU fallback); per-task `TaskTelemetry` in the
executor; detector model cache (one large model per process); memory-bounded concurrency; API `/agents`,
`/agents/health`, `/surveys/{id}/agents`; dashboard *Agents* (Agent Control Centre). Details:
[OBSERVABILITY.md](OBSERVABILITY.md).

## Implemented (M27) — end-to-end integration

`scripts/e2e_demo.py` runs the whole workflow through the real API, worker, orchestrator and agents on a throw-away
database. `scripts/benchmark_m27_pipeline_vs_agents.py` compares the orchestrator with the pre-M22 pipeline from git.
`scripts/make_api_doc.py` generates [API.md](API.md). Migration `0006_survey_calibrations` lets one calibration serve
many surveys (it fixes an M14 bug found by the e2e run). Status of every component and agent:
[FINAL_STATUS.md](FINAL_STATUS.md).

## Post-audit fix: demo stack with a video survey

`scripts/dashboard_stack.py --seed-video` (used by `scripts/demo.sh`) uploads a SYNTHETIC video package, registers
SYNTHETIC device and mount calibrations through the API, registers a test-double model card by id in
`<state>/models`, and runs the worker with the detector replaced by projected synthetic potholes for that job only.
It reuses the M24 scenario helpers in `processing/tests/test_agents.py`, as `scripts/e2e_demo.py` does.

## Post-audit fix F1 — registered model ids (`backend/model_store.py`)

The API names models by id: a single path component resolved inside the model root (`MARGATLAS_MODEL_ROOT`, default
`<data_dir>/models`), which only the operator fills. `job_config` (shared by the plan endpoint and the worker)
resolves ids and refuses the former path parameters; `GET /models` lists the registered ids. The dry-run plan, which
hashes weights, needs `process`. Engines and agents still receive a directory, so nothing below the backend changed.

## Design decisions

* One package directory per survey, CSV for high-rate streams (append-friendly on the phone, streamable
  on the laptop), JSON for metadata, JSONL for derived records. Parquet may be added for large derived
  tables later (MINOR version).
* Monotonic `elapsedRealtimeNanos` is the alignment clock; UTC is metadata. Video-to-sensor mapping is an
  explicit, uncertain estimate (CameraX limitation) rather than an assumption.
* Video timing: PTS 0 is anchored to the first camera SENSOR_TIMESTAMP after the CameraX Start event with a
  stated (conservative, unmeasured) uncertainty; the validator flags `FRAME_TIME_UNCERTAIN`.
* Emulator captures are labelled `synthetic`; mock GNSS in `recorded` packages is rejected.
* Synchronisation never assumes shared clocks: every frame time carries an uncertainty, and ambiguity is a
  reported state (`anchor_ambiguous`), not hidden. GNSS is interpolated only across short gaps between good fixes.
* Travelled path and road centreline are different things; segments say which (`geometry_kind`). GNSS gaps
  are never bridged with invented geometry: chord lengths are lower bounds and flagged.
* Metric image measurements carry `metric_status`; only an independent physical scale check makes them
  `verified_scale`. Unreliable geometry (near horizon, lean, slope, missing calibration) returns null + reason.
* Detector behind a backend interface; BSD-licensed torchvision baseline chosen so the project's licence is not
  forced by the model library. Splits are group-level over verified near-duplicates (no route IDs in RDD2022).
* Asset absence is never inferred; streetlight operation is never inferred; a category is 'validated' only after
  per-class evaluation on independent (from-scratch, route-disjoint) labels.
* Width scale comes only from the calibrated camera height; relative monocular depth is never a metric source;
  unmeasurable cross-sections are kept as null widths with a rejection code.
* The backend stores files outside the database, audits every access to raw evidence and keeps reviews and the
  audit log append-only.
* Assessments are screening indicators; recommendations are always pending engineer review.
* Absence of vibration never invalidates visual evidence; detection confidence and position uncertainty are
  separate fields.
* Object positions come from the camera ray, never from the phone's own GNSS position; no range → unresolved.
* Tracking never merges uncertain cross-track links; it defers them to M10 and logs every association decision.
* Fused positions never claim more precision than the pose (correlated errors); unprojectable detections keep null
  positions.
* No queues, agents, SLAM or 3D reconstruction; stages run sequentially to fit 6 GB VRAM / 15 GiB RAM.
  (2026-12-22, M21/M22: deterministic agents coordinate the stages, including in the backend worker; see
  [AGENTS.md](AGENTS.md) and [ORCHESTRATION.md](ORCHESTRATION.md). One task at a time by default, never two large
  models at once, and none of the agents is a language model. Still no SLAM or 3D reconstruction.)
* Explainability is structural: hazard priority score must equal the sum of named factor contributions.
* The dashboard shows origin (real / synthetic / unknown) and verification as separate labels, shows missing values as
  unavailable rather than zero, uses no basemap by default (no location data leaves the machine), and builds
  downloads from stored records with a provenance header. Decisions are made only through the server.
* Exports and reports are produced from one database snapshot and stamped with a record fingerprint; polygons are
  drawn only for measured extents; evidence is bundled only for roles allowed to see it.
* Cross-survey history runs forwards in time and is conservative: a missing detection is at most "potentially
  repaired" (site verification required); repairs are recorded only by engineers; no deterioration forecasts.
* The CoWorker never lets a model write facts: a model may only choose an allow-listed read-only tool; answers are
  templated from records with citations, and numbers that are not in the records block the answer.

See [CONTRACTS.md](CONTRACTS.md) and [DATA_EXCHANGE.md](DATA_EXCHANGE.md).
* Agents (M21) never measure: measurements come only from the engines they wrap. An agent's state is set only by a
  readiness check or an execution, never by the existence of its class; missing inputs are named with how to unblock
  them; a failure blocks only the agents that need its output.
* Verification never confirms: vibration alone is at most `vibration_only_unconfirmed`; a model verdict of
  `accepted_as_candidate` only orders the review queue; only engineers' ReviewEvents set the engineer status.
* Road-safety outputs are infrastructure hazard indicators for screening, never an official safety or pavement index
  or a crash probability; categories without a validated evidence source are "not assessed", never "absent".
