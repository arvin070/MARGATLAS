# Fusion prototype — offset-aware geolocation, tracking and evidence fusion

Code: `processing/src/margatlas/fusion/` · contract: `DefectObservation` (`contracts/fusion.py`, new ID prefix `dfo`);
assets reuse `AssetObservation` (now with positions).

**Scope note:** built before the team's briefs, when no M08 had been specified (committed as "M08" in e68ff0d).
The team has since defined M08 = carriageway width (docs/WIDTH.md), M09 = multi-frame tracking and duplicate
removal and M10 = spatial verification; this prototype covers parts of M09/M10 and will be reworked there.
All accuracy figures are from simulation.

## Command

```bash
cd processing
uv run margatlas fuse <survey_id> --ingest-run <M03 run> --alignment-run <M04 run> \
    --device-cal <M05 device calibration> --mount-cal <M05 mount calibration> --detections <M06 run> [<M07 run> ...]
uv run python ../scripts/evaluate_fusion.py --seeds 10 --out ../docs/benchmarks/fusion_eval.json
```

Outputs (`runs/<survey_id>/<run_id>/`): `geolocated_detections.csv` (per detection: UTM + WGS84 position, σ, range,
or the reason it could not be located), `defect_observations.jsonl`, `asset_observations.jsonl`, `fusion_summary.json`.

## Method

1. **Pose at frame time** — M04 smoothed position (UTM), true heading and σ interpolated to the detection's
   monotonic time (M03); no pose across GNSS gaps > 3 s or without a heading (stationary) → not located.
2. **Ground point** — bottom-centre of the box for upright assets (streetlight, signboard, bus stop, milestone,
   guardrail, culvert), centre for flat objects (defects, crossings, footpaths, shoulders, drains), projected with the
   M05 `GroundProjector` (all its rejection rules apply: missing calibration, near horizon, range, lean, slope...).
3. **World point** — `P + x·f(ψ) + y·l(ψ)` with full 2×2 covariance: pose σ², rotated projection covariance,
   heading σ × lever arm, and speed × frame-time uncertainty along track. Rejected projections get **no coordinates**.
4. **Association** — per class, a detection joins the compatible cluster (Mahalanobis² < 9.21 on summed covariances,
   distance cap max(4 m, 3σ), at most one detection per frame per object); otherwise it starts a new one. Unlocated
   detections are chained only with same-class detections in adjacent frames (≤ 2.5 s) and keep null positions.
5. **Fusion** — inverse-variance weighted position; covariance floored at the smallest member pose variance because
   successive views share correlated GNSS/heading errors (repetition must not create false confidence).
6. **Chainage / side** — projected onto the M04 travelled path: chainage (lower bound after GNSS gaps) and signed
   lateral offset (+ left), `side_of_road` for assets.
7. **Status and flags** — defects `uncertain` until an engineer review confirms; assets inherit `unsupported` when
   their category has no validated detector; flags `SINGLE_VIEW`, `SCALE_UNVERIFIED` (scale not verified),
   `FRAME_TIME_ESTIMATED`, plus member flags; evidence = member detections' frame evidence.

## Measured on synthetic scenes (10 seeds each; not field accuracy)

Path 600 m straight + 90° arc (r = 200 m), 10 m/s, frames every 1 s, 40 roadside assets (3.5–7 m lateral) +
40 potholes; camera 1280×720, f = 1000 px, height 1.1 m, pitch −15°; correlated GNSS error (τ 30 s), detection
probability 0.85, pixel σ 2 px, 0.1 false positives/frame unless varied. Scoring uses ground-truth ownership of each
detection: duplicate = a real object split into > 1 located cluster; false cluster = built only from false positives.

| Scenario | Recall (seen) | Recall (located) | False clusters | Duplicates | Median error m | p90 error m | Stated σ m |
|---|---|---|---|---|---|---|---|
| baseline_gnss1m_heading1deg_1s | 0.89 | 0.98 | 0.11 | 0.3 % | 1.20 | 1.88 | 1.05 |
| gnss_3m | 0.80 | 0.88 | 0.10 | 1.4 % | 3.56 | 5.78 | 3.00 |
| heading_3deg | 0.89 | 0.98 | 0.11 | 0.6 % | 1.27 | 2.13 | 1.08 |
| frames_0p5s | 0.98 | 0.99 | 0.17 | 0.6 % | 1.33 | 2.14 | 1.00 |
| pixel_noise_6px | 0.88 | 0.98 | 0.11 | 1.0 % | 1.34 | 2.32 | 1.05 |
| miss_rate_40pct | 0.73 | 0.97 | 0.11 | 0.0 % | 1.38 | 2.31 | 1.08 |
| false_positives_0p5_per_frame | 0.87 | 0.94 | 0.38 | 0.7 % | 1.38 | 2.25 | 1.00 |

Provisional targets: median geolocation error ≤ 5 m and duplicate rate ≤ 5 % are met **in simulation** for every
scenario; at GNSS σ 3 m the p90 error reaches 5.8 m. "Recall (seen)" < "recall (located)" because far detections are
rejected by the projector (no invented coordinates). False clusters scale with detector false positives — fusion does
not remove them. Development found two issues fixed before these numbers: a fixed 4 m association cap split far
sightings (now adaptive), and an earlier scoring that counted nearby false positives as duplicates.

## Tests (`tests/test_fusion.py`, 9)

Heading/offset rotation (north, east), covariance terms (lever arm, frame-time), rejected projection / missing pose →
no coordinates, ground-pixel rule, association rules (same frame, class, distance, temporal chaining), covariance
floor, simulation regression bounds, `DefectObservation` contract rules, and an end-to-end run on a synthetic survey
(M03 + M04 + synthetic calibration): a static pothole seen in every frame fuses into one observation within 0.5 m of
truth on the correct side, an above-horizon detection stays unlocated with its reason, reruns are refused.

## Limitations

No field validation (no real survey, no surveyed reference points). Flat-road and travelled-path assumptions from
M04/M05 carry over; correlated GNSS bias moves whole clusters (fusion cannot remove it); association is greedy and
per class; tracks are not merged across separate passes beyond the position gate; heights / sizes of objects are
not estimated.
