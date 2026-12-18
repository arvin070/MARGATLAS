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
* No queues, agents, SLAM or 3D reconstruction; stages run sequentially to fit 6 GB VRAM / 15 GiB RAM.
* Explainability is structural: hazard priority score must equal the sum of named factor contributions.

See [CONTRACTS.md](CONTRACTS.md) and [DATA_EXCHANGE.md](DATA_EXCHANGE.md).
