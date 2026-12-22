# M24 — Evidence verification and conflict resolution

Code:
* `processing/src/margatlas/verification/`: `engine` (pure rules), `pipeline` (run directory), `evaluate` (baselines);
* contract `VerificationRecord` (`contracts/verification.py`);
* task `hazard_verification` (Evidence Verification Agent, after hazards);
* shared namespace `verification`;
* API `GET /surveys/{id}/verification[?hazard_id=]`;
* dashboard: an *Evidence verification* section in the hazard record panel, next to the existing engineer review.

Tests: `tests/test_verification.py` (unit cases, synthetic end-to-end scenario, API); dashboard
`tests/unit/verification.test.tsx`.

**Status: implemented. Tested on hand-made records and on SYNTHETIC surveys. No field reference data exists, so
there is no experimental (field) result.**

## Collaboration

The Computer Vision, Road Damage and Infrastructure Asset agents supply tracks and detections. Sensor Fusion supplies
motion events. Geospatial Intelligence supplies M10 positions. The Evidence Verification Agent classifies the
evidence per hazard, and the Uncertainty Assessment Agent reports the caution flags. They exchange their outputs
through the M23 shared context; the M23 workflow's verification step cites the M24 record of the same hazard.

## What is analysed (one assessment per factor, each with its reason)

| # | Factor | Supporting | Otherwise |
|---|---|---|---|
| 1 | Visual detection confidence | median model score ≥ 0.5 (screening value, not calibrated) | insufficient; missing without camera |
| 2 | Multi-frame consistency | ≥ 2 frames, track confirmed, one class | **conflicting** if frames disagree on the class; insufficient for single views |
| 3 | Repeated detections | several detections of one object | always **one** independent visual observation (correlated) |
| 4 | Geographic position and uncertainty | M10 camera-ray position, 95 % radius ≤ 10 m | missing if unresolved (unreliable range); insufficient for a large radius, poor GNSS flags or a vehicle-only position |
| 5 | Device and camera calibration | valid, with a verified scale | missing without calibration; insufficient with nominal intrinsics or an unverified scale (dimensions stay unavailable) |
| 6 | Motion-event correspondence | an IMU event at the hazard | **missing** if the wheels probably missed it (M12 traversal probability < 0.5: "the rider avoided it"); **conflicting** (weak) if a wheel probably crossed it and nothing was felt |
| 7 | Road geometry | the object lies inside the measured carriageway (+1 m) | conflicting if outside; missing without width |
| 8 | Historical observations | a confirmed or probable M17 match | insufficient for uncertain matches (not used); missing without an earlier survey |
| 9 | Independent human verification | an engineer confirmed or corrected it | sets only `engineer_status` |
| 0 | Evidence integrity | evidence files exist in the package, SHA-256 matches | **invalid** |

**Verdict (model side):**
* `invalid` → `rejected_invalid_evidence`;
* `vibration_only_unconfirmed` (IMU without a camera detection) → `escalated_for_review`. **Vibration alone never
  confirms a defect**, and the contract refuses such a record if it is marked accepted;
* `conflicting` → escalated;
* `supported` (1, 2 and 4 supporting, no conflict) → `accepted_as_candidate`, which still means only a candidate for
  engineer review;
* `insufficient` → escalated.

`engineer_status` comes only from ReviewEvents. The API adds the live status from the review log
(`engineer_status_live`) **beside** the verdict, never instead of it. An engineer's confirmation does not change the
model verdict (tested).

**Kept separate in every record:**
* detection confidence: the model score summary and the M12 fused belief, not an accuracy;
* location uncertainty: the M10 95 % radius, or the reason there is none;
* measurement uncertainty: null with a reason unless a dimension is measured (M08 width);
* engineering severity: M13 screening rules, labelled "not an engineering rating".

**Duplicates, conservatively:**
* two hazards of the same type and evidence class are merged only if each is the other's *single* candidate within
  the 95 % gate of their combined uncertainty (and at most 15 m apart);
* three or more mutually close hazards are listed as `possible_duplicates` and not merged;
* camera and IMU-only hazards are never merged with each other;
* the surviving record keeps the **larger** location uncertainty: the members share correlated pose error, so
  averaging would claim precision that does not exist.

## Results

### Experimental (field): not available

There is no labelled field reference data (independently surveyed ObjectReference positions). `field_evaluation`
returns `not_evaluated` with that reason. No field accuracy of the verification is claimed.

### Synthetic test (2026-12-22, `test_synthetic_scenario_avoided_pothole_and_speed_hump`)

The scenario: a synthetic 40 s video survey with test-double detections of two potholes, A and B.
* A synthetic IMU shock is placed exactly when the vehicle passes A.
* B gets no shock; its lateral offset makes a wheel crossing unlikely (M12 traversal probability 0.002).
* An extra IMU shock with no visual counterpart stands in for a speed hump (a true negative).

| Hazard (M12 evidence) | M24 verdict | Motion factor |
|---|---|---|
| A (camera + IMU agree) | supported → accepted as candidate | supporting |
| B (camera only) | supported → accepted as candidate | **missing** (avoided), not counted against it |
| Speed hump (IMU only) | vibration_only_unconfirmed → escalated | insufficient |

| Baseline (5 m match, potholes as targets) | Precision | Recall |
|---|---|---|
| Camera only | 1.00 | 1.00 |
| IMU only | 0.50 | 0.50 (finds A and the hump, misses the avoided B) |
| Multimodal verified (accepted candidates) | 1.00 | 1.00 |

**Limits of this test:**
* The test-double detections contain no false camera detections, so the scenario cannot show the camera-only
  baseline's weakness; real detector errors (M06 precision 0.58 on RDD2022) would.
* Thresholds (score 0.5, 95 % radius 10 m, carriageway margin 1 m, merge 15 m) are design choices, not values
  calibrated on field data.

## Limitations

* No field validation. No real detector output has been verified: the real model found nothing on the synthetic
  video (M21).
* The history factor needs the database (M17); in file-mode runs it is `missing`.
* The dashboard shows the verification for hazards only (defect and asset layers have no M24 record of their own).
