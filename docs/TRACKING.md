# M09 — Multi-frame object tracking and duplicate removal

Code: `processing/src/margatlas/tracking/` · contracts: `ObjectTrack` (prefix `obs`), `CrossTrackCandidate`
(prefix `xtc`) · research: [research/M09_TRACKING.md](research/M09_TRACKING.md).

**Status: implemented; evaluated on SYNTHETIC scenes only. No annotated MARGATLAS tracks exist, so no field
tracking accuracy is claimed.**

## Command

```bash
cd processing
uv run margatlas track <survey_id> --ingest-run <M03> --alignment-run <M04> --device-cal <M05 device> \
    --mount-cal <M05 mount> --detections <M06 run> [<M07 run> ...]
uv run python ../scripts/evaluate_m09_tracking.py --seeds 10 --out ../docs/benchmarks/m09_tracking_sim.json
```

Outputs (`runs/<survey_id>/<run_id>/`): `object_tracks.jsonl` (ObjectTrack), `cross_track_candidates.jsonl`
(uncertain links for M10), `association_log.csv` (one row per detection decision and per merge, with cost terms,
gate values, second-best cost and reason), `tracking_summary.json`. Original detection runs are read only.

## Method

1. **Frames in survey order** (M03 sampled frames) with pose (M04), speed (stationary if < 0.3 m/s) and the M05
   projector. Each detection gets a ground point + covariance (offset-aware projection, as in the fusion
   prototype) or, when the projector rejects it (e.g. near the horizon), a **coarse association-only** point with
   relaxed limits (never output as a position).
2. **Same-frame duplicates**: boxes of one class group with IoU ≥ 0.5, near-containment of similar size, or
   overlapping boxes whose ground points are ≤ 0.3 m apart → attached to the primary (higher score) detection's
   track as `duplicate_detection_ids` (kept, not counted).
3. **Association per frame** (Hungarian; ByteTrack-style two stages: score ≥ 0.5 first, then low-score
   detections to remaining tracks; low-score detections never confirm a track on their own):
   * ground gate with the **relative** covariance (projection + heading lever arm + frame time of both
     observations + drift 0.10 m + 0.08 m/s × gap, capped at the pose σ): χ²(2) ≤ 9.21 and distance ≤ max(0.75 m,
     3σ); matches longer than 1.5 m must also overlap the pose-predicted box (grown 50 %);
   * otherwise the pose-predicted box (camera-motion compensation from the pose, exact for static objects) with
     IoU ≥ 0.2; otherwise IoU ≥ 0.3 with the previous box in the consecutive frame, or across any gap while the
     camera is stationary;
   * class: same class, or a switch inside the crack group (longitudinal / transverse / alligator) with a
     penalty; potholes, cracks and each asset class never mix.
4. **Lifecycle**: tentative → confirmed (≥ 2 frames) → lost when expected in view (projected inside the image,
   ≤ 25 m) but not detected (occlusion / miss; counted) → re-identified if matched again → finished as
   `exited_view` (passed behind / below the camera), `lost` (> 3 s without detection while moving) or
   `survey_end`. A static camera cannot lose a static object.
5. **Distinct neighbours**: one detection per track per frame; tracks updated in the same frame are cannot-linked
   for ever; relative gating keeps potholes 0.6–1.5 m apart separate even with 1–2 m GNSS error.
6. **Cross-track**: tracks of a class group that never co-occur and do not overlap in time are merged only if
   *certain* (same class, relative d² ≤ 4, ≤ 0.6 m, gap ≤ 10 s, no other track of the group within 2 m);
   pairs within 3 m (or class conflicts, or adjacent unlocated tracks) are written as `CrossTrackCandidate`
   (`pending_m10`) and the tracks get `spatial_verification = pending_m10`. Nothing uncertain is merged.
