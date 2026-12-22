"""M24 evidence verification and conflict resolution. Unit cases on hand-made records (each named case of the
brief), conservative duplicate removal, and a SYNTHETIC end-to-end scenario (test-double detections of two potholes,
an IMU shock when one is driven over, an IMU-only "speed hump") with the camera-only / IMU-only / multimodal
baselines. No field reference data exists, so the field evaluation reports that it was not run."""

from __future__ import annotations

import csv
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from margatlas.verification.engine import Inputs, verify
from margatlas.verification.evaluate import evaluate_baselines, field_evaluation

NOW = datetime(2026, 12, 22, tzinfo=UTC)
SID = "svy_" + "S" * 26


def hid(c: str) -> str:
    return "hzd_" + c * 26


def _hz(c="A", **kw) -> dict:
    h = {"hazard_id": hid(c), "hazard_type": "pothole", "source_record_ids": ["loc_1", "obs_1"], "chainage_m": 100.0,
         "evidence_status": "camera_only", "modalities_available": ["camera", "imu"], "modalities_used": ["camera"],
         "expected_traversal_probability": 0.1, "detection_confidence": 0.8, "position_status": "object_position",
         "position": {"type": "Point", "coordinates": [80.0, 13.0]},
         "position_uncertainty": {"value": 2.0, "unit": "m", "kind": "std_dev", "confidence_level": 0.68,
                                  "method": "x"}, "evidence": []}  # fmt: skip
    return h | kw


def _inputs(**kw) -> Inputs:
    dets = {f"det_{i}": {"detection_id": f"det_{i}", "score": 0.8, "frame_index": i, "class_label": "pothole",
                         "quality_flags": ["MODEL_UNVALIDATED"], "evidence": []} for i in range(6)}  # fmt: skip
    base = dict(
        survey_id=SID, data_status="synthetic", detections=dets,
        tracks={"obs_1": {"object_track_id": "obs_1", "detection_ids": list(dets), "track_state": "confirmed",
                          "class_label": "pothole", "duplicate_detection_ids": ["det_5"]}},
        locations={"loc_1": {"object_location_id": "loc_1", "object_track_id": "obs_1", "status": "resolved",
                             "radius_95_m": 4.0, "observations_used": 6, "lateral_offset_m": 1.0,
                             "quality_flags": []}},
        calibration={"device": "valid", "mount": "valid"},
    )  # fmt: skip
    return Inputs(**(base | kw))


def _one(h, x) -> dict:
    r = verify([h], x, NOW)[0]
    return r.model_dump() | {"cls": {e.factor: e.classification for e in r.evidence}}


# ================================================================ the named cases
def test_visible_pothole_without_vibration_because_it_was_avoided():
    r = _one(_hz(expected_traversal_probability=0.05), _inputs())
    assert r["cls"]["motion_correspondence"] == "missing" and r["prediction_status"] == "supported"
    assert r["decision"] == "accepted_as_candidate" and r["engineer_status"] == "unreviewed"


def test_no_vibration_although_a_wheel_crossed_is_a_conflict():
    r = _one(_hz(expected_traversal_probability=0.9), _inputs())
    assert r["cls"]["motion_correspondence"] == "conflicting" and r["decision"] == "escalated_for_review"


def test_vibration_alone_never_confirms_a_pothole():
    h = _hz("B", source_record_ids=["mev_1"], evidence_status="imu_only", modalities_used=["imu"],
            position_status="vehicle_position")  # fmt: skip
    x = _inputs(motion={"mev_1": {"motion_event_id": "mev_1"}})
    r = _one(h, x)
    assert r["prediction_status"] == "vibration_only_unconfirmed" and r["decision"] == "escalated_for_review"
    assert r["cls"]["detection_confidence"] == "missing" and r["cls"]["location"] == "insufficient"
    from margatlas.contracts.verification import VerificationRecord

    with pytest.raises(ValidationError, match="can be accepted as candidates|vibration alone"):
        VerificationRecord.model_validate(verify([h], x, NOW)[0].model_dump() | {
            "decision": "accepted_as_candidate"})  # fmt: skip


