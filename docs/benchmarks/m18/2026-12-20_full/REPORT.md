# MARGATLAS evaluation report (generated)

Run 2026-12-20T05:29:52+00:00 to 2026-12-20T05:48:34+00:00; commit `eda61b822d96` with uncommitted changes; Linux-7.3.8-arch1-1-x86_64-with-glibc2.44, 12 CPUs, 15.3 GiB; GPU not used.

Evidence types: **synthetic_simulation** (known truth from MARGATLAS simulators; not field accuracy), **public_dataset** (RDD2022 images; not MARGATLAS field data), **system_measurement** (this computer, synthetic input), **field** (independent reference measurements from a pilot survey: none exist yet).

## Provisional targets

| Target | Value | Evidence | Comparison |
|---|---|---|---|
| defect_precision >= 0.85 | 0.5817 | public_dataset (RDD2022 test, all countries) | not_met_on_public_dataset |
| defect_recall >= 0.8 | 0.4787 | public_dataset (RDD2022 test, all countries) | not_met_on_public_dataset |
| asset_precision >= 0.85 | — | field (roadside asset precision) | not_evaluable_missing_evidence |
| width_mae_m <= 0.3 | 0.0964 | synthetic_simulation (pitch-10_car) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 0.184 | synthetic_simulation (straight_1km_open_sky) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 0.455 | synthetic_simulation (straight_1km_urban_noise) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 0.308 | synthetic_simulation (arc_r200_120deg) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 1.189 | synthetic_simulation (s_curve_r60_8mps) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 0.528 | synthetic_simulation (stop_and_go_800m) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 0.182 | synthetic_simulation (outliers_6x80m) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 0.088 | synthetic_simulation (dropout_30s_2km) | met_on_synthetic_simulation_only |
| length_abs_error_pct <= 2.0 | 10.44 | synthetic_simulation (dropout_30s_on_arc_r150) | not_met_on_synthetic_simulation |
| width_mae_m <= 0.3 | — | field (width MAE against tape / wheel measurements) | not_evaluable_missing_evidence |
| length_abs_error_pct <= 2.0 | — | field (length error against a surveyed or chainage-marked route) | not_evaluable_missing_evidence |
| geolocation_median_m <= 5.0 | 1.692 | synthetic_simulation (baseline_gnss_1.5m) | met_on_synthetic_simulation_only |
| duplicate_rate <= 0.05 | 0.0347 | synthetic_simulation (baseline_2fps) | met_on_synthetic_simulation_only |
| geolocation_median_m <= 5.0 | — | field (median / 95th-percentile error against surveyed positions) | not_evaluable_missing_evidence |

## computer_vision

| Metric | Scenario | Value | Unit | Evidence | Status | Note |
|---|---|---|---|---|---|---|
| defect precision (micro) | RDD2022 test, all countries | 0.5817 |  | public_dataset | measured | 1751 images; IoU 0.5 for P/R/F1; per-class thresholds chosen on validation; model rddfrcnn-6c7e7729eeac |
| defect recall (micro) | RDD2022 test, all countries | 0.4787 |  | public_dataset | measured |  |
| defect F1 (micro) | RDD2022 test, all countries | 0.5252 |  | public_dataset | measured |  |
| mAP@0.5 | RDD2022 test, all countries | 0.5392 |  | public_dataset | measured |  |
| mAP@[.5:.95] | RDD2022 test, all countries | 0.2375 |  | public_dataset | measured |  |
| D00 precision / recall / F1 | RDD2022 test, all countries | 0.485 / 0.523 / 0.503 |  | public_dataset | measured | AP50 0.496, 589 boxes |
| D10 precision / recall / F1 | RDD2022 test, all countries | 0.729 / 0.631 / 0.677 |  | public_dataset | measured | AP50 0.710, 252 boxes |
| D20 precision / recall / F1 | RDD2022 test, all countries | 0.731 / 0.387 / 0.506 |  | public_dataset | measured | AP50 0.522, 393 boxes |
| D40 precision / recall / F1 | RDD2022 test, all countries | 0.577 / 0.420 / 0.486 |  | public_dataset | measured | AP50 0.429, 483 boxes |
| defect precision (micro) | RDD2022 test, India only | 0.545 |  | public_dataset | measured | 1134 images; IoU 0.5 for P/R/F1; per-class thresholds chosen on validation; model rddfrcnn-6c7e7729eeac |
| defect recall (micro) | RDD2022 test, India only | 0.3813 |  | public_dataset | measured |  |
| defect F1 (micro) | RDD2022 test, India only | 0.4487 |  | public_dataset | measured |  |
| mAP@0.5 | RDD2022 test, India only | 0.3139 |  | public_dataset | measured |  |
| mAP@[.5:.95] | RDD2022 test, India only | 0.1267 |  | public_dataset | measured |  |
| segmentation IoU |  | — |  | field | missing_evidence | no segmentation model has been trained (M06 baseline is a box detector); the IoU metric is implemented and tested (evaluation.metrics.segmentation_iou) |
| roadside asset precision |  | — |  | field | missing_evidence | no independently labelled asset images (M07); no class validated |
| defect detection on MARGATLAS phone video |  | — |  | field | missing_evidence | no labelled frames from a MARGATLAS pilot survey; RDD2022 results may not transfer to the phone, mount and roads |

