# M04 — Road alignment (travelled path), length and chainage

Code: `processing/src/margatlas/alignment/` · contracts: `contracts/alignment.py` (AlignedGnssSample,
AlignmentSummary) and `RoadSegment.geometry_kind`.

**Travelled path ≠ road centreline.** Everything produced here is the vehicle's smoothed GNSS trajectory
(`geometry_kind: "travelled_path"`). It includes lane position, overtaking manoeuvres and turning paths,
and is not an independently surveyed centreline. An authorised reference centreline can only be *compared*
(optional, below).

## Command

```bash
cd processing
uv run margatlas process <survey_id>                   # M03 first (required input)
uv run margatlas align <survey_id> [--ingest-run RUN] [--segment-length 100] \
    [--reference ref.geojson --reference-meta ref_meta.json] [--force]
uv run margatlas verify-alignment <run_dir> <survey_id> # re-run and compare (ignores created_utc)
uv run python ../scripts/evaluate_m04.py --seeds 20 --out ../docs/benchmarks/m04_length_eval.json
```

The M03 run of the same package is required (found automatically when there is exactly one; its manifest
hash must match). Outputs: `runs/<survey_id>/<run_id>/` with `aligned_gnss.csv`, `tracks.geojson`,
`segments.geojson`, `road_segments.jsonl`, `alignment_summary.json`, `run.json`.

## Method

1. **Sample validation** — every raw fix keeps a status: `ok` or `rejected:` mock · no_accuracy ·
   low_accuracy (h_acc > 25 m) · duplicate_time · outside_recording (> 2 s outside start/stop) · spike ·
   gate. Raw lat/lon are copied unchanged into `aligned_gnss.csv` and `tracks.geojson` (raw and filtered tracks).
2. **Accuracy weighting** — Android `h_acc` is a 68 % radius; per-axis σ = h_acc / 1.515.
3. **Outlier rejection** — (a) isolated spikes: implied speed to both neighbours > 45 m/s (minus accuracy
   radii) while the neighbours agree; (b) Kalman innovation gate, χ²(2 dof) > 13.8 (p = 0.999), σ floor 2 m.
4. **Stationary drift** — stationary when Doppler speed ≤ 0.5 m/s *and* the IMU agrees (accel-magnitude
   σ ≤ 0.35 m/s², mean gyro ≤ 0.08 rad/s over ±1 s; IMU can veto a false GNSS "zero speed"). Runs ≥ 2.5 s are
   stops: zero-velocity updates in the filter, collapsed to one path vertex; raw drift radius/path reported.
5. **Smoothing** — constant-velocity Kalman filter + Rauch–Tung–Striebel smoother in the local UTM frame with
   Doppler velocity (along-track σ = speed accuracy, cross-track σ = speed × bearing accuracy). Process noise
   q = 1 m²/s³ is a tuning value. Smoothed covariance gives per-fix position σ.
6. **Heading** — from smoothed velocity, converted to a **true** (geodesic) azimuth (meridian convergence
   corrected); null below 1 m/s, with linearised σ.
7. **Alignment** — polyline of smoothed positions (stops collapsed), split into parts at GNSS gaps > 10 s.
8. **Geodesic distance** — WGS84 ellipsoid, Karney's algorithm (`pyproj.Geod`); UTM planar length reported
   for comparison.
9. **Cumulative length** — raw (every valid raw fix), filtered (outliers removed), smoothed (primary).
10. **Segmentation** — fixed 100 m chainage intervals cut along each part (Shapely `substring` in UTM, lengths
    re-measured geodesically) → `RoadSegment` records with evidence (GNSS window + file SHA-256).
11. **Chainage** — 0 at the first path vertex; continues across a gap using the straight chord, which is a
    **lower bound**: the gap is emitted as a RoadSegment with `length_m: null` and a reason, and every later
    segment carries `EXTRAPOLATED`. Chainage σ = √(σ_pos(start)² + σ_pos(point)²) — endpoint uncertainty only;
    path-shape error is excluded and was measured separately (below).
12. **Spatial quality** — grade usable / limited / unusable with reasons: rejected fraction, gaps, median
    position σ, IMU availability, stop drift, and the M03 grade.