7. **Per-track summary**: score-weighted class distribution and consistency (< 0.7 → `inconsistent`);
   aggregated score = top-3 mean × (1 − 0.5^frames) × √hit-ratio (ranking score, not a probability); best
   evidence = argmax score × size × border-truncation × range (4–15 m preferred) × frame quality, with the reason
   recorded; preliminary fused position (inverse variance, floored at pose variance), chainage and side.
8. **Stable survey-level IDs**: `obs` = hash(survey, class group, earliest member detection id) — identical on
   re-runs with the same detections; changes only if the track's first detection changes.

## SYNTHETIC evaluation (10 seeds per scenario; not field accuracy)

Scenes: 600 m straight + 90° arc, 10 m/s, 2 frames/s, 8 s stop; 30 roadside assets, 30 potholes, 12 neighbour
pothole pairs 0.6–1.5 m apart, 20 cracks; detector recall 0.8, 10 % duplicate boxes, 15 % crack class confusion,
20 % low-score detections, 0.15 false positives / frame, 25 occlusion events (2–6 frames); correlated GNSS σ 1 m,
heading σ 1°. "Missed" = objects detected in ≥ 2 frames but never in a confirmed track.

| Scenario | Method | Continuity | Duplicate rate | Incorrect merges (rate) | Neighbour pairs merged | Missed |
|---|---|---|---|---|---|---|
| baseline | **M09** | **0.968** | **0.035** | 13 (1.3 %) | 7 / 120 | 7 / 677 |
| baseline | M09, absolute gating | 0.963 | 0.038 | 26 (2.6 %) | 16 / 120 | 10 / 677 |
| baseline | image IoU (ByteTrack-like, no motion compensation) | 0.312 | 1.134 | 2 | 0 | 657 / 677 |
| baseline | fusion prototype (greedy) | 0.765 | 0.211 | 90 (7.8 %) | 29 / 120 | 61 / 677 |
| 1 frame/s | M09 | 0.979 | 0.026 | 0 | 0 / 120 | 7 / 229 |
| GNSS σ 2 m | M09 | 0.925 | 0.075 | 20 (1.9 %) | 11 / 120 | 24 / 677 |
| detector recall 0.6 | M09 | 0.968 | 0.039 | 11 (1.2 %) | 6 / 120 | 6 / 464 |
| 30 % duplicate boxes | M09 | 0.945 | 0.067 | 8 (0.8 %) | 4 / 120 | 6 / 695 |
| 80 occlusion events | M09 | 0.967 | 0.040 | 7 (0.7 %) | 4 / 120 | 4 / 662 |

Duplicate boxes flagged: 85–91 % (no non-duplicates flagged in the baseline). Confirmed false tracks: 0–1 per 10
seeds. Cross-track candidates are deliberately generous (3 m): only 7–53 % link the same object — M10 must verify
them. Full table incl. all methods per scenario: `docs/benchmarks/m09_tracking_sim.json`.

## Tests (`tests/test_tracking.py`, 13)

One track per static object and view exit; neighbours kept apart and cannot-linked; relative vs absolute gating
on a neighbour; duplicate boxes; two-stage low-score association; class switches inside the crack group only;
occlusion → re-identification, loss after timeout; stationary camera across detector gaps; certain merge vs M10
candidate (isolation rule); confidence and best evidence; contract rules; simulation bounds; end-to-end survey
(two potholes 1 m apart stay two confirmed tracks, duplicates attached, originals unchanged, every detection
logged, IDs stable across re-runs, bad runs refused).

## Limitations

* Synthetic evaluation only; the simulated detector is idealised (box jitter, independent misses).
* No appearance cue (no ReID data); association relies on geometry, so neighbours closer than ~0.6 m or seen
  only once each can still be merged (≈ 6 % of neighbour pairs in simulation).
* Positions are preliminary; repeated passes over the same road are not linked here (M10).
* The fusion prototype (`margatlas fuse`) remains for comparison; M09 supersedes its association.
