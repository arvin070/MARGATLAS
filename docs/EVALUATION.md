# M18 — Scientific evaluation (actual results, failures and missing evidence)

Code: `processing/src/margatlas/evaluation/` · command `margatlas evaluate --out DIR [--quick] [--suites …]
[--field field.json] [--damage-model DIR]` · committed run: [`docs/benchmarks/m18/2026-12-20_full/`](benchmarks/m18/2026-12-20_full/REPORT.md)
(`results.json`, generated `REPORT.md`, every evaluator's output in `artefacts/` with SHA-256 and the exact command).

**Read this first.** No pilot survey has been carried out, so **there is no field validation of any MARGATLAS
measurement**. Every number below comes from one of three sources:

* **synthetic simulation**: MARGATLAS simulators with known truth. These show what the method can do under the
  simulator's assumptions, not field accuracy;
* **public dataset**: RDD2022 images, which are real roads but not MARGATLAS phone footage;
* **system measurement**: this laptop, processing synthetic input.

A provisional target counts as met only with field evidence, so **no target is met**. Nothing here says MARGATLAS
reduces crashes or casualties: that would need a longitudinal study that has not been done.

The committed run (2026-12-20, 140 metrics, 0 evaluator failures) was made on the M18 working tree on top of commit
`eda61b8`, before M18 was committed, on a 12-CPU / 15 GiB laptop with no GPU. All seeds are fixed. A rerun with the
same commit reproduces the synthetic metrics exactly; this is tested in `tests/test_evaluation.py` with quick
settings.

## Provisional targets (docs/ROADMAP.md) against the evidence that exists

| Target | Best available evidence | Value | Status |
|---|---|---|---|
| Defect precision ≥ 0.85 | public dataset, RDD2022 test, all countries (1,751 images) | 0.582 | **not met** |
| Defect recall ≥ 0.80 | same | 0.479 | **not met** |
| Defect precision / recall, India subset | RDD2022 test, India (1,134 images) | 0.545 / 0.381 | **not met** |
| Asset precision ≥ 0.85 | none (no labelled asset data) | — | missing evidence |
| Width MAE ≤ 0.30 m | synthetic renders, car, pitch −10° | 0.096 m (coverage 70 %) | synthetic only; field missing |
| Length error ≤ 2 % | synthetic tracks, 8 cases | 0.09–1.19 % in 7 cases; **10.4 %** with a 30 s GNSS dropout on a curve | synthetic only; one synthetic failure |
| Median geolocation ≤ 5 m | synthetic geometry, GNSS σ 1.5 m | 1.69 m (95th percentile 3.5 m) | synthetic only; field missing |
| Duplicate rate ≤ 5 % | synthetic tracking scenes | 3.5 % baseline; **7.5 %** at GNSS σ 2 m, **6.7 %** with heavy duplicate boxes | synthetic only; two synthetic failures |

## Computer vision

The M06 Faster R-CNN baseline `rddfrcnn-6c7e7729eeac` on the RDD2022 test split (imported from the M06 measured
evaluation; IoU 0.5; thresholds chosen on validation):

| | Precision | Recall | F1 | AP50 |
|---|---|---|---|---|
| D00 longitudinal crack | 0.485 | 0.523 | 0.503 | 0.496 |
| D10 transverse crack | 0.729 | 0.631 | 0.677 | 0.710 |
| D20 alligator crack | 0.731 | 0.387 | 0.506 | 0.522 |
| D40 pothole | 0.577 | 0.420 | 0.486 | 0.429 |
| **all (micro)** | **0.582** | **0.479** | **0.525** | mAP@0.5 **0.539**, mAP@[.5:.95] **0.237** |
| India only | 0.545 | 0.381 | 0.449 | mAP@0.5 0.314 |

* **Segmentation IoU:** no segmentation model exists. The metric is implemented and tested; no result.
* **Roadside assets:** no independently labelled data, so no result.
* **Phone footage:** no labelled MARGATLAS frames. Results may not transfer to the phone, mount, resolution and
  Indian roads; the India subset is already markedly weaker.

## Road geometry (synthetic)

* **Width** (M08): MAE 0.096 m / RMSE 0.180 m / coverage 70 % for a car at pitch −10°, and 0.084 / 0.121 / 66 % for a
  leaning two-wheeler.
  * **Failure:** the parked-vehicle and low-contrast-verge stress cases accept **0 of 528** cross-sections. The method
    refuses rather than guesses, but it gives no width there.
* **Length** (M04, smoothed GNSS): mean |error| 0.09–1.19 % on straight, arc, S-curve, stop-and-go, outlier and
  straight-dropout cases (95th percentile up to 2.13 % on the tight S-curve).
  * **Failure:** a 30 s dropout on a 150 m-radius arc gives **10.4 %**, because the chord across the gap is shorter
    than the arc. It is flagged as a lower bound, but it is still an error.

## Geolocation (synthetic)

* **M10 offset-corrected positions:** median / 95th percentile 1.69 / 3.50 m at GNSS σ 1.5 m, 3.32 / 6.78 m at σ 3 m,
  and 0.97 / 1.99 m at σ 0.8 m.
* **Uncertainty calibration:** the 95 % radius covers 91.8–96.9 % of true positions across 8 scenarios. It is
  slightly overconfident with 20 s stops (91.8 %) and at GNSS σ 3 m (93.0 %).
* **Duplicates and incorrect merges** (M09): duplicate rate 1.9–7.5 % and incorrect-merge rate 0–1.9 % across 7
  scenarios. Two scenarios exceed the 5 % duplicate target (see above).

## Hazard fusion (synthetic)

* **M12 fusion:** precision 0.81–0.91 across 5 scenarios.
  * Recall for potholes driven over: 0.89–1.0.
  * Recall for potholes avoided (camera-only evidence): 0.5–0.86; at night (camera recall 0.4) only **0.50**.
  * With 3 camera false positives per km, precision falls to **0.81**.
* **M11 rough-surface recall:** 0.9 at 11 m/s, but only **0.45 at 6 m/s and 0.50 at 16 m/s**, because the vibration
  rules are speed-sensitive.

## Ablations (synthetic; full table in the run report)

1. **Camera only, IMU only, fusion:**
   * camera-only misses every speed breaker and rough stretch (recall 0.0);
   * IMU-only misses every avoided pothole (recall 0.0);
   * fusion keeps both (avoided 0.8, breakers 0.93, rough 0.9), but its precision (0.882) is **lower** than either
     modality alone (0.908 / 0.928).
2. **Raw, filtered and smoothed GNSS (length error):** for example, urban noise 10.7 / 10.7 / 0.46 %, stop-and-go
   49.6 / 49.2 / 0.53 %, and outliers 82.2 / 1.1 / 0.18 %. Filtering removes outliers; smoothing removes noise
   accumulation and stationary drift. Neither helps the dropout-on-arc case (about 10.5 % in all three).
3. **Basic (no IMU) vs IMU-corrected geometry (width MAE, coverage):**
   * two-wheeler, pitch −10°: 0.151 m and 34 % without IMU, vs 0.086 m and 68 % with IMU;
   * car braking dive: 0.280 m vs 0.073 m.
4. **Single-frame vs multi-frame tracking:** with every detection treated as an object, the duplicate rate is
   **1.29** (more extra reports than real objects); M09 brings it to 0.035, at the cost of an incorrect-merge rate of
   0.013.
5. **Phone geotag vs offset-corrected geolocation:** median / 95th percentile 14.2 / 30.3 m vs 1.69 / 3.50 m at GNSS
   σ 1.5 m.

## System performance (this laptop, synthetic input, CPU only)

| Configuration | Latency | Peak memory | Package storage | Derived storage | Offline (network blocked) |
|---|---|---|---|---|---|
| Sensors only, 180 s, 1.33 km | 3.1 s/km | 199 MiB | 1.4 MiB/km | 1.5 MiB/km | passed (0 connection attempts) |
| + video 640×360 + calibrations (width), 0.37 km | 40.8 s/km | 301 MiB | 9.9 MiB/km* | 19.6 MiB/km | passed |
| + damage detection on CPU (0.5 s sampling), 0.37 km | **812.6 s/km** (about 13.5 min/km) | 1,263 MiB | 9.9 MiB/km* | 19.7 MiB/km | passed |

\* Synthetic video is low-resolution, so this is not representative of a phone recording.

**Missing evidence:** battery consumption, phone storage per km at the capture resolution, and offline reliability of
capture on the phone. All three need a real phone (the app has only run on an emulator). CPU detection at about
13.5 min/km is slow; the GPU was not used in this evaluation.

## Missing evidence (complete list from the run)

* field width, length, geolocation and uncertainty calibration against independent references;
* hazard precision / recall on a pilot route;
* defect detection on MARGATLAS phone video;
* asset precision;
* segmentation IoU;
* battery, phone storage and phone offline reliability.

The way to obtain them is [PILOT_PROTOCOL.md](PILOT_PROTOCOL.md), followed by
`margatlas evaluate --field field.json`. Config format:

```json
{"width": {"runs": ["<width run dir>"], "references_jsonl": "<imported width references>"},
 "geolocation": {"runs": ["<M10 run dir>"], "references_jsonl": "<imported object references>"},
 "length": {"alignment_run": "<M04 run dir>", "reference_length_m": 1234.5}}
```

## Tests

`tests/test_evaluation.py` (10):
* known-answer metrics (P/R/F1, AP, IoU, MAE / RMSE, coverage, length error, geodesic errors including swapped
  lat/lon, percentiles, calibration of a perfectly calibrated and an overconfident estimator, duplicate and merge
  rates) and invalid inputs;
* target-comparison rules: nothing is "met" without field evidence;
* a deterministic rerun gives identical results;
* the field suite reports missing evidence;
* the pipeline completes with the network blocked, and the network guard really blocks.
