# Module roadmap (each module stops at its acceptance gate)

| Module | Scope | Gate |
|---|---|---|
| **M01** | Monorepo, pinned toolchain, contracts + JSON Schema, validator, synthetic fixtures, CI | clean setup, valid fixture passes, invalid fixtures fail with useful errors, docs |
| M02 | Kotlin Android capture: preflight, stationary start/stop, CameraX video, GNSS, IMU, camera timing anchors, sessions list, export | exported package passes validator; measured rates/timing limits recorded; device test steps |
| M03 | Ingest + trajectory: time alignment, FramePTS mapping, GNSS/IMU pose, alignment & chainage, length | length error measured against a surveyed reference |
| M04 | Vision: frame sampling, privacy redaction, defect + asset detection with license-verified weights | precision/recall measured on route-split held-out data |
| M05 | Geometry & motion: carriageway width (calibrated mount), width variation, IMU roughness proxy | width MAE measured against tape measurements |
| M06 | Tracking, offset-aware geolocation, de-duplication, evidence fusion → AssetObservation | median geolocation error, duplicate rate measured |
| M07 | Explainable review-priority HazardRecords | factors reproducible, reviewed by engineers |
| M08 | FastAPI + local PostGIS, review API (append-only ReviewEvents) | API tests, migration docs |
| M09 | React/TypeScript/MapLibre review dashboard | review workflow end-to-end on synthetic + field data |
| M10 | Exports (GeoJSON, KML, KMZ), reports, evaluation harness | exports validate; report states measured metrics only |

Provisional research targets (not guarantees, not official standards): defect precision ≥ 85 %,
recall ≥ 80 %; asset precision ≥ 85 %; width MAE ≤ 0.30 m; length error ≤ 2 %; median geolocation
error ≤ 5 m; duplicate rate ≤ 5 %.