## road_geometry

| Metric | Scenario | Value | Unit | Evidence | Status | Note |
|---|---|---|---|---|---|---|
| width MAE | pitch-10_car | 0.0964 | m | synthetic_simulation | measured |  |
| width RMSE | pitch-10_car | 0.1801 | m | synthetic_simulation | measured |  |
| valid measurement coverage | pitch-10_car | 0.7008 |  | synthetic_simulation | measured | 370 of 528 cross-sections accepted |
| width MAE | pitch-14_twowheeler_lean4 | 0.084 | m | synthetic_simulation | measured |  |
| width RMSE | pitch-14_twowheeler_lean4 | 0.1207 | m | synthetic_simulation | measured |  |
| valid measurement coverage | pitch-14_twowheeler_lean4 | 0.6648 |  | synthetic_simulation | measured | 351 of 528 cross-sections accepted |
| width MAE | stress_parked_vehicle | — | m | synthetic_simulation | measured |  |
| width RMSE | stress_parked_vehicle | — | m | synthetic_simulation | measured |  |
| valid measurement coverage | stress_parked_vehicle | 0 |  | synthetic_simulation | measured | 0 of 528 cross-sections accepted |
| width MAE | stress_low_contrast_verge | — | m | synthetic_simulation | measured |  |
| width RMSE | stress_low_contrast_verge | — | m | synthetic_simulation | measured |  |
| valid measurement coverage | stress_low_contrast_verge | 0 |  | synthetic_simulation | measured | 0 of 528 cross-sections accepted |
| road length |error| (smoothed GNSS), mean | straight_1km_open_sky | 0.184 | % | synthetic_simulation | measured | 95th percentile 0.485 %; true length 1000.0 m |
| road length |error| (smoothed GNSS), mean | straight_1km_urban_noise | 0.455 | % | synthetic_simulation | measured | 95th percentile 1.018 %; true length 1000.0 m |
| road length |error| (smoothed GNSS), mean | arc_r200_120deg | 0.308 | % | synthetic_simulation | measured | 95th percentile 0.578 %; true length 418.88 m |
| road length |error| (smoothed GNSS), mean | s_curve_r60_8mps | 1.189 | % | synthetic_simulation | measured | 95th percentile 2.132 %; true length 188.5 m |
| road length |error| (smoothed GNSS), mean | stop_and_go_800m | 0.528 | % | synthetic_simulation | measured | 95th percentile 1.055 %; true length 800.0 m |
| road length |error| (smoothed GNSS), mean | outliers_6x80m | 0.182 | % | synthetic_simulation | measured | 95th percentile 0.509 %; true length 1000.0 m |
| road length |error| (smoothed GNSS), mean | dropout_30s_2km | 0.088 | % | synthetic_simulation | measured | 95th percentile 0.19 %; true length 2000.0 m |
| road length |error| (smoothed GNSS), mean | dropout_30s_on_arc_r150 | 10.44 | % | synthetic_simulation | measured | 95th percentile 11.865 %; true length 471.24 m |
| width MAE against tape / wheel measurements |  | — | m | field | missing_evidence | no pilot survey with independent width references (docs/PILOT_PROTOCOL.md) |
| length error against a surveyed or chainage-marked route |  | — | % | field | missing_evidence | no pilot survey with a reference length |

