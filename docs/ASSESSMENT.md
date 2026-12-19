# M13 — Road safety hazard assessment and preventive intervention recommendations

Code: `processing/src/margatlas/assessment/` · contracts: `HazardAssessment` (`hza`), `SegmentCondition` (`sgc`),
`InterventionRecommendation` (`irec`) · decision rules: [ASSESSMENT_RULES.md](ASSESSMENT_RULES.md) (generated
from the code; a test fails if they differ).

**Status: implemented and tested on synthetic inputs. Rules and thresholds are provisional screening rules for
ordering engineer inspections. No crash probabilities, certified safety scores or official speed limits are
produced. Nothing is approved automatically: every recommendation is `pending_engineer_review`; qualified
engineers retain final approval (ReviewEvents).**

## Command

```bash
cd processing
uv run margatlas assess run <survey_id> --hazards-run <M12 run> [--device-cal <M05 device>] [--reviews reviews.jsonl]
uv run margatlas assess rules ../docs/ASSESSMENT_RULES.md
```

Inputs: the M12 hazards run and, through its provenance, the M04 alignment (road segments, speed), M10 object
locations (assets: bus stops, crossings, footpaths, streetlights, signboards, drains, culverts...), M09 tracks and
detections (best-evidence box for pothole size), M11 motion events (impact, mount quality, vibration index) and
M08 width run (width profile, narrow sections, shoulder status, edge irregularity). Engineer ReviewEvents:
rejected hazards are excluded, confirmed ones are marked `engineer_confirmed`, everything else stays
`pending_verification`.

Outputs: `hazard_assessments.jsonl`, `segment_conditions.jsonl`, `recommendations.jsonl`, `rules.json` (the exact
rule table used), `assessment_summary.json`.

## What is assessed

1. **Defect severity indicators** — pothole size (box width × range / focal length), felt impact (M11 peak,
   mount-dependent), clustering, crack type, roughness index, hump harshness, carriageway width; severity = worst
   assessable indicator; `not_assessable` when nothing was measured (never guessed).
2. **Hazard category** — surface defect, roughness, traffic-calming feature, geometric constraint, road-edge
   failure, shoulder deficiency, drainage / waterlogging, pedestrian infrastructure, signage / visibility.
3. **Road narrowing** — M08 narrow sections (IRC lane-width classes) and local constrictions.
4. **Damaged shoulder** — segments with a carriageway < 5.5 m and no paved shoulder detected, or edge failures.
5. **Road-edge failure** — 20 m bins where ≥ 40 % of M08 cross-sections were rejected for irregular /
   discontinuous edges (candidate only; occlusions look the same; measurement confidence 0.3).
6. **Waterlogging indicators** — pothole clusters (≥ 3 in 100 m) with the drains / culverts observed; water itself
   is not observed.
7. **Visible pedestrian infrastructure** — bus stops / crossings / footpaths / streetlights near hazards and
   narrow roads.
8. **Segment condition indicators** — potholes / km, cracks / km, rough length share, minimum width, data coverage
   → good / fair / poor / not assessable (screening, not a certified pavement condition index).
9. **Inspection priority** — additive, documented factors (severity, two-wheeler and pedestrian relevance,
   detection confidence, extent, measurement confidence) → P1–P4; an ordering for inspections, not a risk.
10. **Evidence-linked recommendations** — surface repair inspection, road-edge restoration, shoulder
    improvement, drainage inspection, signboard inspection, pedestrian infrastructure review, visibility
    improvement assessment, professional speed-management review; each with its rule id, rationale, targets and
    evidence record ids.

Severity, measurement confidence and detection confidence are three separate fields on every assessment.
Vulnerable road users: two-wheeler relevance is high for hazards in the left 1.5 m of the carriageway (Indian
traffic keeps left; two-wheelers ride there), in the wheel path, or for narrow sections and broken edges;
pedestrian relevance is high within 50 m of bus stops or crossings.

## Tests (`tests/test_assessment.py`, 8)

Severity bands for every rule (and "not assessable" without measurements); severity / measurement / detection
confidence independence; vulnerable-road-user rules; priority arithmetic; every recommendation rule fires on a
constructed scenario with evidence; contracts reject automatic approval, invented intervention types and
inconsistent severity; the rules document equals the code; end-to-end run with engineer reviews (a rejected
hazard is excluded, a confirmed one is marked verified).

## Limitations

No field validation of any threshold; no depth measurement of potholes; edge failures and shoulders are inferred
from geometry statistics, not detected directly; sign content and lamp operation are not assessed; pedestrian
assets depend on M07 detectors, which are not validated yet.
