# MARGATLAS data contracts — v0.1.0

Source of truth: Pydantic models in `processing/src/margatlas/contracts/`.
Portable copies: `schemas/<Name>.v0.1.0.schema.json` (JSON Schema draft 2020-12), regenerated with
`uv run margatlas schemas export` and checked for drift by `margatlas schemas check` in CI.

## 1. Versioning

* Every top-level record has `contract` (`"margatlas.<Name>"`) and `contract_version` (`MAJOR.MINOR.PATCH`).
* PATCH: documentation/description only. MINOR: backwards-compatible addition (new optional field or enum
  value). MAJOR: anything else. Readers accept the same `MAJOR.MINOR`; `SurveyManifest` accepts `0.1.x`.
* New contracts may be added at their own `0.1.0` without changing existing ones (M03 added five, M04 two, M05 two).
* Pre-1.0 additive optional fields keep the version string and are logged under Migrations in STATUS.md
  (M04: `RoadSegment.geometry_kind`, default `travelled_path`; M07: `AssetObservation` classification_status,
  confidence, frame fields, bbox, mask polygon, operational_status and five new `AssetClass` values).
* Changing a contract requires: model change → `schemas export` → regenerate fixtures → note in
  `docs/STATUS.md` under "Migrations". Old packages are never rewritten; a migration is a new run.

## 2. Identifiers

`<prefix>_<26 Crockford base32 chars>` (alphabet `0-9 A-H J K M N P-T V-Z`; no I, L, O, U).

| prefix | object | generation |
|---|---|---|
| `svy` | survey session | ULID (48-bit ms time + 80 random bits), created on the phone at session start |
| `cal` | device calibration | ULID |
| `vseg` | video segment | ULID on phone (deterministic for synthetic) |
| `run` | processing run | ULID |
| `pose` `rseg` `wid` `det` `ast` `hzd` `evd` `trk` | derived records | **deterministic**: `derived_id(prefix, run_id, *key)` = base32(SHA-256(prefix, run_id, key…)) |
| `rev` | review event | ULID (append-only human action) |

Each ID field only accepts its own prefix (regex in JSON Schema). Primary keys are unique per file and
across files of a run (`margatlas records a.jsonl b.jsonl` checks both).
Deterministic derived IDs make a re-run with identical inputs/parameters reproduce identical IDs.

## 3. Time

| Name | Type | Meaning |
|---|---|---|
| `t_mono_ns`, `t_sensor_ns`, `t_mono_*_ns` | integer ns | Android `SystemClock.elapsedRealtimeNanos()` clock of the **capturing device**. Monotonic, continues in deep sleep, meaningful only inside one survey. Floats, seconds and milliseconds are rejected (type: integer). |
| `*_utc` | RFC 3339 string, timezone **required**, offset must be `Z`/`+00:00` | Session wall-clock metadata (start/end, creation, review time). Naive or non-UTC times are rejected. |
| `utc_time_ms` | integer ms since Unix epoch | GNSS-provided UTC of a fix (`Location.getTime()`); must be ≥ 2000-01-01 in ms, which rejects seconds-since-epoch. |

Alignment between streams always uses `t_mono_ns`. UTC is derived from GNSS anchor pairs
(`utc_time_ms`, `t_mono_ns`); the validator reports the spread of that offset (`CLOCK_UTC_DRIFT`).

### Video timing
CameraX `Recorder` gives encoded MP4 frames with container PTS but **no guaranteed per-encoded-frame
sensor timestamp**. The contract therefore separates:
* `CameraFrameTimestamp` rows (phone): Camera2 `CaptureResult.SENSOR_TIMESTAMP` + `frame_number` —
  timing anchors of frames the camera produced (not necessarily those the encoder kept).
* `VideoSegment.pts_mapping` (phone writes method; ingest refines): `per_frame_sensor_timestamp` |
  `anchor_offset_estimate` | `recording_event_only` | `unknown`, with `t_mono_at_pts0_ns` and a
  mandatory `uncertainty_ns` whenever an estimate is given.
* `FramePTS` rows (ingest, inferred): `frame_index`, `pts_ns`, `t_mono_ns` **with**
  `t_mono_uncertainty_ns`; `t_mono_ns` may be `null`.
`camera_timestamp_source: "unknown"` (Camera2 `SENSOR_INFO_TIMESTAMP_SOURCE_UNKNOWN`) means even the
anchors may not share the sensor clock → `FRAME_CLOCK_UNVERIFIED` warning.

## 4. Coordinates and frames

