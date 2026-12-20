# Module roadmap (numbering as assigned by the team; each module stops at its acceptance gate)

| Module | Scope | Status |
|---|---|---|
| M01 | Monorepo, pinned toolchain, contracts + JSON Schema, validator, synthetic fixtures, CI | done |
| M02 | Kotlin Android capture: preflight, stationary start/stop, CameraX video, GNSS, IMU, camera timing anchors, Room sessions, export | done (emulator-verified; real-device tests pending) |
| M03 | Ingestion, timestamp synchronisation, survey quality: import, integrity, video metadata/PTS, alignment, gap interpolation, clock offset/drift, frame extraction, blur/low-light, versioned outputs, benchmarks | done (synthetic + emulator data only) |
| M04 | Road alignment, length, chainage: GNSS filtering/outliers, stationary drift, smoothing, heading, geodesic length, segmentation, chainage, spatial quality, optional map matching | done (synthetic evaluation only) |
| M05 | Camera calibration and orientation: checkerboard intrinsics, distortion, mount height, camera→vehicle transform, orientation filter, ground plane, pixel→ground projection | done (synthetic renders only) |
| M06 | Road damage intelligence: dataset/licence verification, route-split training, YOLO/U-Net/SegFormer investigation, VisualDetection records, measured metrics | done (CPU baseline; targets not met) |
| M07 | Roadside asset and pedestrian infrastructure intelligence: AssetObservation records, per-class evaluation on independent labels | pipeline done; no labelled data → no class validated |
| (pre-M09) | Fusion prototype: offset-aware geolocation, tracking, evidence fusion — built before the M08–M10 briefs | prototype (simulation only); to be reworked in M09/M10 |
| M08 | Carriageway width measurement and road geometry (IPM, segmentation, cross-sections, profile, narrow sections, field-validation workflow) | done (synthetic only) |
| M09 | Multi-frame object tracking and duplicate removal | done (synthetic only) |
| M10 | GNSS + IMU pose fusion, offset-corrected object geolocation, spatial duplicate removal | done (synthetic only) |
| M11 | Road-surface motion and vibration intelligence (smartphone IMU; not IRI) | done (synthetic only) |
| M12 | Multimodal road hazard evidence fusion | done (synthetic only) |
| M13 | Hazard assessment and preventive intervention recommendations | done (synthetic inputs) |
| M14 | Backend, spatial database and processing workflow | at gate (tested on PostgreSQL; PostGIS / Docker not run) |
| M15 | Government road safety GIS dashboard (React, TypeScript, MapLibre) | at gate (tested against the real backend with synthetic data only) |
| M16 | GIS export (GeoJSON, KML, KMZ) and automated HTML / PDF survey reports | at gate (synthetic data; read back with GDAL/OGR, QGIS not run) |
| M17 | Historical road survey intelligence (repeat-survey alignment, conservative matching, change, maintenance history) | at gate (synthetic repeated surveys only; no forecasts) |
| M18 | Scientific evaluation framework, ablations, pilot protocol, privacy redaction and security hardening | at gate (synthetic + public-dataset evidence; no field validation; face / plate detector inactive) |
| M19 | Deployment, documentation, examples, release ZIP and two-minute demo | at gate (native setup reproduced from a clean ZIP; Docker / PostGIS not run; debug APK only) |
| M20 | Evidence-grounded CoWorker (constrained tool calling, citations, RBAC, injection protection) | at gate (synthetic evaluation; rules 0.29 vs local Qwen3 1.00 on held-out paraphrases) |

Provisional research targets (not guarantees, not official standards): defect precision ≥ 85 %,
recall ≥ 80 %; asset precision ≥ 85 %; width MAE ≤ 0.30 m; length error ≤ 2 %; median geolocation
error ≤ 5 m; duplicate rate ≤ 5 %.
