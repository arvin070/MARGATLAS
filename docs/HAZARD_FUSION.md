# M12 — Multimodal road hazard evidence fusion

Code: `processing/src/margatlas/hazards/` · output contract: `HazardRecord` (extended with optional M12 fields).

**Status: implemented; ablations on a SYNTHETIC common reference only. No independently labelled field data
exists yet; the field ablation workflow is ready.**

## Commands

```bash
cd processing
uv run margatlas hazards <survey_id> --alignment-run <M04> [--positioning-run <M10>] [--motion-run <M11>] \
    [--width-run <M08>] [--mode multimodal|camera_only|imu_only]
uv run margatlas hazards-validate --runs <M12 runs...> --references refs.jsonl --out <dir>   # field ablation
uv run python ../scripts/evaluate_m12_fusion.py --seeds 10 --out ../docs/benchmarks/m12_fusion_sim.json
```

Outputs: `hazard_records.jsonl`, `fusion_log.csv` (one line per hazard: camera object, motion event, P_hit,
passage delay, full explanation), `hazard_summary.json`.

## Rules (all in `hazards/fusion.py`)

* **Evidence**: camera = M10 ObjectLocation of a road-defect class + its M09 track (aggregated score, frames,
  quality flags); IMU = M11 MotionEvent; geometry = M08 width profile and NarrowRoadSection. Roadside assets are
  not fused here (no IMU signature) and go to M13 directly.
* **Chainage-based matching**: |Δchainage| ≤ 3·√(σ_cam² + σ_imu²); a rough-surface segment matches objects
  inside its chainage range.
* **Camera–IMU alignment / passage delay**: the vehicle reaches the object's chainage at t_pass (M04
  chainage(t), first crossing after the first camera view); passage delay = t_pass − first view; the IMU peak must
  be within max(1 s, 3σ_t + wheelbase / v) of t_pass (front then rear axle).
* **Traversal model**: P_hit = probability that a wheel (track ±0.75 m, contact 0.2 m) crosses the object
  (half-width 0.3 m) given its lateral offset from the vehicle path (M10) with relative σ 0.4 m.
* **Confidence** (detection confidence: "does it exist?") = sigmoid(logit(prior 0.3) + Σ weighted log LR):
  camera LR 1 + 8·score (≥ 2 frames) or 1 + 3·score (single view), weight × 0.8 if the model is unvalidated,
  × 0.8 if the class is inconsistent; IMU LR pothole-like / speed-breaker-like 1 + 4·score, rough 1 + 3·score,
  unclassified shock 2, weighted by mount quality (good 1, acceptable 0.7, poor 0.3, unknown 0.5).
* **Absence of vibration** (no matched IMU event): LR = max(0.5, 1 − 0.5·P_hit·w_mount) only if the motion data
  cover the passage, the vehicle moved ≥ 3 m/s and P_hit ≥ 0.5; otherwise uninformative. It can lower a camera
  hazard's confidence a little but never removes it; potholes the wheels straddled or passed are unaffected.
* **Conflicts**: camera defect vs IMU speed-breaker-like at the same place → both hypotheses reported as separate
  hazards, both `conflicting`, the IMU LR not applied to the defect.
* **Missing sensors**: modalities_available lists what the survey had; missing modalities are uninformative and
  stated in the explanation; camera-only / IMU-only modes are the baselines.
* **Positional uncertainty** (separate from confidence): M10 σ / 95 % radius for camera objects; IMU-only hazards
  use the vehicle position ⊕ 1.5 m (unknown wheel lateral position), `position_status = vehicle_position`.
* **Preliminary review priority** (evidence strength only; M13 assesses severity): 60 × confidence + 20 ×
  agreement (multimodal 1, single 0.5, conflicting 0.25) + 20 × positioning quality (1 − r95/10 m).
* Geometry: NarrowRoadSection → `narrow_road_section` / `local_road_constriction` hazards with confidence
  Φ((reference − width)/σ); carriageway width at each hazard's chainage is attached as context.

## SYNTHETIC ablation (common reference, held-out seeds 100–109; 15–20 km per scenario)

Reference per seed: potholes the wheels HIT, potholes AVOIDED (between / outside the wheel tracks), speed humps,
rough stretches (M11 half-car generator); IMU = the real M11 analysis of the simulated signals; camera simulated
from the truth (recall 0.85, score 0.55–0.95, 1–5 frames, chainage σ 1.5 m, lateral σ 0.3 m, 1 false positive/km).
Reported = confidence ≥ 0.5.