* Geographic: WGS84, EPSG:4326. GeoJSON geometries use **`[lon, lat]`** (position 0 = longitude
  −180..180, position 1 = latitude −90..90, enforced per position in JSON Schema). Scalar fields use
  `lat_deg` / `lon_deg`. A swap is only detectable when it produces an out-of-range latitude; the
  GNSS-vs-trajectory consistency checks of later modules catch in-range swaps.
* Heights: `alt_wgs84_m` is ellipsoidal (Android `Location.getAltitude()`), not orthometric/MSL.
* Local metric CRS: WGS84 / UTM zone, `local_crs_epsg` ∈ 32601–32660 (N) or 32701–32760 (S); Chennai is
  zone 44N, EPSG:32644. Every metric geometry carries its EPSG. Lengths/widths are computed in that CRS.
* Device/IMU frame: Android sensor frame (x right, y up, z out of screen, natural orientation).
  Accelerometer m/s², gyroscope rad/s.
* Camera frame: OpenCV convention (x right, y down, z forward). `DeviceCalibration.R_device_from_camera`
  maps camera → device.
* Vehicle frame: x forward, y left, z up, origin on the ground below the camera. Mount angles and lateral
  offset (+ = left) are in this frame.
* Image: pixels, origin top-left of the decoded (rotation-applied) frame, `bbox_px = [x_min, y_min, x_max, y_max]`.

## 5. Units and uncertainty

Unit is part of every field name (`_m`, `_s`, `_ns`, `_ms`, `_mps`, `_deg`, `_px`). Physical-range checks
catch common unit mistakes: mount height in cm (>3.5 m), gyroscope in deg/s (>35 rad/s), accelerometer
in mg (>160 m/s²), UTC in seconds (< year 2000 in ms).

`Uncertainty {value ≥ 0, unit, kind: std_dev | half_width_ci | accuracy_radius, confidence_level, method}`.
Its `unit` must equal the unit of the quantity it qualifies (e.g. `width_uncertainty.unit == "m"`,
`heading_uncertainty.unit == "deg"`); mismatch is rejected.

## 6. Nullability

Unknown is `null`, never 0 or a guess. Measured quantities that can be unavailable
(`length_m`, `width_m`, asset `position`) follow: value present ⇒ uncertainty required and reason empty;
value `null` ⇒ `*_unavailable_reason` required and uncertainty `null`. Mount fields: `camera_height_m`
is null **iff** `camera_height_method == "unknown"`. NaN/Infinity are rejected everywhere.

## 7. Status enums

* `data_status`: `recorded` (device measurement) · `inferred` (algorithm/model; needs `algorithm` and
  `run_id`) · `synthetic` (software-generated; derived records must carry flag `SYNTHETIC_INPUT`) ·
  `human_verified` (needs ≥1 `review_event_ids`). `recorded` data cannot name a model.
* `review_status`: `unreviewed` · `confirmed` · `rejected` · `corrected` · `needs_more_evidence`.
  `confirmed`/`corrected` require review events in provenance.
* `Capture.session_state`: `complete` · `partial_interrupted` · `partial_low_storage` · `partial_error`.
* `HazardRecord.review_priority_level` `P1..P4` orders the **review queue**; it is not a risk rating or
  an engineering decision. `review_priority_score` must equal the sum of its `priority_factors`
  contributions (explainability is enforced).

## 8. Quality flags

`QualityFlag` enum (see `common.py`): GNSS_LOW_ACCURACY, GNSS_GAP, GNSS_UNAVAILABLE, FRAME_TIME_ESTIMATED,
FRAME_CLOCK_UNVERIFIED, FRAMES_DROPPED, IMU_RATE_LOW, IMU_UNAVAILABLE, MOUNT_UNCALIBRATED,
INTRINSICS_NOMINAL, INTRINSICS_UNKNOWN, MOTION_BLUR, LOW_LIGHT, OCCLUDED, SINGLE_VIEW, EXTRAPOLATED,
MODEL_UNVALIDATED, SYNTHETIC_INPUT, PRIVACY_UNREDACTED, SAFETY_PROTOCOL_DEVIATION. Flags propagate:
a derived record carries the flags of its inputs that affect it. A detection from a model without a
measured evaluation report (`ModelRef.validated_metrics_ref == null`) must carry `MODEL_UNVALIDATED`.

## 9. Evidence and lineage

* `EvidenceReference`: `kind` (video_frame, video_clip, image_crop, gnss_window, imu_window, record,
  review_note), `survey_id`, package-relative `path` (regex: no `..`, no leading `/`), `file_sha256`,
  time window (end ≥ start), `frame_index`, `bbox_px`, `record_id`. Kind-specific fields are required.
