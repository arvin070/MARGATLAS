# M08 — Carriageway width measurement and road geometry analysis

Code: `processing/src/margatlas/width/` · contracts: `WidthSample` (extended), `NarrowRoadSection` (prefix `nrs`),
`WidthReference` (prefix `wref`) · field validation: [WIDTH_VALIDATION.md](WIDTH_VALIDATION.md).

**Status: implemented and tested on SYNTHETIC rendered roads only. No field validation has been done; no accuracy
claim for real roads is made. The 0.30 m MAE is a provisional research target.**

## Command

```bash
cd processing
uv run margatlas width run <survey_id> --ingest-run <M03> --alignment-run <M04> --device-cal <M05 device> \
    --mount-cal <M05 mount> --orientation-run <M05 orient> [--occluders <detection runs>] [--bin-m 10] \
    [--narrow-threshold-m 5.5] [--no-imu-correction] [--no-pitch-refinement]
uv run margatlas width simulate --out sim.json --frames 24 --seeds 2         # SYNTHETIC orientation study
```

Outputs (`runs/<survey_id>/<run_id>/`): `cross_sections.csv` (every attempt, valid or rejected, with reason and
uncertainty parts), `width_samples.jsonl` (`WidthSample`, one per cross-section, linked to road segment, chainage,
supporting frame, device + mount calibration, orientation source, confidence, flags), `width_profile.csv/.jsonl`
(chainage bins), `narrow_sections.jsonl`, `width_summary.json`, `overlays/` (BEV overlays, unredacted imagery,
local only).

## Method (per sampled frame)

1. **Camera pose for the frame** — mount height / yaw / lateral offset from M05; pitch and roll = mount pitch + IMU
   pitch deviation and IMU road roll from the M05 orientation run (body dive, squat, lean). Frames the M05 run marks
   as not projectable (pitch deviation > 2°, |roll| > 15°), outside IMU coverage or across IMU gaps are rejected.
2. **Distortion correction + inverse perspective mapping** — every cell of a metric bird's-eye grid (x 4–20 m,
   y ±9 m, 0.05 m) is projected through the full lens model (Brown–Conrady) and the frame is remapped once. The
   ground-plane homography `K [r1 r2 t]` is provided for undistorted images (`ipm.ground_homography`). Cells beyond
   the field of view, within 3° of the horizon or beyond 30 m are invalid.
3. **Road-surface segmentation** — training-free appearance model (Lab + local texture, shadow-tolerant) seeded
   from the surface directly ahead of the vehicle; markings (white/yellow top-hat ridges) detected separately;
   holes enclosed by road (potholes, patches, markings) filled. Replaceable by a learned segmenter (`mask_override`)
   once labelled data exists.
4. **Boundaries** — every BEV row scanned outward; robust polynomial fit per side; censored rows (edge outside the
   camera footprint) recorded.
5. **Shoulders** — a continuous edge line within 2.5 m inside the surface edge defines the carriageway edge; paved
   surface ≥ 0.3 m beyond it is a paved shoulder. Without edge lines the shoulder is `not_determined` (an
   unmarked paved shoulder cannot be told from the carriageway by appearance; unpaved shoulders are not
   differentiated); an edge line + shoulder on one side only is rejected as `shoulder_ambiguous`.
6. **Geometry check and pitch** — with road heading θ and a pitch-like scale error k, edge slopes are θ + k·y, so
   only ρ = (dw/dx)/w is observable. ρ is tested against its predicted spread (IMU pitch prior + a prior on real
   width change); z > 3 → `geometry_inconsistent` (grade change, gross pitch error, strong taper). A **survey-level
   static pitch bias** (mount calibration error) is estimated as the shorth of the per-frame parallel-edge
   corrections over all frames (≥ 10 frames, |bias| ≤ 1°, else not applied), then a per-frame Bayesian refinement
   with the remaining (IMU) prior is applied.
7. **Cross-sections** every 1 m from 5 to 15 m ahead, perpendicular to the fitted road axis; edges re-measured on
   the raw mask (sub-cell refinement) for checks; reported edges = robust boundary fit + median sub-cell offset.