def test_multiple_frames_count_as_one_independent_observation():
    r = _one(_hz(), _inputs())
    assert r["cls"]["multi_frame_consistency"] == "supporting"
    assert r["independent_observations"] == {"camera": 1, "imu": 0, "geometry": 0, "history": 0}
    rep = next(e for e in r["evidence"] if e["factor"] == "repeated_detections")
    assert "ONE independent" in rep["explanation"] and rep["counts_as_independent"] is False


def test_conflicting_damage_classifications():
    x = _inputs()
    x.detections["det_2"]["class_label"] = "alligator_crack"
    r = _one(_hz(), x)
    assert r["cls"]["multi_frame_consistency"] == "conflicting" and r["prediction_status"] == "conflicting"
    assert r["decision"] == "escalated_for_review"


def test_unreliable_distance_and_poor_gnss_keep_the_location_unusable():
    x = _inputs()
    x.locations["loc_1"] |= {"status": "unresolved", "radius_95_m": None, "unresolved_reason": "range beyond 25 m"}
    r = _one(_hz(), x)
    assert r["cls"]["location"] == "missing" and r["location_uncertainty"] is None or r["cls"]["location"] == "missing"
    assert r["decision"] == "escalated_for_review"
    x2 = _inputs()
    x2.locations["loc_1"]["radius_95_m"] = 18.0
    assert _one(_hz(), x2)["cls"]["location"] == "insufficient"
    x3 = _inputs()
    x3.locations["loc_1"]["quality_flags"] = ["GNSS_LOW_ACCURACY"]
    r3 = _one(_hz(), x3)
    assert r3["cls"]["location"] == "insufficient" and "poor GNSS" in next(
        e["explanation"] for e in r3["evidence"] if e["factor"] == "location"
    )


def test_missing_camera_calibration_and_unverified_scale():
    r = _one(_hz(), _inputs(calibration={"device": "missing", "mount": "missing"}))
    assert r["cls"]["calibration"] == "missing"
    x = _inputs()
    for d in x.detections.values():
        d["quality_flags"] = ["SCALE_UNVERIFIED"]
    r2 = _one(_hz(), x)
    assert r2["cls"]["calibration"] == "insufficient" and r2["measurement_uncertainty"] is None
    assert r2["measurement_unavailable_reason"]  # unsupported measurements stay unavailable


def test_uncertain_historical_matches_are_not_used():
    h = _hz()
    r = _one(h, _inputs(history={h["hazard_id"]: {"match_class": "uncertain", "reference_record_id": "hzd_old"}},
                        history_available=True))  # fmt: skip
    assert r["cls"]["history"] == "insufficient" and r["independent_observations"]["history"] == 0
    r2 = _one(h, _inputs(history={h["hazard_id"]: {"match_class": "confirmed", "reference_record_id": "hzd_old"}},
                         history_available=True))  # fmt: skip
    assert r2["cls"]["history"] == "supporting" and r2["independent_observations"]["history"] == 1


def test_engineer_review_is_kept_separate_from_the_model_verdict():
    h = _hz(expected_traversal_probability=0.9)  # model side: conflicting
    rv = [{"review_event_id": "rev_1", "target_id": h["hazard_id"], "action": "confirm", "new_status": "confirmed",
           "reviewed_utc": "2026-12-22T10:00:00Z"}]  # fmt: skip
    r = _one(h, _inputs(reviews=rv))
    assert r["engineer_status"] == "confirmed" and r["engineer_review_ids"] == ["rev_1"]
    assert r["prediction_status"] == "conflicting" and r["decision"] == "escalated_for_review"  # unchanged by humans


