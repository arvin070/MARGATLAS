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
| M08 | Offset-aware geolocation, tracking and evidence fusion (scope chosen from the original architecture) | done (simulation only) |
| later | Width estimation, hazard review priorities, FastAPI + PostGIS, React/MapLibre dashboard, KML/KMZ/GeoJSON exports | not yet specified |

Provisional research targets (not guarantees, not official standards): defect precision ≥ 85 %,
recall ≥ 80 %; asset precision ≥ 85 %; width MAE ≤ 0.30 m; length error ≤ 2 %; median geolocation
error ≤ 5 m; duplicate rate ≤ 5 %.
