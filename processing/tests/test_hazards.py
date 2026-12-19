"""M12 tests: traversal probability, passage delay, association, absence-of-vibration handling, conflicts, missing
sensors, adaptive weights, IMU-only hazards, contract, SYNTHETIC ablation bounds, and an end-to-end survey
(M03 -> M04 -> M09 -> M10 + M11 -> M12) with mode baselines and the reference ablation."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pytest
from pydantic import ValidationError

from margatlas.contracts.common import derived_id
from margatlas.hazards.fusion import CamObj, FusionParams, ImuEvt, Passage, fuse, p_hit

NS = 1_000_000_000
RUN = "run_" + "0" * 26


def passage():
    t = (np.arange(0, 200, 1.0) * NS).astype(np.int64)
    return Passage(t, 10.0 * np.arange(200.0), np.full(200, 10.0), (0, int(199 * NS)))


def cam(lat=0.75, score=0.8, frames=3, ch=500.0, cls="pothole", q=1.0):
    return CamObj("c1", cls, score, frames, ch, 1.0, lat, 0.3, int(48.5 * NS), q)


def imu(t=50.0, ch=500.5, typ="pothole_like_impact", mount="good", score=0.9):
    return ImuEvt("i1", typ, score, int(t * NS), ch, 1.0, 10.0, mount)


def test_traversal_probability():
    p = FusionParams()
    assert p_hit(0.75, 0.2, p) > 0.9 and p_hit(-0.75, 0.2, p) > 0.9
    assert p_hit(0.0, 0.1, p) < 0.05 and p_hit(2.0, 0.2, p) < 0.01
    assert p_hit(None, 0.3, p) is None


def test_passage_time_and_delay():
    t, v = passage().time_at(500.0, after_ns=int(48.5 * NS))
    assert t == 50 * NS and v == 10.0
    h = fuse([cam()], [], passage())[0]
    assert h["passage_delay_s"] == pytest.approx(1.5)


def test_multimodal_agreement_raises_confidence():
    cam_only = fuse([cam()], [], passage(), FusionParams(use_imu=False))[0]
    both = fuse([cam()], [imu()], passage())[0]
    assert both["status"] == "multimodal_agreement" and both["confidence"] > cam_only["confidence"]
    assert "imu" in both["components"] and both["modalities_used"] == ["camera", "imu"]
    late = fuse([cam()], [imu(t=58.0)], passage())  # same chainage but far from the passage time
    assert late[0]["status"] != "multimodal_agreement"


def test_absence_of_vibration_never_invalidates_camera_evidence():
    base = fuse([cam()], [], passage(), FusionParams(use_imu=False))[0]["confidence"]
    other = imu(t=150.0, ch=1500.0)  # motion data exist, but nothing at this pothole
    on_track = fuse([cam(lat=0.75)], [other], passage())[0]
    avoided = fuse([cam(lat=0.0)], [other], passage())[0]
    assert avoided["confidence"] == pytest.approx(base, abs=1e-4)  # wheels straddled it: uninformative
    assert base > on_track["confidence"] >= 0.5 and "mild" in " ".join(on_track["explanation"])
    assert on_track["components"]["imu_absence"] >= np.log(0.5) - 1e-9
    strict = fuse([cam(lat=0.0)], [other], passage(), FusionParams(absence_lr_override=0.1))[0]
    assert strict["confidence"] < 0.5  # the ablation that wrongly lets absence invalidate


def test_conflict_reports_both_hypotheses():
    hz = fuse([cam()], [imu(typ="speed_breaker_like")], passage())
    st = {h["status"] for h in hz}
    assert st == {"conflicting"} and {h["hazard_type"] for h in hz} == {"pothole", "speed_breaker_candidate"}
    assert all(h["conflicts"] for h in hz)


def test_missing_sensors_and_imu_only():
    no_motion = fuse([cam()], [], Passage(passage().t, passage().ch, passage().speed, None))[0]
    assert "uninformative" in no_motion["explanation"][-1] and no_motion["status"] == "camera_only"
    only = fuse([], [imu()], passage())
    assert only[0]["status"] == "imu_only" and only[0]["hazard_type"] == "pothole_candidate_imu"
    assert fuse([cam()], [imu()], passage(), FusionParams(use_camera=False))[0]["status"] == "imu_only"


def test_adaptive_weights_follow_mount_quality():
    good = fuse([cam()], [imu(mount="good")], passage())[0]["components"]["imu"]
    poor = fuse([cam()], [imu(mount="poor")], passage())[0]["components"]["imu"]
    flat = fuse([cam()], [imu(mount="poor")], passage(), FusionParams(adaptive_weights=False))[0]["components"]["imu"]
    assert poor < good and flat == pytest.approx(good)


def test_hazard_record_m12_fields():
    from margatlas.contracts.derived import HazardRecord

    base = dict(
        hazard_id=derived_id("hzd", RUN, 1), survey_id=derived_id("svy", RUN, 1), hazard_type="pothole", position=None, chainage_m=10.0,
        review_priority_score=10.0, review_priority_level="P4",
        priority_factors=[{"factor": "x", "value": 1, "weight": 10, "contribution": 10.0, "rationale": "r"}],
        source_record_ids=[derived_id("loc", RUN, 1)],
        provenance={"data_status": "synthetic", "producer_module": "m", "producer_version": "0", "created_utc": "2026-12-20T00:00:00Z"},
        quality_flags=["SYNTHETIC_INPUT"], evidence=[{"evidence_id": derived_id("evd", RUN, 1), "kind": "record", "survey_id": derived_id("svy", RUN, 1), "record_id": derived_id("loc", RUN, 1)}],
        detection_confidence=0.7, evidence_status="camera_only", modalities_available=["camera"], modalities_used=["camera"], position_status="unresolved",
    )  # fmt: skip
    HazardRecord(**base)
    for bad in ({"modalities_used": ["imu"]}, {"evidence_status": "conflicting"}, {"detection_confidence": 1.5}):
        with pytest.raises(ValidationError):
            HazardRecord(**(base | bad))


def test_synthetic_ablation_bounds():
    from margatlas.hazards.simulate import JointConfig, run

    r = run(JointConfig(seed=0))
    mm, co, io, strict = r["multimodal"], r["camera_only"], r["imu_only"], r["ablation_absence_invalidates"]
    assert mm["pothole_hit"]["found"] >= co["pothole_hit"]["found"]
    assert mm["pothole_avoided"]["found"] >= strict["pothole_avoided"]["found"]
    assert io["pothole_avoided"]["found"] == 0  # the IMU cannot see what the wheels missed
    assert mm["speed_breaker"]["found"] >= co["speed_breaker"]["found"]


# ------------------------------------------------------------------ end-to-end


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    import shutil

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    from margatlas.alignment.pipeline import align_survey
    from margatlas.calibration.projection import GroundProjector, MountState
    from margatlas.contracts.calibration import MountCalibration
    from margatlas.contracts.capture import CameraIntrinsics, DeviceCalibration
    from margatlas.contracts.derived import VisualDetection
    from margatlas.contracts.ingest import FrameQuality
    from margatlas.fusion.geoloc import PoseTrack
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.motion.pipeline import motion_survey
    from margatlas.package.synthetic import generate
    from margatlas.package.validate import sha256_file
    from margatlas.positioning.pipeline import locate_survey
    from margatlas.tracking.pipeline import track_survey

    tmp = tmp_path_factory.mktemp("hz")
    pkg = generate(
        tmp / "pkg", seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360), video_fps=10
    )
    runs = tmp / "runs"
    ing = process_survey(pkg, runs, ProcessParams(sample_interval_s=0.5, save_frames=False))
    ali = align_survey(pkg, runs, ingest_run=ing)
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    dc = DeviceCalibration(
        calibration_id=derived_id("cal", RUN, "dev"),
        device_manufacturer="SYNTHETIC",
        device_model="SIM",
        camera_id="back",
        intrinsics=CameraIntrinsics(
            width_px=640, height_px=360, fx_px=500, fy_px=500, cx_px=320, cy_px=180, source="nominal_fov"
        ),
        calibrated_utc=now,
    )
    mc = MountCalibration(
        calibration_id=derived_id("cal", RUN, "mount"),
        device_calibration_id=dc.calibration_id,
        display_rotation_deg=90,
        height_m=1.1,
        sigma_height_m=0.02,
        height_method="measured_tape",
        pitch_deg=-15.0,
        roll_deg=0.0,
        sigma_pitch_deg=0.3,
        sigma_roll_deg=0.3,
        orientation_method="imu_gravity_at_rest",
        scale_verified=False,
        grade="acceptable",
        grade_reasons=["synthetic"],
        calibrated_utc=now,
    )
    (tmp / "dev.json").write_text(dc.model_dump_json())
    (tmp / "mount.json").write_text(mc.model_dump_json())
    proj = GroundProjector(
        np.array([[500.0, 0, 320], [0, 500.0, 180], [0, 0, 1]]), np.zeros(5), MountState(1.1, -15.0, 0.0)
    )
    poses = PoseTrack.from_alignment_run(ali)
    man = json.loads((pkg / "manifest.json").read_text())
    seg = man["video_segments"][0]["segment_id"]
    fq = [
        FrameQuality.model_validate_json(x)
        for x in (ing / "video" / seg / "frame_quality.jsonl").read_text().splitlines()
    ]
    mid = next(q for q in fq if q.t_mono_ns and poses.at(q.t_mono_ns) and poses.at(q.t_mono_ns)["speed"] > 5)
    p0 = poses.at(mid.t_mono_ns)
    psi = np.radians(p0["heading_deg"])
    target = (
        np.array([p0["e"], p0["n"]])
        + 14 * np.array([np.sin(psi), np.cos(psi)])
        + 0.1 * np.array([-np.cos(psi), np.sin(psi)])
    )
    det_run = runs / man["survey_id"] / "run_DET0000000000000000000000000"
    det_run.mkdir(parents=True)
    prov = dict(
        data_status="synthetic",
        producer_module="test",
        producer_version="0",
        algorithm="sim",
        model={"name": "sim", "version": "0", "license": "test"},
        run_id=RUN,
        created_utc=now,
    )
    rows = []
    for q in fq:
        ps = poses.at(q.t_mono_ns) if q.t_mono_ns else None
        if ps is None:
            continue
        h = np.radians(ps["heading_deg"])
        d = target - np.array([ps["e"], ps["n"]])
        x, y = float(d @ np.array([np.sin(h), np.cos(h)])), float(d @ np.array([-np.cos(h), np.sin(h)]))
        px = proj.to_pixel(x, y) if 4 < x < 18 else None
        if px is None or not (5 <= px[0] < 635 and 5 <= px[1] < 355):
            continue
        rows.append(
            VisualDetection(
                detection_id=derived_id("det", RUN, q.frame_index),
                survey_id=man["survey_id"],
                segment_id=seg,
                frame_index=q.frame_index,
                t_mono_ns=q.t_mono_ns,
                category="defect",
                class_label="pothole",
                bbox_px=(px[0] - 6, px[1] - 3, px[0] + 6, px[1] + 3),
                score=0.8,
                provenance=prov,
                quality_flags=["SYNTHETIC_INPUT", "MODEL_UNVALIDATED"],
                evidence=[
                    dict(
                        evidence_id=derived_id("evd", RUN, q.frame_index),
                        kind="video_frame",
                        survey_id=man["survey_id"],
                        path="video/seg_000.mp4",
                        frame_index=q.frame_index,
                    )
                ],
            )
        )
    (det_run / "detections.jsonl").write_text("".join(r.model_dump_json() + "\n" for r in rows))
    (det_run / "run.json").write_text(
        json.dumps(
            {
                "run_id": "run_DET0000000000000000000000000",
                "inputs": {"manifest.json": sha256_file(pkg / "manifest.json")},
            }
        )
    )
    trk = track_survey(pkg, ing, ali, tmp / "dev.json", tmp / "mount.json", [det_run], runs)
    loc = locate_survey(pkg, ing, ali, tmp / "dev.json", tmp / "mount.json", trk, runs)
    mot = motion_survey(pkg, ali, runs)
    return {
        "pkg": pkg,
        "ali": ali,
        "loc": loc,
        "mot": mot,
        "runs": runs,
        "target": target,
        "epsg": poses.epsg,
        "tmp": tmp,
    }


def test_pipeline_end_to_end_modes_and_reference_ablation(chain):
    from margatlas.alignment.geo import Projector
    from margatlas.contracts.derived import HazardRecord
    from margatlas.contracts.records import validate_jsonl
    from margatlas.hazards.pipeline import hazard_survey
    from margatlas.hazards.validation import validate
    from margatlas.positioning import validation as V

    c = chain
    mm = hazard_survey(c["pkg"], c["ali"], c["runs"], positioning_run=c["loc"], motion_run=c["mot"])
    assert validate_jsonl(mm / "hazard_records.jsonl").valid
    hz = [HazardRecord.model_validate_json(x) for x in (mm / "hazard_records.jsonl").read_text().splitlines()]
    pot = [h for h in hz if h.hazard_type == "pothole"]
    assert len(pot) == 1
    h = pot[0]
    assert h.modalities_available == ["camera", "imu"] and h.position_status == "object_position"
    assert h.detection_confidence is not None and h.position_uncertainty.value >= 1.0  # separate quantities
    assert h.fusion_explanation and any(i.startswith("loc_") for i in h.source_record_ids) and h.evidence
    assert sum(f.contribution for f in h.priority_factors) == pytest.approx(h.review_priority_score)
    co = hazard_survey(
        c["pkg"],
        c["ali"],
        c["runs"],
        positioning_run=c["loc"],
        motion_run=c["mot"],
        params=__import__("margatlas.hazards.fusion", fromlist=["FusionParams"]).FusionParams(use_imu=False),
    )
    only_cam = hazard_survey(c["pkg"], c["ali"], c["runs"], positioning_run=c["loc"])  # IMU missing entirely
    h2 = [HazardRecord.model_validate_json(x) for x in (only_cam / "hazard_records.jsonl").read_text().splitlines()][0]
    assert h2.modalities_available == ["camera"] and any("missing modalities" in e for e in h2.fusion_explanation)
    with pytest.raises(ValueError, match="no evidence"):
        hazard_survey(c["pkg"], c["ali"], c["runs"])
    with pytest.raises(FileExistsError):
        hazard_survey(c["pkg"], c["ali"], c["runs"], positioning_run=c["loc"], motion_run=c["mot"])
    lon, lat = Projector(c["epsg"]).to_wgs84(np.array([c["target"][0]]), np.array([c["target"][1]]))
    tpl = V.write_template(c["tmp"] / "t.csv").read_text().splitlines()[0]
    (c["tmp"] / "r.csv").write_text(
        tpl + f"\nS1,P1,pothole,{lat[0]:.8f},{lon[0]:.8f},0.02,rtk_gnss,2027-01-10T04:30:00Z,surveyor-A,true,\n"
    )
    V.import_references(c["tmp"] / "r.csv", c["tmp"] / "r.jsonl", synthetic=True)
    rep = validate([mm, co], c["tmp"] / "r.jsonl", c["tmp"] / "abl")
    assert rep["data_status"] == "synthetic" and not rep["sufficient_references"]
    modes = {v["mode"]: v for v in rep["runs"].values()}
    assert set(modes) == {"multimodal", "camera_only"} and modes["multimodal"]["recall_pothole"] == 1.0
