# M03 — Data ingestion, timestamp synchronisation and survey quality

Code: `processing/src/margatlas/ingest/` · contracts: `processing/src/margatlas/contracts/ingest.py`
(SyncEstimate, ClockModel, FrameAssociation, FrameQuality, SurveyQualityReport; JSON Schemas in `schemas/`).

## Commands

```bash
cd processing
uv run margatlas import <package_dir|package.zip> [--data-dir D]   # validate + store read-only
uv run margatlas validate <package_dir>                             # M01 validator (unchanged CLI)
uv run margatlas process <survey_id|package_dir> [--data-dir D] [--sample-interval 1.0] [--no-frames]
uv run margatlas verify-run <run_dir> <survey_id|package_dir>      # re-run, compare all output hashes
uv run python ../scripts/benchmark_m03.py --out ../docs/benchmarks/m03_benchmark.json
```

`D` defaults to `$MARGATLAS_DATA_DIR` or `~/margatlas-data`. Exit status 0 = success.

## Stages

1. **Import** (`importer.py`): directory or zip → staging → full validation (schema, SHA-256 of every file,
   CSV contracts, ffprobe) → `D/surveys/<survey_id>/` with files `0444` / dirs `0555` and an import record
   in `D/imports/`. Zip guard: path traversal, symlinks, duplicates, size and compression-ratio limits.
   Invalid or corrupted packages are rejected and nothing is stored. Re-importing the same manifest is a
   no-op; a different package with the same survey ID is rejected. (To delete an imported survey:
   `chmod -R u+w D/surveys/<id>` first.)
2. **Process** (`pipeline.py`) only runs on a package that validates with zero errors; validator warnings
   are carried into the quality report.
3. **Video metadata and PTS** (`video.py`): ffprobe stream/format metadata; every packet PTS converted to
   ns with exact rational arithmetic, sorted into presentation order. Missing or duplicate PTS → error.
4. **Video ↔ sensor synchronisation** (`timing.py`, see below) → `SyncEstimate` per segment and a
   `FramePTS` row for every encoded frame.
5. **GNSS clock model**: Theil–Sen fit of GNSS UTC vs monotonic time → offset, drift (ppm), residuals.
6. **Association** (`align.py`): for every encoded frame, GNSS position (interpolated only between good
   fixes ≤ 2.5 s apart; else nearest fix within 0.5 s; else unavailable with a reason) and IMU window
   statistics (± max(half frame interval, frame-time uncertainty), capped at 0.5 s).
7. **IMU uniform grid** (`imu_uniform.csv`): 100 Hz; gaps ≤ 50 ms linearly interpolated, longer gaps left
   empty and flagged `long_gap=1`. All GNSS/IMU gaps are listed in `sensor_gaps.json` (not interpolated).
8. **Frame extraction**: frames sampled every `--sample-interval` seconds of PTS, decoded sequentially with
   OpenCV (one frame in memory), saved as JPEG (unredacted — local only) with SHA-256.
9. **Image quality**: on a 640-px grey image — variance of Laplacian, **sharpness ratio** =
   var(Laplacian)/var(intensity) (contrast-normalised, so dark-but-sharp frames are not called blurred),
   mean luma, dark/bright fractions. Flags: `MOTION_BLUR` if ratio < 0.02 (and intensity σ ≥ 5),
   `LOW_LIGHT` if mean luma < 50 or > 60 % pixels < 40. **These thresholds are provisional, chosen on
   synthetic test patterns; they must be re-tuned on labelled road footage.**
10. **Survey quality** → `survey_quality.json`: grade `usable` / `limited` / `unusable` with every reason
    listed; a data-quality screen of the recording, not an engineering assessment of the road.
11. **Versioned output** (`runs.py`): `D/runs/<survey_id>/<run_id>/`, written to a temp dir then renamed.
    `run_id` = hash(module, version, manifest SHA-256, parameters); `run.json` (RunRecord) stores
    parameters, input and output hashes, environment, git revision. Outputs contain no wall-clock times,
    so `verify-run` can compare byte-for-byte. An existing run is never overwritten without `--force`.

## Synchronisation method and its limits

Model per segment: `t_mono = t0 + (1 + d) · pts`.

* **With camera anchors** (Camera2 `SENSOR_TIMESTAMP`, recorded by the M02 app): every candidate first-frame
  anchor within the manifest's stated uncertainty window is scored by the number of encoded frames that
  would land in an anchor gap (> half a frame interval from any anchor). Anchors are a superset of encoded
  frames, so only *camera-level* gaps discriminate; frames bordering PTS gaps are always scored. Drift is
  fitted with Theil–Sen (≤ 1000 points; memory O(n²)) after matching, then re-matched with the drift model.
  * `anchor_verified`: exactly one offset explains all frames.
  * `anchor_ambiguous`: several whole-frame offsets fit equally (regular streams with no camera drops); the
    offset nearest the recording-start prior is chosen and the uncertainty spans all candidates.
  Uncertainty = max(p95 residual, 1 ms) + ambiguity span (+ half an interval if ambiguous)
  + half the median exposure + rolling-shutter skew. A disagreement with the manifest larger than its stated
  uncertainty is recorded in `SyncEstimate.notes` and `manifest_disagreement_ns`.
* **Without usable anchors**: `event_only` with the manifest mapping and its stated uncertainty (or the
  start event with 1 s); **no anchors and no mapping**: `unknown` → no frame times, no association.
* `camera_timestamp_source: unknown` adds `FRAME_CLOCK_UNVERIFIED`.
* Not modelled: per-row rolling-shutter timing, variable encoder latency within a segment, B-frame
  decode-order effects (PTS are sorted), clock steps.

## Measured results (2026-12-18)

Tests (`uv run pytest`): **30 M03 tests pass** (13 unit, 17 integration; full suite 109 passed).
Scenario with known truth (synthetic, 30 s, 320×180, 30 fps; 4 camera drops, 2 encoder drops, manifest
t0 wrong by −90 ms, 40 ppm drift, blur and dark windows, 6 s GNSS dropout): offset error < 1 ms
(0.06 ms in a manual run), drift within ±3 ppm of 40 (40.27 measured), −90 ms manifest disagreement
reported, frames in the GNSS dropout unavailable (not interpolated), blur and low-light fractions 0.2 each
as injected, raw package tree hash unchanged, `verify-run` byte-identical.

Emulator recording from M02 (simulated camera, labelled synthetic): `anchor_ambiguous` ±76 ms,
68 % of frames positioned (6 s clip, 1 Hz GNSS), grade `limited`.

Benchmark (`docs/benchmarks/m03_benchmark.json`; laptop described in ENVIRONMENT.md, CPU only, desktop
apps running; synthetic test-pattern video, which decodes faster than real road footage):

| Case | Encoded frames | Package | Process wall | × real time | Peak RSS |
|---|---|---|---|---|---|
| 1280×720, 30 fps, 120 s | 3 582 | 48 MB | 3.8 s | 31× | 222 MB |
| 1920×1080, 30 fps, 300 s | 8 982 | 244 MB | 10.7 s | 28× | 282 MB |

Two defects were found by the benchmark and fixed: Theil–Sen on all matched points used ~570 MB (O(n²));
the scoring subsample could miss gap-adjacent frames and report a verified stream as ambiguous.

Not yet measured: any real phone recording (none exists), real-footage decode speed, blur/low-light
threshold accuracy against labels.