## geolocation

| Metric | Scenario | Value | Unit | Evidence | Status | Note |
|---|---|---|---|---|---|---|
| median error (M10 offset-corrected) | baseline_gnss_1.5m | 1.692 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | baseline_gnss_1.5m | 3.5 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | baseline_gnss_1.5m | 0.9436 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| median error (M10 offset-corrected) | gnss_3m | 3.32 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | gnss_3m | 6.78 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | gnss_3m | 0.9302 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| median error (M10 offset-corrected) | gnss_0.8m_open_sky | 0.97 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | gnss_0.8m_open_sky | 1.989 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | gnss_0.8m_open_sky | 0.9569 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| median error (M10 offset-corrected) | stops_20s_with_gyro | 1.554 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | stops_20s_with_gyro | 3.37 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | stops_20s_with_gyro | 0.9176 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| median error (M10 offset-corrected) | stops_20s_no_gyro | 1.752 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | stops_20s_no_gyro | 3.29 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | stops_20s_no_gyro | 0.9554 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| median error (M10 offset-corrected) | no_gyro | 1.709 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | no_gyro | 3.479 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | no_gyro | 0.9556 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| median error (M10 offset-corrected) | mount_pitch_error_0.5deg | 1.792 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | mount_pitch_error_0.5deg | 3.72 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | mount_pitch_error_0.5deg | 0.952 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| median error (M10 offset-corrected) | sampling_1fps | 1.462 | m | synthetic_simulation | measured |  |
| 95th-percentile error (M10) | sampling_1fps | 2.952 | m | synthetic_simulation | measured |  |
| 95 % radius coverage (calibration) | sampling_1fps | 0.9693 |  | synthetic_simulation | measured | fraction of true positions inside the reported 95 % radius; nominal 0.95 |
| duplicate rate (M09 + cross-track) | baseline_2fps | 0.0347 |  | synthetic_simulation | measured |  |
| incorrect merge rate (M09) | baseline_2fps | 0.013 |  | synthetic_simulation | measured |  |
| duplicate rate (M09 + cross-track) | sampling_1fps | 0.0263 |  | synthetic_simulation | measured |  |
| incorrect merge rate (M09) | sampling_1fps | 0 |  | synthetic_simulation | measured |  |
| duplicate rate (M09 + cross-track) | gnss_sigma_2m | 0.0753 |  | synthetic_simulation | measured |  |
| incorrect merge rate (M09) | gnss_sigma_2m | 0.0191 |  | synthetic_simulation | measured |  |
| duplicate rate (M09 + cross-track) | detector_recall_0.6 | 0.0389 |  | synthetic_simulation | measured |  |
| incorrect merge rate (M09) | detector_recall_0.6 | 0.0123 |  | synthetic_simulation | measured |  |
| duplicate rate (M09 + cross-track) | heavy_duplicates_0.3 | 0.0671 |  | synthetic_simulation | measured |  |
| incorrect merge rate (M09) | heavy_duplicates_0.3 | 0.0078 |  | synthetic_simulation | measured |  |
| duplicate rate (M09 + cross-track) | many_occlusions | 0.0401 |  | synthetic_simulation | measured |  |
| incorrect merge rate (M09) | many_occlusions | 0.007 |  | synthetic_simulation | measured |  |
| duplicate rate (M09 + cross-track) | no_stop | 0.0193 |  | synthetic_simulation | measured |  |
| incorrect merge rate (M09) | no_stop | 0.0112 |  | synthetic_simulation | measured |  |
| median / 95th-percentile error against surveyed positions |  | — | m | field | missing_evidence | no pilot survey with independently surveyed object positions (RTK / total station / measured offsets) |
| uncertainty calibration on field data |  | — |  | field | missing_evidence | needs surveyed reference positions |

