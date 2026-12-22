# M27 — Scientific evaluation report (final)

**There is no field validation. No authorised pilot survey has been carried out** ([FIELD_SURVEY_REPORT.md](FIELD_SURVEY_REPORT.md)).

Each figure below is labelled with its evidence class:
* **public dataset**: RDD2022 images, real roads but not MARGATLAS phone footage;
* **synthetic**: MARGATLAS simulators or synthetic packages with known truth;
* **system measurement**: this laptop processing synthetic input.

No figure is a real-world MARGATLAS result. No target is met, because targets count as met only with field evidence.
Sources:
* M18 evaluation run [`benchmarks/m18/2026-12-20_full/`](benchmarks/m18/2026-12-20_full/REPORT.md);
* M24 synthetic scenario ([VERIFICATION.md](VERIFICATION.md));
* M26 benchmark [`benchmarks/m26/2026-12-22/`](benchmarks/m26/2026-12-22/results.json);
* M27 runs [`benchmarks/m27/2026-12-22/`](benchmarks/m27/2026-12-22/pipeline_vs_agents.json) and
  [`e2e/2026-12-22/`](e2e/2026-12-22/e2e_report.json).

## Requested metrics

| Metric | Value | Evidence | Field result |
|---|---|---|---|
| Defect precision / recall / F1 | 0.582 / 0.479 / 0.525 (mAP@0.5 0.539); India 0.545 / 0.381 / 0.449 | public dataset (RDD2022 test, 1,751 images) | BLOCKED |
| Asset detection precision / recall | — | none: no labelled asset data, no asset model | BLOCKED |
| Road width MAE / RMSE | 0.096 / 0.180 m (coverage 70 %); two-wheeler 0.084 / 0.121 m; 0 of 528 cross-sections in two stress cases | synthetic renders (M08) | BLOCKED |
| Road length % error | 0.09–1.19 % in 7 cases; 10.4 % with a 30 s GNSS dropout on a curve | synthetic tracks (M04) | BLOCKED |
| Localisation error median / 95th percentile | 1.69 / 3.50 m at GNSS σ 1.5 m (0.97 / 1.99 m at σ 0.8 m; 3.32 / 6.78 m at σ 3 m) | synthetic (M10) | BLOCKED |
| Duplicate detection rate | 3.5 % baseline; 1.9–7.5 % over 7 scenarios | synthetic (M09) | BLOCKED |
| Confidence calibration | location: the 95 % radius covers 91.8–96.9 % of true positions. Detection scores are **uncalibrated** (never measured) | synthetic (M10); detection: not measured | BLOCKED |
| Processing latency per km | sensors only 2.0 s/km; video + width 38.4 s/km; with the real damage model on CPU 875 s/km | system measurement (M26) | phone video not available |
| Peak system / GPU memory | 231 / 313 / 1,296 MiB process RSS for the three workloads; GPU 0 MiB (CPU-only torch; RTX 3050 6 GB idle) | system measurement (M26) | — |
| Smartphone battery consumption | — | none: the app has run only on an emulator | BLOCKED |
| Agent execution success / failure | e2e run: 31 agent tasks, 27 succeeded (20 completed, 7 awaiting review), 3 blocked with reasons, 1 skipped (not applicable), 0 failed. Fault injection: 20 runs, 46 injected faults, 24 tasks recovered by retry, 16 runs complete, 4 failed safely, 0 crashes | system measurement (M26 / M27) | — |

## Requested comparisons

| # | Comparison | Result | Evidence |
|---|---|---|---|
| 1 | Camera-only vs multimodal | camera-only recall 0.0 for speed breakers and rough stretches; multimodal keeps them (0.93 / 0.9) but its precision is lower (0.882 vs 0.908). M24 scenario: camera-only and multimodal-verified both P = R = 1.0 (test doubles make no false camera detections) | synthetic (M18 ablation, M24) |
| 2 | IMU-only vs multimodal | IMU-only recall 0.0 for avoided potholes; multimodal 0.8. M24 scenario: IMU-only P 0.5 / R 0.5 (reports the speed hump, misses the avoided pothole); multimodal-verified 1.0 / 1.0; vibration alone is never confirmed | synthetic |
| 3 | Raw vs filtered GNSS | length error, raw / filtered / smoothed: urban noise 10.7 / 10.7 / 0.46 %, stop-and-go 49.6 / 49.2 / 0.53 %, outliers 82.2 / 1.1 / 0.18 %; no method fixes the dropout on the arc (about 10.5 %) | synthetic (M04 / M18) |
| 4 | Basic vs calibrated (IMU-corrected) width | two-wheeler: 0.151 m MAE and 34 % coverage vs 0.086 m and 68 %; car braking dive 0.280 vs 0.073 m | synthetic (M08 / M18) |
| 5 | Phone geotag vs offset-corrected localisation | median / 95th percentile 14.2 / 30.3 m vs 1.69 / 3.50 m | synthetic (M10 / M18) |
| 6 | Single-frame vs multi-frame tracking | duplicate rate 1.29 vs 0.035; incorrect merges 0.013 | synthetic (M09 / M18) |
| 7 | Original pipeline vs multi-agent orchestration | see the next section | system measurement (M27) |

## Benefit and overhead of the agent architecture (measured)

The pre-M22 `run_pipeline` (git `b26e9e6`, run from a separate worktree) and the current orchestrated
`run_pipeline` were run on identical synthetic packages, 3 runs each, alternating, each in a fresh process.

| Workload | Original pipeline (median) | Agents (median) | Same run ids for every stage that ran |
|---|---|---|---|
| Sensors only, 180 s | 3.95 s (3.92–3.98) | 2.83 s (2.82–2.84) | yes |
| Video + width, 60 s | 15.73 s (15.58–16.05) | 14.80 s (14.66–14.80) | yes |

* The orchestrated runs were about 1 s **faster**. The cause was **not isolated**: the outputs are identical, so this
  is not claimed as a benefit of the architecture.
* The scheduling overhead measured by telemetry (wall time minus the sum of task durations) is 0.04–1.9 s (M26).
* The agent version also runs three extra tasks: M24 verification, evidence integrity and uncertainty.
* **Failure isolation (measured):** with an injected width failure, the original pipeline completed **4** stages
  before stopping; the agents completed **6** (motion, hazards and assessment still ran). Both report the failure,
  and the job is retried.
* **Other measured benefits:**
  * every skipped or blocked stage carries its reason;
  * interrupted jobs resume from checkpoints (0.67 s resume; artefacts identical to an uninterrupted run, M26);
  * per-task telemetry and agent status in the dashboard.
* **Cost:** about 5,100 lines for the agent, orchestration, messaging and observability layer, plus about 1,200 for
  verification and safety. These are more components to maintain.

## Defects found by the end-to-end and benchmark runs (fixed)

1. **M14 calibration registration** (found in M27). Registering one phone / mount calibration for a second survey
   silently removed it from the first survey (primary-key merge). In the first e2e run, survey 1's orientation and
   width were BLOCKED as a result. The fix is migration `0006` (survey ↔ calibration links); different content under
   the same id is now refused with 409. Regression test `tests/test_integration_m27.py`.
2. **M24 verification run id** (found in M26). It was not reproducible across reprocessing; fixed.

## Missing evidence (unchanged by M27)

* field width, length, localisation and uncertainty calibration against independent references;
* hazard and defect precision / recall on phone video;
* asset detection;
* detection-score calibration;
* battery, storage and offline reliability on a phone;
* any effect on crashes or casualties (would need a longitudinal study; no claim is made).
