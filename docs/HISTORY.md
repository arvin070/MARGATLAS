# M17 — Historical road survey intelligence

Code: `processing/src/margatlas/history/` (`align`, `match`, `compare`) · migration `0002_history`
(`history_decisions`, `maintenance_interventions`, both append-only) · API `/history/*` · dashboard *Survey history*.

**Status: implemented and tested on designed synthetic repeated surveys and on two synthetic packages of the same
road processed by the real pipeline. No repeated field survey exists, so no matching accuracy has been measured.
Nothing here forecasts deterioration.**

**Precondition (core MVP functional):** checked before starting. A run of the backend pipeline with every stage
enabled found a defect: an empty detection run failed the whole job. The defect was fixed (commit `efa2cca`) and
the full chain then ran on synthetic data. The MVP is functional on synthetic data only and is not field-validated
(see STATUS).

## Repeated survey alignment (`align.py`)

Comparisons always run **forwards in time**. The earlier survey (by capture time, or by upload time when capture times
are equal) is the reference, and its road segments define the chainage. The later survey's path is sampled every 5 m
and projected onto the reference (local UTM). This gives:

* overlap fraction and the overlapping reference chainage range;
* direction (same / opposite);
* a linear chainage map `ref = a + b·own`, with its residual;
* the lateral offset, and `registration_sigma_m` = 1.4826 × MAD of the lateral offsets (floor 0.5 m). This measures how
  well the two GNSS tracks agree and is added to every match.

The status is `aligned` (≥ 80 % of samples within 15 m), `partial` (≥ 20 %) or `not_comparable` (nothing is matched).

## Conservative matching (`match.py`)

Candidates must share a category family: crack types form one family, potholes another, assets match only the exact
class, and hazards group by kind (pothole, rough, speed breaker, narrow …). For each candidate pair:
`z = d / sqrt(σa² + σb² + σ_reg²)`, with 5 m assumed when a σ is missing (the reasons list says so). The gate is
`z ≤ 3.5`. Pairs are assigned one to one (Hungarian). Engineer-rejected records and engineer-rejected pairs are never
matched; an engineer-confirmed pair takes priority.

| Class | Rule |
|---|---|
| confirmed | engineer confirmed the match, **or** same class, z ≤ 2.4477 (95 % region), unambiguous, both records engineer-verified, both with evidence |
| probable | same family, z ≤ 2.4477, unambiguous |
| uncertain | inside the gate but ambiguous (a competitor within Δz < 1), outside the 95 % region, or located by chainage only |

A record that had a candidate in the gate but was not assigned is `ambiguous_no_unique_match`. It is never labelled
new, missing or repaired.

## What the statuses mean (`compare.py`)

| Layer | Status | Meaning |
|---|---|---|
| defects | persistent / possibly_persistent | confirmed-or-probable / uncertain match |
| | new | later survey only, **and** the earlier survey passed there with damage detection |
| | first_observed_no_prior_coverage | later survey only; the earlier survey could not have seen it |
| | **potentially_repaired** | earlier survey only; the later survey passed within 15 m **with damage detection** and did not detect it. **Never "repaired"**: the note says a missing detection is not proof and site verification is required. A recorded intervention nearby is mentioned but does not upgrade the status |
| | repair_confirmed_by_engineer / repair_not_confirmed_by_engineer | only through an engineer decision (`POST /history/decisions`) |
| | not_redetected_outside_coverage / not_redetected_no_detection_run | cannot be judged |
| assets | present_in_both, possibly_same, newly_observed, not_redetected (absence never inferred), … | |
| hazards | recurring, possibly_recurring, new_location, not_recurring, … | |

**Width variation:** median widths per 25 m of reference chainage, with the uncertainty of the median
(1.2533·median σ/√n). The result is `wider` / `narrower` only when |Δ| > 2·σΔ, and `insufficient_data` when either
side has fewer than 3 accepted samples.

**Road condition change:** M13 bands per reference segment, before and after (improved / worsened / unchanged /
not_comparable), with hazard counts. These are screening bands, not certified indices.

**Recurring hazard locations** (`road_history`): hazards are matched between every pair of the surveys, using the
earliest survey's chainage. Connected groups seen in ≥ 2 surveys are reported, classed by their weakest link.

**Maintenance intervention history:** recommendation decisions (approved / rejected / returned), interventions
recorded by engineers (`POST /history/interventions`: chainage range on any survey, type, date, notes; no future
dates; append-only) and engineer repair decisions, mapped to the reference chainage and listed by date.

**No predictive deterioration claims.** Every result carries the note that no rate or forecast is computed, because
that needs validated longitudinal field data.

## API

`GET /history/candidates?survey_id` (surveys of the same road, with alignment status) ·
`GET /history/compare?reference&compared` · `GET /history/road?reference&surveys=a,b` ·
`POST /history/decisions` (engineer/admin: match_confirm, match_reject, repair_confirmed, repair_not_confirmed;
repairs for defects only; record ids checked against their surveys) · `GET|POST /history/interventions`.
Every decision and intervention is audited.

## Dashboard

*Survey history* page:
* comparison picker (aligned and partial surveys of the same road);
* chronology and alignment sentence;
* map with both surveys and match links coloured by class;
* per-layer tables (earlier / later / match / status), with engineer buttons: confirm match, not the same, repair seen
  on site, not repaired. A repair decision asks for a site note;
* width comparison chart and table;
* condition before/after strip;
* recurring hazard table;
* maintenance timeline, plus a form to record an intervention.

## Tests

| Where | What |
|---|---|
| `processing/tests/test_history.py` (14) | alignment (same / opposite direction, other road, partial, no segments), confirmed / probable / uncertain, ambiguous leftovers, potentially repaired with note, new vs first observed, engineer repair and match decisions, rejected records excluded, category families, chainage-only matches stay uncertain, not-comparable surveys, assets never inferred absent, significant-only width changes, condition change, recurring hazards across 3 surveys, timeline order, intervention noted without upgrading the status, chronological order |
| `processing/tests/test_backend.py` (2) | repeat synthetic survey processed by the worker; candidates, comparison, decisions (roles, validation, persistence), interventions (validation, persistence), road history, audit, append-only tables |
| `frontend/tests/unit/history.test.ts` (4) | labels never say repaired without an engineer, ordering, pairing |
| `frontend/tests/integration` (1) | chronology, recurring hazards, roles, intervention and match confirmation through the live API |

Executed in the browser against a two-survey synthetic stack: comparison page, hazards table, recurring locations,
condition strip, recording an intervention.

## Limitations

* Synthetic data only. The synthetic repeat survey has the same capture time as the first, so their order comes
  from upload time (the page says so).
* Defect and asset history needs camera detections in both surveys; the seeded synthetic surveys have none, so
  those tables show empty states. They are covered by the designed unit tests and the database tests.
* The width comparison treats bins as independent and does not model the correlation of neighbouring samples.
* Coverage means "the later path passed within 15 m with the detection stage run". Frame quality at that exact spot
  (blur, darkness) is not checked, which is one more reason potentially-repaired defects need site verification.
