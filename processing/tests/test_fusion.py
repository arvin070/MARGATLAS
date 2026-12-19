"""Fusion prototype tests: offset-aware geolocation math, association/fusion rules, contract, synthetic evaluation bounds,
and the end-to-end pipeline on a synthetic survey (M03 + M04 + synthetic calibration + detections)."""

import json
import shutil
from datetime import UTC, datetime

import numpy as np
import pytest
from pydantic import ValidationError

from margatlas.calibration.projection import GroundPoint
from margatlas.contracts.common import derived_id
from margatlas.contracts.fusion import DefectObservation
from margatlas.fusion.fuse import Det, associate, fused_cov
from margatlas.fusion.geoloc import ground_pixel, locate
from margatlas.fusion.simulate import SimConfig, run

RUN = "run_5YNTHET1C00000000000000000"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")


def gp(x, y, sx=0.1, sy=0.05):
    return GroundPoint(x, y, sx, sy, float(np.hypot(x, y)), 10.0, "ok", None, "unverified_scale")


def pose(h, e=1000.0, n=2000.0, sp=1.0):
    return {"e": e, "n": n, "heading_deg": h, "sigma_heading_deg": 1.0, "sigma_pos": sp, "speed": 10.0}


# ------------------------------------------------------------------ geolocation


def test_offset_rotation_north_and_east():
    w = locate(pose(0.0), gp(10, 2), None)  # facing north: forward = +N, left = -E
    assert (w.e, w.n) == pytest.approx((998.0, 2010.0))
    w = locate(pose(90.0), gp(10, 2), None)  # facing east: forward = +E, left = +N
    assert (w.e, w.n) == pytest.approx((1010.0, 2002.0))


def test_covariance_terms():
    base = locate(pose(0.0, sp=1.0), gp(10, 0, 0.0, 0.0), None).cov
    assert base[0, 0] > 1.0  # pose + heading lever arm (10 m x 1 deg) across track
    assert base[1, 1] == pytest.approx(1.0)
    timed = locate(pose(0.0, sp=1.0), gp(10, 0, 0.0, 0.0), 100_000_000).cov
    assert timed[1, 1] == pytest.approx(1.0 + (10.0 * 0.1) ** 2)  # speed x frame-time uncertainty along track


def test_rejected_projection_and_missing_pose_give_no_coordinates():
    rej = GroundPoint(None, None, None, None, 40.0, 1.0, "rejected", "range 40 m > 30 m", "unverified_scale")
    w = locate(pose(0.0), rej, None)
    assert w.e is None and "rejected" in w.reason
    assert locate(None, gp(5, 0), None).reason.startswith("no vehicle pose")


def test_ground_pixel_rule():
    assert ground_pixel("streetlight", (10, 20, 30, 100)) == (20, 100)  # base of upright object
    assert ground_pixel("pothole", (10, 20, 30, 100)) == (20, 60)  # centre of flat object


# ------------------------------------------------------------------ association / fusion


def _d(i, lab, t, e, n, sig=1.0, frame=None):
    return Det(
        f"d{i}",
        lab,
        int(t * 1e9),
        0.8,
        e,
        n,
        None if e is None else np.eye(2) * sig**2,
        1.0,
        ("s", frame if frame is not None else i),
    )


def test_association_rules():
    c = associate([_d(0, "pothole", 0, 0, 0), _d(1, "pothole", 1, 0.5, 0.3), _d(2, "pothole", 2, -0.4, 0.2)])
    assert len(c) == 1 and len(c[0].members) == 3
    assert len(associate([_d(0, "pothole", 0, 0, 0), _d(1, "pothole", 0, 0.3, 0, frame=0)])) == 2  # same frame
    assert len(associate([_d(0, "pothole", 0, 0, 0), _d(1, "signboard", 1, 0, 0)])) == 2  # different class
    assert len(associate([_d(0, "pothole", 0, 0, 0), _d(1, "pothole", 1, 12, 0)])) == 2  # far apart
    loose = associate(
        [_d(0, "pothole", 0, None, None), _d(1, "pothole", 1, None, None), _d(2, "pothole", 9, None, None)]
    )
    assert sorted(len(x.members) for x in loose) == [1, 2]  # temporal chaining of unlocated detections


