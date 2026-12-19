# M11 — Road surface motion and vibration intelligence

Code: `processing/src/margatlas/motion/` · contract: `MotionEvent` (prefix `mev`).

**Status: implemented; evaluated on a SYNTHETIC half-car model only. Smartphone vibration indices are NOT
International Roughness Index (IRI) measurements. Every event is a candidate; a vibration peak alone is never a
confirmed pothole, and no vibration does not mean no defect (the wheels may have missed it).**

## Command

```bash
cd processing
uv run margatlas motion <survey_id> --alignment-run <M04 run> [--mount-cal <M05 mount>] [--labels labels.csv]
uv run python ../scripts/evaluate_m11_motion.py --seeds 10 --out ../docs/benchmarks/m11_motion_sim.json
```

Outputs: `motion_events.jsonl` (MotionEvent: timestamps start/peak/end, duration, speed ± σ, vehicle position ±
σ and chainage at the peak, features, rule scores, explanation, mount quality, quality indicators, timing
uncertainty, IMU-window evidence), `vibration_windows.csv`, `motion_summary.json`.

## Processing

1. **Timestamps / irregular sampling** — sort; remove exact duplicates and backwards steps (counted); resample to
   100 Hz interpolating only inside gaps ≤ 50 ms; longer gaps stay empty and split filtering segments.
2. **Gravity compensation / orientation** — M05 complementary filter (accelerometer + gyroscope) gives the
   device-frame "up" vector per sample, so mount re-orientation is followed; without a gyroscope a 0.5 Hz
   low-pass of the accelerometer (flagged). a_z = (a − g·up)·up; horizontal remainder a_h.
3. **IMU coordinate transformation** — forward axis from the M05 mount calibration (R_vehicle←camera ·
   R_device←cameraᵀ) or, without it, the horizontal device direction whose acceleration best correlates with GNSS
   dv/dt (used only if r ≥ 0.5); lateral = up × forward; pitch rate = gyro · lateral.
4. **IMU–GNSS timing** — cross-correlation of IMU longitudinal acceleration and GNSS dv/dt (±2 s); applied only
   when |lag| ≥ 0.25 s and correlation ≥ 0.7 (estimates are noisy: ±0.2–0.5 s in simulation); event timing σ
   0.15 s if consistent / corrected, else 0.3 s.
5. **Noise filtering** — zero-phase Butterworth band-pass 0.5–25 Hz (body + wheel vibration); > 25 Hz kept as a
   separate engine / mount band.
6. **Window features** (1 s, hop 0.5 s) — RMS, peak, crest, kurtosis, FFT band shares (0.5–3, 3–8, 8–20 Hz),
   dominant frequency, spatial frequency f/v, RMS per speed, pitch-rate RMS.
7. **Speed normalisation** — robust log–log fit rms = a·v^b over the survey's moving windows (upper outliers
   excluded); vibration index = rms / (a v^b) (1 = typical for this vehicle + mount + speed); z-score.
8. **Peaks** — maxima of the 80 ms RMS envelope above max(2 m/s², 6 × local robust σ over 10 s); bounds at 30 % of
   the peak envelope.
9. **Mount quality** — sample rate / jitter / gaps, gyroscope presence, stationary vibration (engine / loose
   mount), up-vector stability (mount slipping), clipping, speed-independent resonance → good / acceptable / poor
   with reasons.
10. **Candidates** (documented in `motion/rules.py`; thresholds provisional, set on development seeds 0–4):
    peaks below 2 m/s vehicle speed are skipped (stationary / idle vibration, door slams); pothole-like impact
    (short, ≥ 6 Hz, strong, no approach deceleration, front/rear axle pair at wheelbase/speed); speed-breaker-like
    (low-frequency heave, approach deceleration or ≤ 6 m/s, pitch motion, duration, axle pair); otherwise
    isolated_shock_unclassified; rough surface segments = ≥ 3 s of vibration index ≥ 2 without a dominant shock.
    Each criterion is listed as met / not met in `rule_explanation`.

## Learned models (CNN-GRU)

Not trained. `motion/learning.py` defines the gate: per class ≥ 300 independently labelled events (field
inspection or engineer video review — never M11's own outputs) from ≥ 20 sites and ≥ 3 vehicles, enabling site-
and vehicle-grouped splits without leakage between adjacent windows or repeated passes. No such labels exist; the
summary records the readiness check.

## SYNTHETIC evaluation (held-out seeds 100–109; 15 km per scenario)

Half-car of two golden-car quarter-cars (body bounce ≈ 1.3 Hz, wheel hop ≈ 10 Hz, wheelbase 2.5 m), smooth base
profile, 8 one-track potholes (0.4–0.9 m, 3–8 cm), 3 IRC-style humps (3.7 m, 10 cm, driver slows to ~5 m/s),
2 rough stretches (60–150 m), a 15 s stop with idle vibration, random mount rotation, 100 Hz with jitter, gaps and
duplicates, GNSS speed 1 Hz. Cells: recall (any candidate) / recall (correct type) / precision.

| Scenario | Pothole-like | Speed-breaker-like (recall / precision) | Rough segment (recall / precision) | False candidates / km |
|---|---|---|---|---|
| baseline 11 m/s | 0.90 / 0.90 / 0.84 | 0.87 / 0.93 | 0.90 / 0.84 | 0.00 |
| slow 6 m/s | 0.90 / 0.89 / 0.88 | 0.90 / 0.90 | 0.45 / 0.77 | 0.13 |
| fast 16 m/s | 0.90 / 0.89 / 0.85 | 0.87 / 0.87 | 0.50 / 0.91 | 0.07 |
| no gyroscope | 0.90 / 0.90 / 0.84 | 0.83 / 0.93 | 0.90 / 0.84 | 0.00 |
| IMU clock offset 0.5 s | 0.90 / 0.90 / 0.85 | 0.87 / 0.93 | 0.90 / 0.84 | 0.00 |
| mount re-oriented 25° | 0.90 / 0.90 / 0.84 | 0.87 / 0.93 | 0.90 / 0.84 | 0.00 |
| rougher base road | 0.90 / 0.90 / 0.71 | 0.80 / 1.00 | 0.95 / 1.00 | 0.07 |
| gaps + jitter | 0.88 / 0.85 / 0.84 | 0.83 / 0.86 | 0.90 / 0.91 | 0.13 |

Failure cases: about 10 % of potholes are too shallow / short to exceed the peak threshold; pothole-like
candidates inside rough stretches are counted against precision (13 of 86 in the baseline) — rough roads produce
pothole-like impacts; rough-segment detection is speed-sensitive (0.45–0.5 recall at 6 or 16 m/s) because the
speed model absorbs the roughness. Stationary vibration produced no events in any scenario.

## Tests (`tests/test_motion.py`, 12)

Gravity removal for arbitrary mount rotations; vertical vibration amplitude + FFT features; orientation change
mid-survey; missing gyroscope / accelerometer / GNSS speed; stationary vibration and door slam skipped; timing
errors (duplicates, backwards steps, long gaps not interpolated); IMU–GNSS offset estimate; speed model; rules
(explanations, peak alone not a pothole); contract (never "confirmed", never IRI); simulation bounds; end-to-end
survey run and readiness gate.

## Limitations

Synthetic vehicle model only (linear suspension, single vehicle, no tyre enveloping, no two-wheeler model);
thresholds are not validated on field data; positions are the vehicle's (the defect is under a wheel, ±1–2 m
plus GNSS error); vibration indices depend on vehicle, tyres, mount and speed and are not comparable across
vehicles; not IRI.
