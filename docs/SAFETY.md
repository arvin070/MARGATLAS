# M25 — Road safety and maintenance intelligence (two-wheeler riders and pedestrians)

Code:
* `processing/src/margatlas/safety/` (`engine`: categories, configurable priorities, recommendations, history;
  `service`: loads the records the user may read);
* API `GET /surveys/{id}/safety`;
* CoWorker tools in `coworker/safety_tools.py`, with English and Tamil answers in `coworker/answer.py` and routing in
  `coworker/interpret.py`;
* dashboard page *Road safety* (`frontend/src/components/Safety.tsx`).

Tests: `tests/test_safety.py`; dashboard `tests/unit/safety.test.tsx` and an integration test.

**Status: implemented and tested on SYNTHETIC surveys only. The outputs are infrastructure hazard indicators for
inspection screening.** They are separate from, and not, an official road-safety rating (e.g. iRAP star ratings), a
pavement condition index (PCI / IRI), a crash probability or an approved repair. Every recommendation is pending
engineer approval.

## Coordination

* Road Condition Analysis (M11 / M12 records, via M13 assessments);
* Historical Monitoring (M17 comparison with the previous visible survey of the same road);
* Maintenance Planning (M13 severity and rules; M25 inspection categories);
* the existing AI Government CoWorker (new read-only tools over the same report);
* the M24 verification records (shared context) for measurement reliability.

## Hazard categories: observed evidence only

| Category | Evidence in MARGATLAS | Two-wheeler | Pedestrian |
|---|---|---|---|
| Potholes and cracks | M06 detections / M11 vibration candidates (labelled "vibration candidate, not visually confirmed") | yes | — |
| Edge failures | M13 edge-failure candidates (M08 edges) | yes | yes |
| Narrow carriageways | M08 / M12 narrow sections | yes | yes |
| Damaged shoulders | M13 shoulder deficiencies | yes | yes |
| Poor surface condition | M11 rough-surface segments | yes | — |
| Hazard concentrations near crossings, schools and bus stops | context layer (only where location data with a source and licence exists) | yes | yes |
| **Waterlogging, roadside drainage, road signs, obstructed pedestrian infrastructure** | **no validated evidence source** | — | — |

The last row is reported as **not assessed**, with the reason. Nothing is inferred from a non-detection: a sign or
footpath that was not detected is not declared missing.

## Configurable, explainable inspection priority

The score is the **exact sum of named contributions**: defect category, M13 severity, reliable dimensions (measured
with uncertainty), concentration (other hazards within 50 m), vulnerable-road-user exposure (school / bus stop /
crossing within 100 m, with the source and distance of the place; category relevance to two-wheelers and
pedestrians), history (persistent / possibly persistent / new), measurement reliability (M24 verdict) and human
verification (engineer confirmed).
* A record rejected by an engineer is excluded.
* **Unconfirmed vibration candidates** (audit finding F4, fixed 2026-12-22; configuration 1.1.0). A pothole candidate
  felt by the IMU but not seen by the camera carries a named negative factor, `unconfirmed_evidence`. That covers an
  M24 `vibration_only_unconfirmed` verdict, or a `*_imu` type with no verification. The factor removes
  `1 − unconfirmed_vibration_weight` (default 0.5) of its category and severity weight. With the defaults that is
  −20 for a high-severity pothole candidate, which moves it out of P2. An engineer's confirmation removes the
  discount; a weight of 1 turns it off. The dashboard and the CoWorker show the factor with its minus sign.
* Weights and level thresholds are set in a JSON file (`PriorityConfig`; `MARGATLAS_SAFETY_CONFIG` for the API). The
  report carries the configuration version and digest.
* The defaults are design choices, **not calibrated on crash or field data**.

## Maintenance recommendation categories (never approvals)

| Category | Generated when |
|---|---|
| Surface repair inspection | potholes / cracks / poor surface |
| Shoulder restoration inspection | damaged shoulders, edge failures |
| Carriageway width verification | narrow carriageway records |
| Pedestrian infrastructure review | a hazard within 100 m of a school, bus stop or crossing (context data) |
| Speed management engineering review | ≥ 3 hazards near one such place: a review by an engineer; no speed or crash claim |
| Drainage inspection, signage inspection | **never generated** (no validated evidence source), with the reason |

Each item lists the assessment, hazard and context ids it rests on. Status: `pending_engineer_review` or
`not_generated`.

## History

Hazards are labelled new, persistent (confirmed / probable match) or possibly persistent (uncertain or ambiguous
match, kept as such), or first observed (the earlier survey did not cover them). Earlier hazards that did not recur
are **potentially resolved — site verification required** (a missing detection is never proof of repair). There are
no deterioration forecasts: with two surveys there is no longitudinal basis for one.

## CoWorker upgrades

| Question | Tool |
|---|---|
| Which road segments require urgent inspection? | `urgent_inspection` (M20) |
| Where are potential hazards for two-wheeler riders? | `two_wheeler_hazards` |
| Which locations require pedestrian infrastructure review? | `pedestrian_review_locations` |
| Why was this road assigned a high inspection priority? | `explain_priority` (factor contributions) |
| What has changed since the previous survey? | `changes_since_previous` |
| Generate an evidence-backed maintenance inspection report. | `maintenance_inspection_report` (draft) |

* Every answer cites actual assessment, hazard, context and survey ids. Every number passes the M20 grounding check.
* The tools filter by the surveys the user may read. When information is unavailable (no earlier survey, no context
  data, a survey the user may not read) the CoWorker abstains and says why.
* **Crash and safety claims are refused**, in English and Tamil: crash probabilities or risks, "is this road safe",
  safety scores or star ratings, and statements about accidents or deaths.
* **Tamil:** questions in Tamil script are recognised by keyword rules for the six questions. The answer headings,
  labels and disclaimers are in Tamil, while category names and record fields stay in English. **The Tamil wording was
  written by the development assistant and has not been reviewed by a native-speaker engineer**; it must be reviewed
  before any official use.
* The local LLM interpreter (Qwen3, M20) sees the new tools automatically; its accuracy on these new questions has
  **not been evaluated**.

## Verified (2026-12-22, synthetic data)

* `tests/test_safety.py`, 7 passed:
  * the score equals the sum of its factors, and the weights are configurable;
  * rejected records are excluded and engineer confirmation is a factor;
  * not-assessed categories are reported, and drainage / signage are never generated;
  * pedestrian and speed reviews appear only with nearby context data;
  * history labels keep their match class;
  * the API report: every cited record exists; the outsider gets 404;
  * the CoWorker routes all 12 questions (6 English, 6 Tamil) to the intended tool with cited, grounded answers and
    Tamil headings;
  * 4 safety / crash questions are refused; it abstains without an earlier survey or access; it asks which survey
    when none is given.
* The M20 CoWorker tests (31) still pass, including the designed evaluation.
* On the two synthetic surveys of the M20 fixture, the report gave:
  * 4 screening items (P2), 2 of them within 40–50 m of the synthetic school;
  * history: 2 persistent (probable match), 2 new, 2 potentially resolved;
  * surface repair (3), shoulder restoration (1) and pedestrian infrastructure review (2) inspections;
  * drainage, signage, width verification and speed review not generated.

## Limitations

* No field data, and no authorised school / bus-stop / crossing data. The context points in the tests are synthetic.
* There is no crossing detector. Crossings must come from the context layer (kind `crossing` added to
  `/context/features`).
* The priority weights are uncalibrated design choices.
* Tamil coverage is keyword-based and the Tamil text has not been reviewed.