def test_invalid_evidence_rejects_and_outside_carriageway_conflicts():
    x = _inputs(evidence_check=lambda e: "video/seg_000.mp4: SHA-256 mismatch")
    x.detections["det_0"]["evidence"] = [{"path": "video/seg_000.mp4"}]
    r = _one(_hz(), x)
    assert r["prediction_status"] == "invalid" and r["decision"] == "rejected_invalid_evidence"
    x2 = _inputs(width_profile=[{"chainage_m": 100.0, "width_m": 5.0}])
    x2.locations["loc_1"]["lateral_offset_m"] = 6.0
    r2 = _one(_hz(), x2)
    assert r2["cls"]["road_geometry"] == "conflicting" and r2["decision"] == "escalated_for_review"


def test_detection_confidence_location_and_severity_are_separate():
    x = _inputs(assessments_by_subject={hid("A"): {"severity_level": "moderate", "inspection_priority_level": "P2"}})
    r = _one(_hz(), x)
    assert (
        r["detection_confidence"]["model_score_median"] == 0.8 and r["detection_confidence"]["fused_belief_m12"] == 0.8
    )
    assert r["location_uncertainty"]["radius_95_m"] == 4.0
    assert (
        r["engineering_severity"]["severity_level"] == "moderate"
        and "not an engineering" in r["engineering_severity"]["basis"]
    )


# ================================================================ conservative duplicates
def test_conservative_duplicate_removal_and_uncertainty():
    a = _hz("A")
    b = _hz("B", position={"type": "Point", "coordinates": [80.00001, 13.0]})  # ~1 m apart
    far = _hz("C", position={"type": "Point", "coordinates": [80.01, 13.0]})
    recs = {r.hazard_id: r for r in verify([a, b, far], _inputs(), NOW)}
    dup = [r for r in recs.values() if r.duplicate_of]
    assert len(dup) == 1 and dup[0].duplicate_of in (a["hazard_id"], b["hazard_id"])
    assert recs[far["hazard_id"]].duplicate_of is None
    c = _hz("D", position={"type": "Point", "coordinates": [80.000005, 13.000005]})  # three mutually close: ambiguous
    recs3 = verify([a, b, c], _inputs(), NOW)
    assert all(r.duplicate_of is None and len(r.possible_duplicates) == 2 for r in recs3)
    imu = _hz("E", evidence_status="imu_only")  # different evidence class: never merged
    assert all(r.duplicate_of is None for r in verify([a, imu], _inputs(), NOW))