8. **Uncertainty** (1σ, per cross-section): edge pixels (1 px through the full projection), segmentation (fit
   residual / effective rows ⊕ offset spread), static mount (height, pitch after bias, roll, yaw) and dynamic
   attitude — first-order numerical Jacobian of the re-projected width. Confidence = segmentation quality ×
   (1 − σ/0.5 m) — a ranking score, not a probability.
9. **Rejections** (null width + code + reason, never an invented value): `frame_quality` (M03 blur / low light),
   `orientation_unavailable`, `orientation_uncertain`, `steep_slope_or_pitch_change`, `seed_not_visible`,
   `poor_segmentation` (inhomogeneous seed or weak boundary contrast), `no_boundary`, `edge_out_of_view`,
   `boundary_discontinuity` (steps / kinks: vehicles or objects on the road, junctions, driveways), `centre_not_road`,
   `edge_irregular_or_occluded`, `occluded_by_object` (detector boxes), `geometry_inconsistent`,
   `shoulder_ambiguous`, `uncertainty_too_high` (σ > 0.5 m), `projection_failed`.

**Scale:** metric scale comes only from the calibrated camera height (and the projection geometry). No relative
monocular depth is used; the contract refuses a monocular width whose `scale_source` is not
`calibrated_mount_height`. Mounts without a passed physical scale check are flagged `SCALE_UNVERIFIED`; mounts with
no height or orientation are refused.

## Profile and narrow sections

Chainage bins (10 m): frames first (cross-sections of one frame share a pose), then the median over frames; random
σ / √n_frames, static mount σ kept (correlated). Bins traversed without a valid cross-section are kept with null
width and the dominant rejection code. Narrow sections: `below_threshold` (width + 1.645σ < 5.5 m by default,
IRC intermediate-lane carriageway; configurable) and `local_constriction` (width + 1.645σ more than 1 m below the
surrounding ±50 m median). Both are `unreviewed` candidates for engineers.

## SYNTHETIC orientation study (not field accuracy)

Rendered roads (`width/render.py`): width 3–9 m, vehicle anywhere in the road, heading ±0.02, curvature, edge lines /
centre line / paved and unpaved shoulders at random, camera 1280×720, f = 1000 px, k1 = −0.10; true dynamic pitch
σ 0.6°, roll σ 0.5° (lean σ 4° for two-wheelers); mount calibration error σ 0.2° pitch/roll, 0.02 m height; IMU
error σ 0.2°. Full table: `docs/benchmarks/m08_width_sim.json` (24 frames × 2 seeds per case, ≈ 260 cross-sections
attempted per case); summary in docs/STATUS.md.

## Tests (`tests/test_width.py`, 18)

Homography vs projection and inverse round trip; BEV metric placement; widths on rendered roads (with / without
lines, narrow, curved) within 0.15 m; paved shoulder differentiation and `not_determined` without lines; parked
vehicle, detector occlusion boxes, grade change, low-contrast verge, camera at the sky — all rejected; pitch
refinement recovers a 0.6° calibration error; IMU attitude interpolation, gaps and disallowed samples; profile
aggregation (frame correlation, static σ), narrow-section rules; contract rules; reference CSV import refuses
invalid rows (all-or-nothing); end-to-end survey on a synthetic package with rendered road video (7 m then 4 m):
contract-valid outputs, widths within 0.2 m, a narrow section found; bad inputs refused; validation workflow.

## Limitations

* Synthetic results only; the renderer is simpler than real roads (no worn markings, potholed edges, dust, glare,
  rain, crowds, parked vehicles along whole blocks, broken edges, vegetation overhang).
* Flat-plane model per frame; crossfall assumed negligible; frames on real tapers carry a bias (single-frame
  ambiguity between taper and pitch, ≈ +0.2 m in the taper case); grade changes are rejected, not modelled.
* Wide roads: near stations see only part of the road (edge out of view) — coverage falls with width.
* Unmarked paved shoulders are part of the measured width; unpaved shoulders are not differentiated.
* A long object along one edge for the whole frame (e.g. a parked bus) can still be taken as the edge unless a
  detector provides occluder boxes (no vehicle detector exists yet).