## hazard_fusion

| Metric | Scenario | Value | Unit | Evidence | Status | Note |
|---|---|---|---|---|---|---|
| precision (multimodal) | baseline | 0.882 |  | synthetic_simulation | measured | false hazards per km 1.4 |
| recall, potholes driven over (multimodal) | baseline | 1 |  | synthetic_simulation | measured |  |
| recall, potholes avoided (multimodal) | baseline | 0.8 |  | synthetic_simulation | measured |  |
| precision (multimodal) | night_camera_recall_0.4 | 0.878 |  | synthetic_simulation | measured | false hazards per km 1.333 |
| recall, potholes driven over (multimodal) | night_camera_recall_0.4 | 0.988 |  | synthetic_simulation | measured |  |
| recall, potholes avoided (multimodal) | night_camera_recall_0.4 | 0.5 |  | synthetic_simulation | measured |  |
| precision (multimodal) | loose_mount | 0.914 |  | synthetic_simulation | measured | false hazards per km 0.6 |
| recall, potholes driven over (multimodal) | loose_mount | 0.887 |  | synthetic_simulation | measured |  |
| recall, potholes avoided (multimodal) | loose_mount | 0.8 |  | synthetic_simulation | measured |  |
| precision (multimodal) | many_avoided_potholes | 0.856 |  | synthetic_simulation | measured | false hazards per km 1.7 |
| recall, potholes driven over (multimodal) | many_avoided_potholes | 1 |  | synthetic_simulation | measured |  |
| recall, potholes avoided (multimodal) | many_avoided_potholes | 0.863 |  | synthetic_simulation | measured |  |
| precision (multimodal) | camera_false_positives_3_per_km | 0.807 |  | synthetic_simulation | measured | false hazards per km 2.533 |
| recall, potholes driven over (multimodal) | camera_false_positives_3_per_km | 1 |  | synthetic_simulation | measured |  |
| recall, potholes avoided (multimodal) | camera_false_positives_3_per_km | 0.8 |  | synthetic_simulation | measured |  |
| rough-surface recall (M11) | baseline_11mps | 0.9 |  | synthetic_simulation | measured | false candidates per km 0.0 |
| rough-surface recall (M11) | slow_6mps | 0.45 |  | synthetic_simulation | measured | false candidates per km 0.133 |
| rough-surface recall (M11) | fast_16mps | 0.5 |  | synthetic_simulation | measured | false candidates per km 0.067 |
| rough-surface recall (M11) | no_gyroscope | 0.9 |  | synthetic_simulation | measured | false candidates per km 0.0 |
| rough-surface recall (M11) | imu_clock_offset_0.5s | 0.9 |  | synthetic_simulation | measured | false candidates per km 0.0 |
| rough-surface recall (M11) | mount_reoriented_25deg | 0.9 |  | synthetic_simulation | measured | false candidates per km 0.0 |
| rough-surface recall (M11) | rougher_base_road | 0.95 |  | synthetic_simulation | measured | false candidates per km 0.067 |
| rough-surface recall (M11) | sampling_gaps_jitter | 0.9 |  | synthetic_simulation | measured | false candidates per km 0.133 |
| hazard precision / recall on a pilot route |  | — |  | field | missing_evidence | no field reference of hazards |

## ablations