* Every derived record has `evidence` with **≥ 1** reference — missing evidence is rejected.
* `Provenance`: `data_status`, producer module + version, algorithm + version, `ModelRef`
  (name, version, weights SHA-256, verified license + URL, training data, validated-metrics reference),
  `run_id`, `input_ids`, `review_event_ids`, `created_utc`.
* `ReviewEvent` is append-only. Actions: confirm/reject/correct (engineer only), request_evidence, comment
  (no status change). `correct` requires `corrections`. Records are never edited in place.

## 10. Contract list

| Contract | Produced by | Storage |
|---|---|---|
| SurveyManifest (+ DeviceInfo, Mount, Privacy, Capture, FileEntry, VideoSegment, PtsMapping, SyntheticInfo) | phone | `manifest.json` |
| DeviceCalibration (+ CameraIntrinsics) | calibration tool | `calibration.json` |
| GNSSSample, IMUSample, SessionEvent, CameraFrameTimestamp | phone | CSV, header = field order |
| FramePTS | ingest | JSONL / Parquet (later) |
| PoseEstimate, RoadSegment, WidthSample, VisualDetection, AssetObservation, HazardRecord | processing | JSONL |
| ReviewEvent | dashboard/backend | JSONL / DB (append-only) |
| EvidenceReference, Uncertainty, Provenance | embedded | — |
| RunRecord | every processing run | `run.json` |
| SyncEstimate, ClockModel, SurveyQualityReport (M03, v0.1.0) | ingest run | JSON |
| FrameAssociation, FrameQuality (M03, v0.1.0) | ingest run | JSONL rows |
| AlignedGnssSample (M04, v0.1.0) | alignment run | CSV rows |
| AlignmentSummary (M04, v0.1.0) | alignment run | JSON |
| IntrinsicsReport, MountCalibration (M05, v0.1.0) | calibration store | JSON |
| DefectObservation (fusion prototype, v0.1.0; ID prefix `dfo`) | fusion run | JSONL |
| WidthSample (extended in M08: measurement_kind, rejection_code, supporting frame, calibration ids, scale/orientation source, confidence, shoulders, sigma components) | width run | JSONL |
| NarrowRoadSection (M08, v0.1.0; ID prefix `nrs`) | width run | JSONL |
| WidthReference (M08, v0.1.0; ID prefix `wref`) — independent field measurement | validation | JSONL |
| ObjectTrack (M09, v0.1.0; ID prefix `obs`, survey-level stable) | tracking run | JSONL |
| CrossTrackCandidate (M09, v0.1.0; ID prefix `xtc`) — uncertain links pending M10 | tracking run | JSONL |
| ObjectLocation (M10, v0.1.0; ID prefix `loc`) — offset-corrected position or unresolved; phone tag as baseline | positioning run | JSONL |
| DuplicateResolution (M10, v0.1.0; ID prefix `dup`) | positioning run | JSONL |
| ObjectReference (M10, v0.1.0; ID prefix `oref`) — independent surveyed position (σ ≤ 0.5 m) | validation | JSONL |
| MotionEvent (M11, v0.1.0; ID prefix `mev`) — candidate only, never IRI | motion run | JSONL |
| HazardAssessment (M13, `hza`), SegmentCondition (M13, `sgc`), InterventionRecommendation (M13, `irec`; always pending engineer review) | assessment run | JSONL |
| HazardRecord (extended in M12: detection_confidence + components, evidence_status, modalities, position_status, traversal probability, passage delay, conflicts, explanation, road width) | hazards run | JSONL |

## 11. CSV stream rules

UTF-8, `,` separator, `.` decimal, `\n` line ends, header row equal to the contract field order, empty
cell = null, booleans `true`/`false`. The validator checks header, types, ranges, strict monotonic
`t_mono_ns` (GNSS, camera; per-sensor for IMU, where exact repeats are a warning), and reports the
measured rate of every stream.

## 12. What JSON Schema does not express

Cross-field rules live only in the Pydantic models: synthetic-block presence vs `data_status`, unique
paths/roles, segment ↔ file consistency, uncertainty unit = quantity unit, nullable measure triplets,
time-window ordering, bbox ordering, provenance status rules, review action/status rules, priority sum.
Non-Python consumers (Kotlin, TypeScript) must either call the Python validator (`margatlas validate`)
or re-implement these rules with tests against `fixtures/`.
