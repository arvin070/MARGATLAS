# Pilot survey protocol (safe, authorised, with independent reference measurements)

Status: **written, not yet carried out.** No pilot survey has been run. This protocol defines how the field evidence
that M18 reports as missing is to be collected. It is not a substitute for the road authority's own safety and
permit procedures, which take precedence.

## 1. Authorisation and safety (before any fieldwork)

* **Written permission** from the road-owning authority (e.g. the municipal corporation or highways division) for
  the route, dates and times. Inform the local traffic police where the authority requires it. Carry copies.
* **Institutional approval** for data collection involving incidental images of people. Agree data retention and
  sharing with the authority in writing.
* **Driver and operator are different people.** The driver only drives, obeys all traffic rules and speed limits,
  and is never asked to slow down or stop for the survey. A passenger operates the phone. The phone is never handled
  by the driver.
* The mount is fitted while parked: windshield or dashboard mount, not blocking the driver's view (follow local rules
  on windshield attachments). Two-wheeler surveys only with a pillion operator, a handlebar mount and helmets.
* **Reference measurements on foot** (tape, wheel, GNSS) only on footpaths or shoulders, or at sites closed or
  coned off by the authority. High-visibility vests, a lookout facing traffic, daylight only, never in live lanes.
  Skip any site that cannot be measured safely and record the skip.
* Abort conditions: rain or poor visibility, any unsafe stop, phone overheating, any instruction from police or the
  authority. Aborts are recorded, not hidden.

## 2. Sites and sample size

* 3–5 routes of 1–3 km each covering urban arterial, residential and peri-urban roads, with and without footpaths,
  including at least one two-wheeler-heavy route. Choose them **before** looking at any model output.
* Width: at least **20 cross-sections** per route at marked stations (paint dots or chainage markers), spread along
  the route, including narrow sections. Defects: every visible defect within the carriageway on at least 500 m per
  route. Assets: every streetlight, signboard and kerb ramp on the same stretches.
* Repeat runs: each route 3 times on the same day (consistency), and once more 4–8 weeks later for M17 history.

## 3. Independent reference measurements

| Quantity | Reference method | Template | Requirement |
|---|---|---|---|
| Carriageway width | steel tape or measuring wheel, 2–3 readings per cross-section, edge definition recorded | `templates/width_reference_template.csv` | instrument σ ≤ 0.05 m; measured by someone who has not seen MARGATLAS output |
| Object positions | RTK GNSS or total station on the object (pole base, sign post, pothole centre); otherwise taped offsets from a surveyed control point | `templates/object_reference_template.csv` | position σ ≤ 0.5 m (validators refuse larger) |
| Route length | chainage markers, a surveyed centreline, or measuring wheel along the edge | run log + `--field` config | reference uncertainty stated |
| Defects | photos plus on-site check; two independent annotators per frame, a third adjudicates; depth and length measured on site where safe | `templates/pilot_defect_annotation_template.csv` | annotators blind to model output |
| Assets | inventory walk with photos; working state of lights only from a night visit, never inferred | object template | — |
| Battery, storage, offline | phone readings at start and end; airplane mode during the run for the offline test | `templates/pilot_run_log_template.csv` | — |

References are collected within ±7 days of the survey run, by people who did not operate the survey, and are
imported with the existing validators (`margatlas width import-references`, `margatlas locate import-references`); rows marked
EXAMPLE are refused.

## 4. Processing and analysis plan (fixed before the data are seen)

1. Upload the packages, register the calibrations and process them with the pinned commit. Record the commit.
2. Run `margatlas evaluate --out <dir> --field field.json` (config format in docs/EVALUATION.md). Width and
   geolocation use the M08 / M10 validators, which report coverage, bootstrap confidence intervals and the 95 %
   radius coverage.
3. A target counts as **met** only if the 95 % confidence interval lies within it on field data from at least two
   routes. Report every route, including failures. No post-hoc exclusion without a written reason in the report.
4. Detection: precision / recall / F1 / AP per class against the adjudicated annotations (evaluation.metrics). Report
   inter-annotator agreement.

## 5. Privacy

* Imagery stays on the encrypted laptop or server; no cloud upload. Evidence is served redacted (M18). Only
  administrators can open originals, and every access is audited.
* No publication of frames showing people or plates, even redacted, without a manual check.
* Delete raw video after the retention period agreed with the authority. Keep derived records and redacted evidence.

## 6. What the pilot cannot show

A pilot measures **measurement accuracy** on a few routes. It cannot show that MARGATLAS reduces crashes or
casualties: that needs a longitudinal study over years with comparison sites. No such claim is made.