| Metric | Scenario | Value | Unit | Evidence | Status | Note |
|---|---|---|---|---|---|---|
| 1. camera only: precision / recall (hit, avoided, breaker, rough) | baseline | 0.908 / 0.925, 0.8, 0.0, 0.0 |  | synthetic_simulation | measured |  |
| 1. IMU only: precision / recall (hit, avoided, breaker, rough) | baseline | 0.928 / 1.0, 0.0, 0.933, 0.9 |  | synthetic_simulation | measured |  |
| 1. fusion: precision / recall (hit, avoided, breaker, rough) | baseline | 0.882 / 1.0, 0.8, 0.933, 0.9 |  | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | straight_1km_open_sky | 1.215 / 1.215 / 0.184 | % | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | straight_1km_urban_noise | 10.731 / 10.731 / 0.455 | % | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | arc_r200_120deg | 1.079 / 1.079 / 0.308 | % | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | s_curve_r60_8mps | 1.537 / 1.537 / 1.189 | % | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | stop_and_go_800m | 49.565 / 49.185 / 0.528 | % | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | outliers_6x80m | 82.171 / 1.112 / 0.182 | % | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | dropout_30s_2km | 0.896 / 0.896 / 0.088 | % | synthetic_simulation | measured |  |
| 2. raw vs filtered vs smoothed GNSS: mean |length error| | dropout_30s_on_arc_r150 | 10.656 / 10.89 / 10.441 | % | synthetic_simulation | measured |  |
| 3. basic (no IMU) vs IMU-corrected geometry: width MAE, coverage | pitch-10_twowheeler_lean4 | 0.1509 m, 0.339 vs 0.0862 m, 0.6799 |  | synthetic_simulation | measured |  |
| 3. basic (no IMU) vs IMU-corrected geometry: width MAE, coverage | pitch-14_twowheeler_lean4 | 0.1396 m, 0.3409 vs 0.084 m, 0.6648 |  | synthetic_simulation | measured |  |
| 3. basic (no IMU) vs IMU-corrected geometry: width MAE, coverage | pitch-12_car_dive1.5 | 0.2797 m, 0.5511 vs 0.0726 m, 0.5303 |  | synthetic_simulation | measured |  |
| 4. single-frame vs multi-frame tracking: duplicate rate, incorrect merge rate | baseline_2fps | 1.2907, 0.0 vs 0.0347, 0.013 |  | synthetic_simulation | measured | single frame = every detection reported as its own object |
| 4. single-frame vs multi-frame tracking: duplicate rate, incorrect merge rate | heavy_duplicates_0.3 | 1.3413, 0.0 vs 0.0671, 0.0078 |  | synthetic_simulation | measured | single frame = every detection reported as its own object |
| 5. phone geotag vs offset-corrected: median / 95th-percentile error | baseline_gnss_1.5m | 14.195 / 30.315 m vs 1.692 / 3.5 m |  | synthetic_simulation | measured |  |
| 5. phone geotag vs offset-corrected: median / 95th-percentile error | gnss_3m | 15.908 / 32.145 m vs 3.32 / 6.78 m |  | synthetic_simulation | measured |  |

## system_performance

