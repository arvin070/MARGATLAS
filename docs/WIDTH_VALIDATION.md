# M08 field validation protocol — carriageway width

Purpose: measure M08 width accuracy (MAE, RMSE, bias, coverage, behaviour under different camera orientations)
against **independently measured** carriageway widths. No figure in this repository is a field result yet; the
provisional research target (MAE ≤ 0.30 m) is a target, not an achieved result.

## Safety and permissions (before anything else)

* Written permission from the road owner / traffic police for measurements on the carriageway; follow their
  traffic-management conditions (cones, a look-out person, hi-visibility clothing, daylight, low-traffic hours).
* Never stand on a live carriageway to measure: measure only when the lane is closed or traffic is controlled; a
  laser distance meter or total station from the verge is preferred where possible.
* The capture vehicle follows the MARGATLAS capture rules (mounted phone, hands-free, started and stopped while
  stationary, normal driving).

## Sites and cross-sections

* ≥ 20 cross-sections in total (the report refuses to judge the target with fewer), ideally ≥ 40 over ≥ 8 sites,
  spread over: two-lane roads with edge lines, roads without markings, paved shoulders, unpaved shoulders, narrow
  sections (< 5.5 m), straight and curved alignments, flat and graded sections.
* Mark each cross-section with paint or cones at both edges; photograph it; record the centre with GNSS
  (`position_sigma_m` = the receiver's stated accuracy; RTK preferred — matching uses a 3 m radius).
* Choose the edge definition per cross-section and record it: `carriageway_edge_line_outer` (outer edge of the
  edge line) or `paved_surface_edge` (edge of the paved surface, roads without edge lines).

## Measurement

* Measure perpendicular to the road axis, edge to edge, with a steel tape (σ 0.01 m), laser distance meter
  (0.005 m), total station (0.01 m), RTK GNSS (0.03 m) or measuring wheel (0.05 m).
* Take at least two readings per cross-section (the importer refuses readings that differ by more than 0.20 m).
* The person measuring must not see M08 output for that site (`independent_of_capture = true`). Record a role or
  initials, never a full name.

## Capture runs

* Drive each site in normal traffic with the calibrated mount (M05) and record IMU; repeat with different mount
  pitches (e.g. −8°, −12°, −16°) and, where relevant, a two-wheeler mount: each configuration is a separate width
  run, and the report breaks errors down by run, camera pitch and roll.
* Process: `margatlas ingest` → `align` → `calibrate orient` → `width run` for each survey.

## Import and validate

```bash
cd processing
uv run margatlas width reference-template refs.csv          # fill in (delete the EXAMPLE row)
uv run margatlas width import-references refs.csv --out refs.jsonl
uv run margatlas width validate --runs <width run dirs...> --references refs.jsonl --out <report dir> \
    [--exclude-sites <sites used for tuning>]
```

`import-references` is all-or-nothing: every invalid row is listed and nothing is written. `validate` writes
`validation_report.json` (per-reference and per-measurement MAE / RMSE / bias / median / p90 / max, site-level
cluster-bootstrap 95 % CI, coverage = references with a valid estimate / references traversed, uncertainty
calibration, breakdown by camera pitch, |roll| and run, and the provisional-target status),
`validation_references.csv` and `validation_matches.csv`.

## Rules against leakage and over-claiming

* Sites used to choose or tune any M08 parameter must be excluded (`--exclude-sites`) or the report is not an
  independent validation.
* The target status is `insufficient_references` below 20 references; `met_on_this_validation_set` only when the
  95 % CI upper bound of MAE is within the target; it applies only to the roads, devices and mounts measured.
* Synthetic references or synthetic surveys mark the whole report as "NOT a field validation".