| Scenario | Method | Pothole hit | Pothole avoided | Speed hump | Rough | Precision | False / km |
|---|---|---|---|---|---|---|---|
| baseline | camera only | 0.93 | 0.80 | 0.00 | 0.00 | 0.91 | 0.67 |
| baseline | IMU only | 1.00 | 0.00 | 0.93 | 0.90 | 0.93 | 0.67 |
| baseline | **multimodal** | **1.00** | **0.80** | **0.93** | **0.90** | 0.88 | 1.40 |
| baseline | absence invalidates (ablation) | 1.00 | 0.07 | 0.93 | 0.90 | 0.92 | 0.80 |
| baseline | no traversal model | 1.00 | 0.50 | 0.93 | 0.90 | 0.93 | 0.80 |
| baseline | no adaptive weights | 1.00 | 0.80 | 0.93 | 0.90 | 0.87 | 1.53 |
| night (camera recall 0.4) | camera only | 0.28 | 0.50 | 0.00 | 0.00 | 0.82 | 0.53 |
| night | **multimodal** | **0.99** | 0.50 | 0.93 | 0.90 | 0.88 | 1.33 |
| loose mount | IMU only | 0.00 | 0.00 | 0.00 | 0.00 | – | 0.00 |
| loose mount | camera only | 0.93 | 0.80 | 0.00 | 0.00 | 0.91 | 0.67 |
| loose mount | **multimodal** | 0.89 | 0.80 | 0.00 | 0.00 | 0.91 | 0.60 |
| loose mount | absence invalidates | 0.45 | 0.00 | 0.00 | 0.00 | 1.00 | 0.00 |
| loose mount | no adaptive weights | 0.91 | 0.80 | 0.00 | 0.05 | 0.85 | 1.13 |
| 8 avoided potholes / 2 km | **multimodal** | 1.00 | 0.86 | 0.97 | 0.80 | 0.86 | 1.70 |
| 8 avoided potholes | absence invalidates | 0.95 | 0.06 | 0.97 | 0.80 | 0.85 | 1.20 |
| camera FP 3 / km | camera only | 0.93 | 0.80 | 0.00 | 0.00 | 0.75 | 2.20 |
| camera FP 3 / km | **multimodal** | 1.00 | 0.80 | 0.93 | 0.90 | 0.81 | 2.53 |

Full table (all methods × scenarios, example failure cases): `docs/benchmarks/m12_fusion_sim.json`.

**Improvements**: multimodal finds every hazard class that either modality finds — potholes hit 1.00 vs 0.93
(camera), avoided potholes 0.80 vs 0 (IMU), humps and rough stretches from the IMU; at night the IMU keeps pothole
recall at 0.99 (camera 0.28).

**Regressions** (reported, not hidden): precision is lower than the best single modality (0.88 vs 0.93 IMU-only;
0.81 vs 0.92 with many camera false positives) because unconfirmed camera false positives stay reported — absence
of vibration may not remove them; with a loose mount pothole-hit recall drops from 0.93 (camera only) to 0.89 —
borderline single-view camera hazards fall below 0.5 after the (mount-weighted) absence term.

**Ablations confirm the design**: letting absence invalidate camera evidence loses 93 % of avoided potholes (and
55 % of hit potholes with a loose mount); without the traversal model 37 % more avoided potholes are lost; without
adaptive weights the poor-mount IMU adds false hazards (1.13 vs 0.60 per km).

**Failure cases** (examples in the JSON): shallow potholes below the IMU peak threshold and missed by the camera;
avoided potholes not seen by the camera; humps classified as unclassified shocks; camera false positives with
single high-score views.

## Tests (`tests/test_hazards.py`, 10)

Traversal probability; passage time and delay; agreement raises confidence and time gating; absence of
vibration never invalidates (straddled = unchanged, on-track = mild, floor respected; the strict ablation does
invalidate); conflicts keep both hypotheses; missing sensors and IMU-only hazards; adaptive weights; HazardRecord
M12 rules; synthetic ablation bounds; end-to-end M03 → M04 → M09 → M10 + M11 → M12 with camera-only / missing
IMU runs, refusal without evidence, and the reference ablation.