| Metric | Scenario | Value | Unit | Evidence | Status | Note |
|---|---|---|---|---|---|---|
| processing latency | sensors only (no video), 180 s | 3.089 | s/km | system_measurement | measured | surveyed 1.330 km; ok |
| peak memory (pipeline process) | sensors only (no video), 180 s | 198.8 | MiB | system_measurement | measured | peak RSS of the Python pipeline process (excludes ffmpeg / ffprobe helpers) |
| package storage | sensors only (no video), 180 s | 1.416 | MiB/km | system_measurement | measured |  |
| derived outputs storage | sensors only (no video), 180 s | 1.543 | MiB/km | system_measurement | measured |  |
| offline operation (network blocked) | sensors only (no video), 180 s | passed |  | system_measurement | measured | 0 outbound connection attempt(s) |
| processing latency | video 640x360 + calibrations (width), 60 s | 40.76 | s/km | system_measurement | measured | surveyed 0.373 km; ok |
| peak memory (pipeline process) | video 640x360 + calibrations (width), 60 s | 300.5 | MiB | system_measurement | measured | peak RSS of the Python pipeline process (excludes ffmpeg / ffprobe helpers) |
| package storage | video 640x360 + calibrations (width), 60 s | 9.931 | MiB/km | system_measurement | measured | synthetic video is low-resolution: not representative of a phone recording |
| derived outputs storage | video 640x360 + calibrations (width), 60 s | 19.6 | MiB/km | system_measurement | measured |  |
| offline operation (network blocked) | video 640x360 + calibrations (width), 60 s | passed |  | system_measurement | measured | 0 outbound connection attempt(s) |
| processing latency | video + calibrations + damage detection on CPU, 60 s | 812.6 | s/km | system_measurement | measured | surveyed 0.372 km; ok |
| peak memory (pipeline process) | video + calibrations + damage detection on CPU, 60 s | 1263 | MiB | system_measurement | measured | peak RSS of the Python pipeline process (excludes ffmpeg / ffprobe helpers) |
| package storage | video + calibrations + damage detection on CPU, 60 s | 9.952 | MiB/km | system_measurement | measured | synthetic video is low-resolution: not representative of a phone recording |
| derived outputs storage | video + calibrations + damage detection on CPU, 60 s | 19.65 | MiB/km | system_measurement | measured |  |
| offline operation (network blocked) | video + calibrations + damage detection on CPU, 60 s | passed |  | system_measurement | measured | 0 outbound connection attempt(s) |
| battery consumption during capture |  | — |  | field | missing_evidence | needs a real phone; the Android app was only run on an emulator |
| phone storage per km at the capture resolution |  | — |  | field | missing_evidence | needs a real recording (CameraX FHD target) |
| offline reliability of capture on the phone |  | — |  | field | missing_evidence | emulator-only testing so far (M02) |

## field

| Metric | Scenario | Value | Unit | Evidence | Status | Note |
|---|---|---|---|---|---|---|
| pilot survey |  | — |  | field | missing_evidence | no pilot survey has been carried out; follow docs/PILOT_PROTOCOL.md and rerun with --field |

## Missing evidence

* computer_vision: segmentation IoU — no segmentation model has been trained (M06 baseline is a box detector); the IoU metric is implemented and tested (evaluation.metrics.segmentation_iou)
* computer_vision: roadside asset precision — no independently labelled asset images (M07); no class validated
* computer_vision: defect detection on MARGATLAS phone video — no labelled frames from a MARGATLAS pilot survey; RDD2022 results may not transfer to the phone, mount and roads
* road_geometry: width MAE against tape / wheel measurements — no pilot survey with independent width references (docs/PILOT_PROTOCOL.md)
* road_geometry: length error against a surveyed or chainage-marked route — no pilot survey with a reference length
* geolocation: median / 95th-percentile error against surveyed positions — no pilot survey with independently surveyed object positions (RTK / total station / measured offsets)
* geolocation: uncertainty calibration on field data — needs surveyed reference positions
* hazard_fusion: hazard precision / recall on a pilot route — no field reference of hazards
* system_performance: battery consumption during capture — needs a real phone; the Android app was only run on an emulator
* system_performance: phone storage per km at the capture resolution — needs a real recording (CameraX FHD target)
* system_performance: offline reliability of capture on the phone — emulator-only testing so far (M02)
* field: pilot survey — no pilot survey has been carried out; follow docs/PILOT_PROTOCOL.md and rerun with --field

## Failures during this run

* none

## Reproduce

* `python scripts/evaluate_m08_width.py --frames 24 --seeds 2 --out artefacts/m08_width.json` (393.2 s, exit 0)
* `python scripts/evaluate_m04.py --seeds 20 --out artefacts/m04_length.json` (1.9 s, exit 0)
* `python scripts/evaluate_m10_geolocation.py --seeds 10 --out artefacts/m10_geolocation.json` (56.7 s, exit 0)
* `python scripts/evaluate_m09_tracking.py --seeds 10 --out artefacts/m09_tracking.json` (17.8 s, exit 0)
* `python scripts/evaluate_m12_fusion.py --seeds 10 --out artefacts/m12_fusion.json` (130.2 s, exit 0)
* `python scripts/evaluate_m11_motion.py --seeds 10 --out artefacts/m11_motion.json` (197.9 s, exit 0)

No statement in this report concerns accident or casualty reduction: that needs longitudinal studies that have not been done.