def test_fused_covariance_floored_at_pose_variance():
    c = associate([_d(i, "pothole", i, 0, 0, sig=1.0) for i in range(20)])[0]
    assert np.diag(fused_cov(c)).min() >= 1.0 - 1e-9  # 20 correlated views do not shrink below pose variance


def test_simulation_regression_bounds():
    r = [run(SimConfig(seed=s)) for s in range(3)]
    assert np.mean([x["duplicate_rate"] for x in r]) < 0.05
    assert np.mean([x["median_geoloc_error_m"] for x in r]) < 2.5
    assert np.mean([x["recall_located"] for x in r]) > 0.9


# ------------------------------------------------------------------ contract


def test_defect_observation_contract():
    base = dict(
        defect_observation_id=derived_id("dfo", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        defect_class="pothole",
        position=None,
        position_unavailable_reason="no projection",
        geolocation_method="none",
        track_id=derived_id("trk", RUN, 1),
        detection_ids=[derived_id("det", RUN, 1)],
        frames_observed=1,
        max_score=0.8,
        mean_score=0.8,
        provenance=dict(
            data_status="synthetic",
            producer_module="t",
            producer_version="0",
            algorithm="a",
            run_id=RUN,
            created_utc="2026-01-01T00:00:00Z",
        ),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=[
            dict(
                evidence_id=derived_id("evd", RUN, 1),
                kind="record",
                survey_id=derived_id("svy", RUN, 1),
                record_id=derived_id("det", RUN, 1),
            )
        ],
    )
    DefectObservation.model_validate(base)
    with pytest.raises(ValidationError, match="position_uncertainty"):
        DefectObservation.model_validate(
            base
            | {
                "position": {"type": "Point", "coordinates": [80.2, 13.0]},
                "geolocation_method": "offset_projection_fused",
                "position_unavailable_reason": None,
            }
        )
    with pytest.raises(ValidationError, match="frames_observed"):
        DefectObservation.model_validate(base | {"frames_observed": 3})
    with pytest.raises(ValidationError, match="confirmed"):
        DefectObservation.model_validate(base | {"classification_status": "confirmed"})


# ------------------------------------------------------------------ end-to-end pipeline


@needs_ffmpeg
def test_pipeline_fuses_static_defect_across_frames(tmp_path):
    from margatlas.alignment.pipeline import align_survey
    from margatlas.calibration.projection import GroundProjector, MountState
    from margatlas.contracts.calibration import MountCalibration
    from margatlas.contracts.capture import CameraIntrinsics, DeviceCalibration
    from margatlas.contracts.derived import VisualDetection
    from margatlas.contracts.ingest import FrameQuality
    from margatlas.contracts.records import validate_jsonl
    from margatlas.fusion.geoloc import PoseTrack
    from margatlas.fusion.pipeline import fuse_survey
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.package.synthetic import generate
    from margatlas.package.validate import sha256_file

    pkg = generate(
        tmp_path / "pkg", seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360), video_fps=10
    )
    runs = tmp_path / "runs"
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
    (tmp_path / "dev.json").write_text(dc.model_dump_json())
    (tmp_path / "mount.json").write_text(mc.model_dump_json())
    K = np.array([[500.0, 0, 320], [0, 500.0, 180], [0, 0, 1]])
    proj = GroundProjector(K, np.zeros(5), MountState(1.1, -15.0, 0.0))
    poses = PoseTrack.from_alignment_run(ali)
    man = json.loads((pkg / "manifest.json").read_text())
    seg_id = man["video_segments"][0]["segment_id"]
    fq = [
        FrameQuality.model_validate_json(x)
        for x in (ing / "video" / seg_id / "frame_quality.jsonl").read_text().splitlines()
    ]
    # a static pothole 12 m ahead of the vehicle at mid-survey, 0.5 m left of the path
    mid = next(q for q in fq if q.t_mono_ns and poses.at(q.t_mono_ns) and poses.at(q.t_mono_ns)["speed"] > 5)
    p0 = poses.at(mid.t_mono_ns)
    psi = np.radians(p0["heading_deg"])
    target = (
        np.array([p0["e"], p0["n"]])
        + 12 * np.array([np.sin(psi), np.cos(psi)])
        + 0.5 * np.array([-np.cos(psi), np.sin(psi)])
    )
    det_run = runs / man["survey_id"] / "run_DET0000000000000000000000000"
    det_run.mkdir(parents=True)
    rows = []
    prov = dict(
        data_status="synthetic",
        producer_module="test",
        producer_version="0",
        algorithm="sim",
        model={"name": "sim", "version": "0", "license": "test"},
        run_id=RUN,
        created_utc=now,
    )
    for q in fq:
        ps = poses.at(q.t_mono_ns) if q.t_mono_ns else None
        if ps is None:
            continue
        h = np.radians(ps["heading_deg"])
        d = target - np.array([ps["e"], ps["n"]])
        x, y = float(d @ np.array([np.sin(h), np.cos(h)])), float(d @ np.array([-np.cos(h), np.sin(h)]))
        px = proj.to_pixel(x, y) if 3 < x < 20 else None
        if px is None or not (0 <= px[0] < 640 and 0 <= px[1] < 360):
            continue
        u, v = px
        rows.append(
            VisualDetection(
                detection_id=derived_id("det", RUN, q.frame_index),
                survey_id=man["survey_id"],
                segment_id=seg_id,
                frame_index=q.frame_index,
                t_mono_ns=q.t_mono_ns,
                category="defect",
                class_label="pothole",
                bbox_px=(u - 15, v - 8, u + 15, v + 8),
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
    # plus one detection above the horizon (cannot be projected)
    rows.append(
        rows[0].model_copy(update={"detection_id": derived_id("det", RUN, "sky"), "bbox_px": (300.0, 5.0, 330.0, 20.0)})
    )
    assert len(rows) >= 4
    (det_run / "detections.jsonl").write_text("".join(r.model_dump_json() + "\n" for r in rows))
    (det_run / "run.json").write_text(
        json.dumps(
            {
                "run_id": "run_DET0000000000000000000000000",
                "inputs": {"manifest.json": sha256_file(pkg / "manifest.json")},
            }
        )
    )
    out = fuse_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", [det_run], runs)
    assert validate_jsonl(out / "defect_observations.jsonl").valid
    obs = [
        DefectObservation.model_validate_json(x) for x in (out / "defect_observations.jsonl").read_text().splitlines()
    ]
    located = [o for o in obs if o.position is not None]
    assert len(located) == 1 and located[0].frames_observed == len(rows) - 1  # all real sightings fused into one object
    from margatlas.alignment.geo import Projector

    e, n = Projector(poses.epsg).to_local(
        np.array([located[0].position.coordinates[0]]), np.array([located[0].position.coordinates[1]])
    )
    assert np.hypot(e[0] - target[0], n[0] - target[1]) < 0.5
    # offset is measured against the (curving, smoothed) travelled path, not the heading line: check side and magnitude
    assert 0 < located[0].lateral_offset_m < 2.0 and located[0].chainage_m is not None
    unl = [o for o in obs if o.position is None]
    assert len(unl) == 1 and "horizon" in unl[0].position_unavailable_reason
    assert "SCALE_UNVERIFIED" in [f.value for f in located[0].quality_flags]
    with pytest.raises(FileExistsError):
        fuse_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", [det_run], runs)
