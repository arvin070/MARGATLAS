"""M13 tests: severity rules, severity vs measurement vs detection confidence kept separate, vulnerable road users,
priority arithmetic, every recommendation rule, contracts (no automatic approval, no crash probability), rules
document generated from the code, and an end-to-end run with engineer review events."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from margatlas.assessment.engine import Asset, EdgeBin, Segment, assess
from margatlas.assessment.rules import HazardIn, measurement_confidence, rules_markdown, severity, worst
from margatlas.contracts.common import derived_id

RUN = "run_" + "0" * 26


def H(i, typ="pothole", ch=100.0, **kw):
    return HazardIn(
        derived_id("hzd", RUN, i), typ, ch, detection_confidence=0.8, source_ids=[derived_id("hzd", RUN, i)], **kw
    )


def test_severity_rules():
    lv = lambda h, c=1: worst([i["level"] for i in severity(h, c)[0]])  # noqa: E731
    assert (
        lv(H(1, est_width_m=0.2)) == "low"
        and lv(H(1, est_width_m=0.45)) == "moderate"
        and lv(H(1, est_width_m=0.8)) == "high"
    )
    assert lv(H(1)) == "not_assessable"  # no size, no impact: never guessed
    assert lv(H(1, imu_peak=7.0, mount="good")) == "high" and lv(H(1, imu_peak=7.0, mount="poor")) == "not_assessable"
    assert lv(H(1, est_width_m=0.2), c=3) == "moderate"  # cluster
    assert lv(H(1, "alligator_crack")) == "moderate" and lv(H(1, "transverse_crack")) == "low"
    assert (
        lv(H(1, "narrow_road_section", min_width_m=3.4)) == "high"
        and lv(H(1, "narrow_road_section", min_width_m=4.5)) == "moderate"
    )
    assert (
        lv(H(1, "local_road_constriction", min_width_m=5.0, reference_width_m=7.0, narrow_kind="local_constriction"))
        == "high"
    )
    assert lv(H(1, "rough_surface", vib_index=5.5)) == "high"


def test_severity_measurement_and_detection_confidence_are_separate():
    a = H(1, est_width_m=0.8, range_m=10, imu_peak=7, mount="good")
    b = H(2, est_width_m=0.8, range_m=25, imu_peak=7, mount="poor")
    sa = worst([i["level"] for i in severity(a, 1)[0]])
    sb = worst([i["level"] for i in severity(b, 1)[0]])
    assert sa == sb == "high"
    assert measurement_confidence(a)[0] > measurement_confidence(b)[0]
    out, _, _ = assess(
        [a, b],
        [],
        [Segment(derived_id("rseg", RUN, 0), 0, 1000)],
        [],
        lambda c: 10.0,
        motion_covered=True,
        camera_available=True,
    )
    assert {o["severity"] for o in out} == {"high"} and len({o["mconf"] for o in out}) == 2
    assert all(o["hazard"].detection_confidence == 0.8 for o in out)


def test_vulnerable_road_users():
    seg = [Segment(derived_id("rseg", RUN, 0), 0, 1000, min_width_m=4.5)]
    left = H(1, lateral=1.6, road_width_m=6.0, est_width_m=0.4)  # within 1.5 m of the left edge
    mid = H(2, ch=400, lateral=0.0, road_width_m=6.0, p_hit=0.1, est_width_m=0.4)
    stop = Asset(derived_id("loc", RUN, 9), "bus_stop", 120.0)
    out, _, _ = assess([left, mid], [stop], seg, [], lambda c: 8.0, motion_covered=True, camera_available=True)
    o = {x["hazard"].id: x for x in out}
    assert o[left.id]["vru"]["two_wheeler"].startswith("high") and o[mid.id]["vru"]["two_wheeler"].startswith(
        "moderate"
    )
    assert o[left.id]["vru"]["pedestrian"].startswith("high") and o[mid.id]["vru"]["pedestrian"].startswith("moderate")


def test_priority_arithmetic_and_levels():
    out, _, _ = assess(
        [H(1, est_width_m=0.8, range_m=10, lateral=2.0, road_width_m=6.0)],
        [],
        [Segment(derived_id("rseg", RUN, 0), 0, 1000)],
        [],
        lambda c: 8.0,
        motion_covered=False,
        camera_available=True,
    )
    o = out[0]
    assert abs(sum(f["contribution"] for f in o["factors"]) - o["score"]) < 1e-6
    assert o["level"] in ("P1", "P2") and all(f["rule_id"] == "P-SCORE" for f in o["factors"])


def test_every_recommendation_rule():
    S = derived_id("rseg", RUN, 0)
    seg = [Segment(S, 0, 2000, min_width_m=4.5, paved_shoulder_seen=False)]
    hz = [H(i, ch=100 + 20 * i, est_width_m=0.5) for i in range(3)]  # pothole cluster
    hz += [
        H(10, "narrow_road_section", ch=800, min_width_m=3.5),
        H(11, "speed_breaker_candidate", ch=1200, imu_peak=7),
        H(12, "speed_breaker_candidate", ch=1400, imu_peak=4),
    ]
    edges = [EdgeBin(500, 520, 10, 7, [derived_id("wid", RUN, 5)])]
    assets = [Asset(derived_id("loc", RUN, 20), "bus_stop", 1500.0), Asset(derived_id("loc", RUN, 21), "drain", 150.0)]
    out, recs, segc = assess(hz, assets, seg, edges, lambda c: 13.0, motion_covered=True, camera_available=True)
    kinds = {r["intervention"]: r for r in recs}
    assert set(kinds) == {
        "surface_repair_inspection", "drainage_inspection", "road_edge_restoration", "shoulder_improvement",
        "signboard_inspection", "pedestrian_infrastructure_review", "visibility_improvement_assessment",
        "professional_speed_management_review",
    }  # fmt: skip
    assert "1 drain/culvert" in kinds["drainage_inspection"]["rationale"]
    assert "no speed limit" in kinds["professional_speed_management_review"]["rationale"]
    assert all(r["targets"] and r["evidence"] for r in recs)
    pk = next(i for i in segc[0]["indicators"] if i["name"] == "potholes_per_km")
    assert pk["value"] == 1.5 and segc[0]["band"] == "good"  # 3 potholes in 2 km


def test_contracts_forbid_automatic_approval_and_inconsistent_severity():
    from margatlas.contracts.assessment import HazardAssessment, InterventionRecommendation

    prov = {
        "data_status": "synthetic",
        "producer_module": "m",
        "producer_version": "0",
        "created_utc": "2026-12-20T00:00:00Z",
    }
    rec = dict(
        recommendation_id=derived_id("irec", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        intervention="surface_repair_inspection",
        rule_id="R-SURFACE",
        rationale="three potholes in 100 m",
        target_ids=[derived_id("hza", RUN, 1)],
        evidence_record_ids=[derived_id("hzd", RUN, 1)],
        inspection_priority_level="P2",
        provenance=prov,
    )
    r = InterventionRecommendation(**rec)
    assert r.approval_status == "pending_engineer_review" and any("engineer" in c for c in r.constraints)
    with pytest.raises(ValidationError):
        InterventionRecommendation(**(rec | {"approval_status": "approved"}))
    with pytest.raises(ValidationError):
        InterventionRecommendation(**(rec | {"intervention": "set_speed_limit_40"}))
    ind = {"name": "w", "value": 0.8, "unit": "m", "level": "high", "rule_id": "S-POT-SIZE", "rationale": "x"}
    ha = dict(
        hazard_assessment_id=derived_id("hza", RUN, 1), survey_id=derived_id("svy", RUN, 1), subject_id=derived_id("hzd", RUN, 1), subject_kind="hazard_record",
        hazard_type="pothole", category="surface_defect", position=None, severity_level="high", severity_indicators=[ind], measurement_confidence=0.5,
        measurement_confidence_rationale="x", verification_status="pending_verification", vulnerable_road_users={"two_wheeler": "high"},
        inspection_priority_score=40.0, inspection_priority_level="P3", inspection_priority_factors=[{"factor": "severity", "contribution": 40.0}],
        rules_applied=["S-POT-SIZE"], provenance=prov, quality_flags=["SYNTHETIC_INPUT"],
        evidence=[{"evidence_id": derived_id("evd", RUN, 1), "kind": "record", "survey_id": derived_id("svy", RUN, 1), "record_id": derived_id("hzd", RUN, 1)}],
    )  # fmt: skip
    HazardAssessment(**ha)
    for bad in (
        {"severity_level": "low"},
        {"inspection_priority_score": 50.0},
        {"subject_id": derived_id("wid", RUN, 1)},
    ):
        with pytest.raises(ValidationError):
            HazardAssessment(**(ha | bad))
    assert not any("crash" in k or "probab" in k for k in HazardAssessment.model_fields)


def test_rules_document_matches_code():
    doc = Path(__file__).resolve().parents[2] / "docs" / "ASSESSMENT_RULES.md"
    assert doc.read_text().strip() == rules_markdown().strip(), (
        "run: margatlas assess rules ../docs/ASSESSMENT_RULES.md"
    )


def test_pipeline_end_to_end_with_engineer_reviews(tmp_path):
    from margatlas.alignment.pipeline import align_survey
    from margatlas.assessment.pipeline import assess_survey
    from margatlas.contracts.assessment import HazardAssessment
    from margatlas.contracts.derived import HazardRecord, ReviewEvent
    from margatlas.contracts.records import validate_jsonl
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.package.synthetic import generate
    from margatlas.package.validate import sha256_file

    pkg = generate(tmp_path / "pkg", seed=7, duration_s=60)
    runs = tmp_path / "runs"
    ing = process_survey(pkg, runs, ProcessParams())
    ali = align_survey(pkg, runs, ingest_run=ing)
    sid = json.loads((pkg / "manifest.json").read_text())["survey_id"]
    hrun = runs / sid / "run_HZD0000000000000000000000000"
    hrun.mkdir(parents=True)
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    prov = {
        "data_status": "synthetic",
        "producer_module": "processing.hazards",
        "producer_version": "0",
        "created_utc": now,
    }

    def hr(i, typ, ch, conf):
        hid = derived_id("hzd", RUN, i)
        return HazardRecord(
            hazard_id=hid, survey_id=sid, hazard_type=typ, position=None, chainage_m=ch, review_priority_score=30.0, review_priority_level="P3",
            priority_factors=[{"factor": "detection_confidence", "value": conf, "weight": 30, "contribution": 30.0, "rationale": "x"}],
            source_record_ids=[derived_id("mev", RUN, i)], provenance=prov, quality_flags=["SYNTHETIC_INPUT"],
            evidence=[{"evidence_id": derived_id("evd", RUN, i), "kind": "record", "survey_id": sid, "record_id": derived_id("mev", RUN, i)}],
            detection_confidence=conf, evidence_status="imu_only", modalities_available=["imu"], modalities_used=["imu"], position_status="unresolved",
        )  # fmt: skip

    hz = [
        hr(1, "pothole_candidate_imu", 50.0, 0.7),
        hr(2, "pothole_candidate_imu", 70.0, 0.6),
        hr(3, "pothole_candidate_imu", 90.0, 0.65),
        hr(4, "rough_surface", 200.0, 0.6),
    ]
    (hrun / "hazard_records.jsonl").write_text("".join(h.model_dump_json() + "\n" for h in hz))
    (hrun / "run.json").write_text(
        json.dumps(
            {
                "run_id": "run_HZD0000000000000000000000000",
                "module": "processing.hazards",
                "inputs": {"manifest.json": sha256_file(pkg / "manifest.json"), "alignment_run": ali.name},
            }
        )
    )
    revs = [
        ReviewEvent(
            review_event_id=derived_id("rev", RUN, 1),
            target_id=hz[3].hazard_id,
            target_contract="margatlas.HazardRecord",
            reviewer_id="eng-01",
            reviewer_role="engineer",
            action="reject",
            previous_status="unreviewed",
            new_status="rejected",
            reviewed_utc=now,
        ),
        ReviewEvent(
            review_event_id=derived_id("rev", RUN, 2),
            target_id=hz[0].hazard_id,
            target_contract="margatlas.HazardRecord",
            reviewer_id="eng-01",
            reviewer_role="engineer",
            action="confirm",
            previous_status="unreviewed",
            new_status="confirmed",
            reviewed_utc=now,
        ),
    ]
    (tmp_path / "rev.jsonl").write_text("".join(r.model_dump_json() + "\n" for r in revs))
    out = assess_survey(pkg, hrun, runs, review_events=tmp_path / "rev.jsonl")
    for f in ("hazard_assessments.jsonl", "recommendations.jsonl", "segment_conditions.jsonl"):
        assert validate_jsonl(out / f).valid, f
    ha = [HazardAssessment.model_validate_json(x) for x in (out / "hazard_assessments.jsonl").read_text().splitlines()]
    assert len(ha) == 3 and hz[3].hazard_id not in {a.subject_id for a in ha}  # rejected by the engineer
    ver = {a.subject_id: a.verification_status for a in ha}
    assert ver[hz[0].hazard_id] == "engineer_confirmed" and ver[hz[1].hazard_id] == "pending_verification"
    s = json.loads((out / "assessment_summary.json").read_text())
    assert (
        s["recommendations"].get("surface_repair_inspection") == 1
        and s["recommendations"].get("drainage_inspection") == 1
    )
    assert json.loads((out / "rules.json").read_text())[0]["id"] == "S-POT-SIZE"
    with pytest.raises(FileExistsError):
        assess_survey(pkg, hrun, runs, review_events=tmp_path / "rev.jsonl")
