# M10 — GNSS + IMU pose fusion and offset-corrected object geolocation

Code: `processing/src/margatlas/positioning/` · contracts: `ObjectLocation` (`loc`), `DuplicateResolution`
(`dup`), `ObjectReference` (`oref`).

**Status: implemented; evaluated on SYNTHETIC geometry only. Smartphone GNSS is metre-level: no centimetre-level
accuracy is claimed. No independent field reference positions exist yet.**

## Commands

```bash
cd processing
uv run margatlas locate run <survey_id> --ingest-run <M03> --alignment-run <M04> --device-cal <M05> \
    --mount-cal <M05> --tracking-run <M09> [--orientation-run <M05 orient>]
uv run margatlas locate reference-template refs.csv     # independent surveyed positions (see below)
uv run margatlas locate import-references refs.csv --out refs.jsonl
uv run margatlas locate validate --runs <M10 runs...> --references refs.jsonl --out <dir>
uv run python ../scripts/evaluate_m10_geolocation.py --seeds 10 --out ../docs/benchmarks/m10_geolocation_sim.json
```

Outputs: `object_locations.jsonl`, `duplicate_resolutions.jsonl`, `frame_poses.csv` (position + σ, heading + σ,
attitude, raw phone fix per sampled frame), `heading_track.csv`, `detection_geolocations.csv` (each detection:
ground point + σ + range or the unresolved reason, plus the phone position), `positioning_summary.json`.

## Method

1. **Quality-aware position** — M04 smoothed GNSS interpolated to the frame time (no position across gaps > 3 s);
   per-axis σ = max(M04 σ, h_acc / 1.51 (Android 68 % radius), 1.0 m floor). Smoothing or repetition never claims
   better than the floor.
2. **GNSS + IMU heading** — yaw rate about gravity "up" (gyro · up vector from the M05 complementary filter);
   gyro scale/sign and bias regressed on GNSS course rate (robust; physical default −1 when there is not enough
   turning); Kalman filter (heading, bias) at 10 Hz corrected by GNSS course (only when moving) + RTS smoother;
   the gyro bridges stops and short gaps (≤ 30 s) with growing σ. No gyro → GNSS course only.
3. **Camera pose** — R_world←camera = R_world←vehicle(heading) · R_vehicle←camera(pitch, roll, mount yaw); camera
   centre = phone position + mount lateral offset + height. Pitch/roll per frame from the M05 orientation run
   (static mount with larger σ otherwise, flagged `IMU_UNAVAILABLE`).
4. **Ground-contact point** — bottom-centre of the box for upright assets (unresolved if the box is cut by the image
   bottom: base not visible), centre for flat defects (unresolved if truncated at any border).
5. **Pixel ray → ground** — undistort, rotate to the world, intersect the local road plane: ground point (UTM) and
   camera-to-object **range**. Converted to WGS84 with pyproj.
6. **Unresolved, never guessed** — no pose / heading σ > 5° / |roll| > 15° / ray < 3° below the horizon / range
   > 30 m / range σ > 15 % → the detection gets NO coordinates (reason recorded). An object is unresolved if none
   of its detections is resolved. The phone position is never used as the object position.
7. **Uncertainty** — numerical Jacobian over pixel (1.5 px), height, pitch, roll, mount yaw, frame time (per-frame)
   and GNSS position, heading (correlated between frames).
8. **Multi-frame position** — GLS over the object's detections with cov(z_i, z_j) including the GNSS position and
   heading errors with exp(−Δt/30 s) correlation (repeated views do not shrink them), robust removal of outliers
   (χ²₂ > 13.8); covariance ellipse and 95 % radius reported.
9. **Spatial duplicates** — M09 cross-track candidates and a 3 m spatial scan (e.g. repeated passes) are decided:
   co-observed in one frame → `kept_separate`; different class group → `kept_separate`; d² ≥ 13.8 or distance >
   max(5 m, 4σ) → `kept_separate`; same class, d² ≤ 4 and no other object of the group within max(1.5 m, 2σ) →
   `merged` (re-fused with all observations); otherwise `undecided` (object flagged
   `possible_duplicate_unresolved` for engineer review). The relative covariance cancels the shared GNSS error for
   nearby times and adds it up between passes.
10. **Baseline** — the basic phone-position tag (raw phone fix at the best-evidence frame) is stored on every
    ObjectLocation as `phone_tag_position` (labelled baseline) with its distance to the M10 position.

## SYNTHETIC evaluation (10 seeds × 8 scenarios; known geometry; not field accuracy)

Two passes over a 600 m straight + 90° arc road at 10 m/s, frames at 2 Hz; 30 roadside assets, 30 potholes, 10
neighbour pothole pairs 0.6–1.5 m apart; GNSS 1 Hz with correlated (τ 30 s) error σ 1.5 m + 0.3 m white; gyro bias
0.3 °/s; mount calibration error σ 0.2° (pitch); camera dynamics σ 0.6° / 0.5°. Errors are horizontal distances to
the true ground-contact point, per object and pass (median over seeds of per-seed median / p95).