13. **Optional reference comparison** — user-supplied GeoJSON/GPKG read with GeoPandas plus mandatory metadata
    (`source`, `licence`, `authorised: true`, `verified`, `date`); no map data is downloaded. Smoothed vertices
    are projected onto the merged reference line (Shapely): matched fraction within 15 m, offset median/p95,
    reference length between the projected ends, and the difference. Status `matched_verified_reference` only if
    the metadata says `verified: true`; otherwise `matched_unverified_reference`. Comparison only; nothing is snapped.

Dependencies (licences checked on PyPI 2026-12-18): pyproj 3.8.0 (MIT; PROJ 9.8.1), shapely 2.2.0
(BSD-3; GEOS 3.14.1), geopandas 1.2.1 (BSD-3), pyogrio 0.13.0 (MIT; GDAL 3.12.4), pandas 3.1.2 (BSD-3).

## Measured length errors (SYNTHETIC simulation — not field accuracy)

`scripts/evaluate_m04.py`, 20 seeds per scenario, 1 Hz fixes, per-axis error = Gauss–Markov
(σ 1.5 m, τ 30 s) + white (1.0 m) unless stated (urban: 5 m + 3 m). Signed error = estimate/truth − 1 (%).

| Scenario | True m | Raw mean | Filtered mean | Smoothed mean | Smoothed mean abs | p95 abs | max abs |
|---|---|---|---|---|---|---|---|
| straight_1km_open_sky | 1000 | +1.22 | +1.22 | +0.10 | 0.18 | 0.48 | 0.55 |
| straight_1km_urban_noise | 1000 | +10.73 | +10.73 | +0.14 | 0.46 | 1.02 | 1.19 |
| arc_r200_120deg | 419 | +1.05 | +1.05 | +0.17 | 0.31 | 0.58 | 0.96 |
| s_curve_r60_8mps | 188 | +1.39 | +1.39 | +1.19 | 1.19 | 2.13 | 2.25 |
| stop_and_go_800m | 800 | +49.56 | +49.19 | +0.51 | 0.53 | 1.05 | 1.12 |
| outliers_6x80m | 1000 | +82.17 | +1.11 | +0.10 | 0.18 | 0.51 | 0.53 |
| dropout_30s_2km | 2000 | +0.90 | +0.90 | +0.03 | 0.09 | 0.19 | 0.19 |
| dropout_30s_on_arc_r150 | 471 | -10.66 | -10.89 | -10.44 | 10.44 | 11.87 | 11.93 |

Observations: raw length is inflated by noise (+1 %), much more in urban noise (+11 %), by stationary drift
(+50 % with 3.5 min of stops) and by outliers (+82 %). Smoothing removes most of this. Two weaknesses are
measured, not hidden: a tight 60 m-radius S-curve at 8 m/s keeps a +1.2 % bias (max 2.25 %), and a 30 s
dropout on a 150 m-radius curve gives **−10.4 %** because the gap chord is a lower bound. That case is
flagged (`GNSS_GAP`, `EXTRAPOLATED`, null gap length), not corrected.

**The provisional 2 % length target is not claimed.** These numbers come from a simulator whose error model
is an assumption; real smartphone GNSS (multipath, urban canyons, antenna placement on a two-wheeler) has
not been measured. A field check needs a surveyed reference length (e.g. a measured route or authorised
centreline) and real recordings.

## Tests

`tests/test_alignment.py` (15): WGS84 reference distances (meridian arc 0–1° = 110 574.3886 m; equatorial
1° = 111 319.4908 m), UTM zone and round trip, validation reasons, outlier rejection, too few fixes,
stationary drift (300 s: raw > 300 m → smoothed < 2 m), stop-and-go and IMU stationarity, IMU veto of a false
GNSS zero speed, noisy straight (< 1 %) and heading, curved roads (arc < 2 %, S-curve < 3 %), GNSS gap
handling and segment lengths, short gap bridged, pipeline outputs vs contracts, `[lon, lat]` order, raw data
unchanged, reproducibility, missing/foreign M03 run refused, reference matching (authorised/unauthorised/far).