# ================================================================ end-to-end SYNTHETIC scenario + baselines
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_synthetic_scenario_avoided_pothole_and_speed_hump(tmp_path):
    from pyproj import Transformer

    from margatlas.agents import AgentContext, default_registry
    from margatlas.agents.adapters import default_tools
    from margatlas.agents.orchestrator import orchestrate
    from margatlas.package.synthetic import generate
    from test_agents import _calibrations, _fake_detect, _synthetic_detections, _test_model

    kw = dict(seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360), video_fps=10)
    p0 = generate(tmp_path / "p0", **kw)
    info: dict = {}
    rows = _synthetic_detections(p0, tmp_path, info)
    poses = info["poses"]
    t0 = int(next(csv.DictReader(open(p0 / "imu.csv")))["t_mono_ns"])
    tg = info["targets"]["A"]
    ta = (poses.t[int(np.argmin(np.hypot(poses.e - tg[0], poses.n - tg[1])))] - t0) / 1e9
    th = ta + 8.0
    pkg = generate(tmp_path / "p1", **kw, road_impulses=((ta, 9.0), (th, 9.0)))  # A driven over; a speed hump
    dev, mount = _calibrations(tmp_path)
    tools = default_tools()
    tools.replace("detect_damage", _fake_detect(rows))
    reg = default_registry(tools)
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "runs", device_cal=dev, mount_cal=mount,
                       damage_model_dir=_test_model(tmp_path))  # fmt: skip
    _plan, res = orchestrate(ctx, reg)
    assert {r.task: r.state.value for r in res.tasks}["hazard_verification"] == "REVIEW_REQUIRED"
    hz = [json.loads(x) for x in (ctx.artefacts["hazards_run"] / "hazard_records.jsonl").read_text().splitlines()]
    vr = [
        json.loads(x)
        for x in (ctx.artefacts["verification_run"] / "verification_records.jsonl").read_text().splitlines()
    ]
    by = {v["hazard_id"]: v for v in vr}
    status = {h.get("evidence_status"): by[h["hazard_id"]] for h in hz}
    assert status["multimodal_agreement"]["decision"] == "accepted_as_candidate"  # A: seen and felt
    avoided = status["camera_only"]  # B: seen, wheels missed it
    assert avoided["decision"] == "accepted_as_candidate"
    assert {e["factor"]: e["classification"] for e in avoided["evidence"]}["motion_correspondence"] == "missing"
    assert status["imu_only"]["prediction_status"] == "vibration_only_unconfirmed"  # the hump is never confirmed
    assert all(v["engineer_status"] == "unreviewed" for v in vr)

    tr = Transformer.from_crs(poses.epsg, 4326, always_xy=True)
    truth = [{"id": k, "class_label": "pothole", **dict(zip(("lon", "lat"), tr.transform(*v), strict=True))}
             for k, v in info["targets"].items()]  # fmt: skip
    hump = poses.at(t0 + int(th * 1e9))
    truth.append({"id": "hump", "class_label": "speed_hump", **dict(zip(("lon", "lat"), tr.transform(hump["e"], hump["n"]), strict=True))})  # fmt: skip
    ev = evaluate_baselines(hz, vr, truth, evidence="synthetic")
    b = ev["baselines"]
    assert ev["evidence"] == "synthetic"
    assert b["imu_only"]["precision"] == 0.5 and b["imu_only"]["recall"] == 0.5  # finds A and the hump, misses B
    assert b["multimodal_verified"]["precision"] == 1.0 and b["multimodal_verified"]["recall"] == 1.0
    assert b["camera_only"]["recall"] == 1.0

    assert (
        field_evaluation(ctx.artefacts["verification_run"], ctx.artefacts["hazards_run"], None)["status"]
        == "not_evaluated"
    )
    Path(tmp_path / "ev.json").write_text(json.dumps(ev))


# ================================================================ backend + human review (existing review endpoint)
pytest.importorskip("fastapi")
from test_backend import PW, env, pg, upload  # noqa: E402,F401


def test_api_serves_verification_and_keeps_engineer_review_separate(env, tmp_path):  # noqa: F811
    import hashlib

    from margatlas.backend.jobs import work_once
    from margatlas.package.synthetic import generate
    from test_orchestration import _zip

    c, h = env["c"], env["h"]
    data = _zip(generate(tmp_path / "pkg", seed=11, duration_s=90, road_impulses=((25.0, 9.0), (52.0, 11.0))))
    sid = upload(env, "sur", data, hashlib.sha256(data).hexdigest()).json()["survey_id"]
    c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "m24"}, json={})
    assert work_once(env["S"], 600) == "succeeded"
    recs = c.get(f"/surveys/{sid}/verification", headers=h["view"]).json()["records"]
    assert recs and all(
        r["prediction_status"] == "vibration_only_unconfirmed" for r in recs
    )  # IMU only: never confirmed
    hz = recs[0]["hazard_id"]
    r = c.post("/reviews", headers=h["eng"], json={"target_layer": "hazards", "target_id": hz, "action": "confirm",
                                                    "expected_status": "unreviewed", "comment": "seen on site"})  # fmt: skip
    assert r.status_code == 201, r.text
    after = c.get(f"/surveys/{sid}/verification", headers=h["view"], params={"hazard_id": hz}).json()["records"][0]
    assert after["engineer_status_live"] == "confirmed"
    assert after["prediction_status"] == "vibration_only_unconfirmed" and after["decision"] == "escalated_for_review"
    assert (
        c.get(f"/surveys/{sid}/verification", headers=h["view"], params={"hazard_id": "hzd_" + "Z" * 26}).status_code
        == 404
    )