| Scenario | Resolved | Phone tag med / p95 m | Phone tag (mean) | Offset single | Offset IVW (prototype) | **M10 GLS** | M10 95 % radius coverage | IVW coverage |
|---|---|---|---|---|---|---|---|---|
| baseline (GNSS σ 1.5 m) | 0.995 | 14.20 / 30.3 | 10.40 / 22.5 | 1.66 / 3.52 | 1.66 / 3.52 | **1.69 / 3.50** | 0.944 | 0.945 |
| GNSS σ 3 m | 0.995 | 15.91 / 32.1 | 12.08 / 24.2 | 3.29 / 6.91 | 3.25 / 6.78 | **3.32 / 6.78** | 0.930 | 0.952 |
| GNSS σ 0.8 m (open sky) | 0.995 | 13.82 / 29.7 | 9.90 / 22.0 | 0.96 / 1.99 | 0.96 / 2.03 | **0.97 / 1.99** | 0.957 | 0.933 |
| 20 s stops, gyro | 0.995 | 13.99 / 30.0 | 10.47 / 22.3 | 1.56 / 3.48 | 1.50 / 3.19 | **1.55 / 3.37** | 0.918 | 0.934 |
| 20 s stops, no gyro | 0.976 | 14.30 / 29.9 | 10.37 / 22.3 | 1.72 / 3.29 | 1.73 / 3.29 | **1.75 / 3.29** | 0.955 | 0.954 |
| no gyro | 0.995 | 14.20 / 30.3 | 10.40 / 22.5 | 1.66 / 3.52 | 1.68 / 3.52 | **1.71 / 3.48** | 0.956 | 0.945 |
| mount pitch error σ 0.5° | 0.981 | 14.20 / 30.3 | 10.40 / 22.5 | 1.71 / 3.62 | 1.79 / 3.71 | **1.79 / 3.72** | 0.952 | 0.943 |
| frames at 1 Hz | 0.957 | 13.12 / 28.7 | 11.03 / 24.1 | 1.47 / 2.96 | 1.46 / 2.96 | **1.46 / 2.95** | 0.969 | 0.965 |

Findings:
* **Offset correction is what matters**: phone-position tagging is wrong by the camera-to-object distance
  (median ≈ 14 m, p95 ≈ 30 m); offset-corrected positions are limited by the phone's GNSS error (median ≈ 1.1 × the
  per-axis GNSS σ, p95 ≈ 2.3 ×).
* **Multi-frame fusion does not beat a single good view here**: the correlated GNSS error dominates every method;
  GLS is kept because its covariance is derived (95 % radius contains 92–97 % of errors) rather than floored ad hoc.
* **Gyro**: no accuracy gain while moving (GNSS course is good at 10 m/s); it keeps heading through stops (resolved
  fraction 0.995 vs 0.976 without gyro).
* **Duplicates** (all scenarios): of 6,162 true cross-pass duplicate pairs 49 % merged, 50 % undecided, 0.4 %
  wrongly kept separate; of 2,961 distinct neighbour assessments 1 merged (1 Hz case), the rest kept separate or
  undecided. Undecided pairs are flagged, never silently merged.

## Field validation (workflow ready, not yet done)

References: ground-contact points of objects (base of a pole / sign, centre of a pothole) surveyed with RTK GNSS,
post-processed survey GNSS, DGPS or a total station (σ ≤ 0.5 m; the importer refuses worse), by someone not using
M10 output, recorded in `docs/templates/object_reference_template.csv` (role/initials only). Same safety rules as
the width protocol (docs/WIDTH_VALIDATION.md). `locate validate` matches references one-to-one (same class
group, ≤ 10 m) and reports median / p95 / RMSE / max error of M10 AND of phone tagging, missed / unresolved
references and 95 %-radius coverage; it marks results with < 20 matched references as insufficient and labels any
synthetic input.

## Tests (`tests/test_positioning.py`, 11)

Ray geometry along heading and above the horizon; offset correction vs phone tag (flat and upright, < 5 cm with
exact pose); every unresolved rule; uncertainty growth with range and heading lever arm, GNSS variance never
dropped; quality σ floor; heading fusion (gyro sign/scale estimated, opposite sign detected, stop bridged, GNSS-only
unknown in the stop); GLS (correlated errors give no false confidence, independent passes average, outlier
removed); duplicate decisions; contracts; simulation bounds; end-to-end survey (M03 → M04 → M09 → M10, with and
without the M05 orientation run; object within 1 m, phone tag > 5 m off) and the reference workflow (example row
and σ > 0.5 m refused).

## Limitations

Flat local road plane (slopes, cambers, kerbs add error); M04's travelled path and the phone's correlated GNSS error
bound absolute accuracy; heights of objects are not used (no size priors); the synthetic GNSS model is simpler than
urban multipath; no field validation yet.
