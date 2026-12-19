"""M10 tests: camera pose / ray geometry, offset correction vs phone tagging, unresolved rules, uncertainty
propagation, GNSS+IMU heading fusion (gyro calibration, stop bridging), GLS with correlated errors, spatial
duplicate decisions, contracts, SYNTHETIC evaluation bounds, end-to-end survey + field-reference validation."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pytest
from pydantic import ValidationError

from margatlas.contracts.common import derived_id
from margatlas.positioning.geometry import FramePose, GeoLimits, GeoObs, Mount, camera_pose, geolocate, ray_ground
from margatlas.positioning.multiframe import DupParams, Obj, assess_pair, ellipse, gls
from margatlas.positioning.poses import quality_sigma

RUN = "run_" + "0" * 26
K = np.array([[1000.0, 0, 640], [0, 1000.0, 360], [0, 0, 1]])
D0 = np.zeros(5)
MOUNT = Mount(1.2)
NS = 1_000_000_000


def pose(e=500000.0, n=1500000.0, heading=90.0, pitch=-12.0, roll=0.0, sig=1.0, sh=0.5, t=NS):
    return FramePose(t, e, n, sig, heading, sh, 10.0, 0.0, pitch, roll, 0.3, 0.3, e, n)


def pixel_of(world_xy, p: FramePose, z=0.0):
    R, C = camera_pose(p.e, p.n, p.heading_deg, p.pitch_deg, p.roll_deg, MOUNT)
    Xc = R.T @ (np.array([world_xy[0], world_xy[1], z]) - C)
    q = K @ Xc
    return q[0] / q[2], q[1] / q[2]


def test_ray_ground_points_ahead_along_heading():
    p = pose(heading=90.0)  # driving east
    u, v = pixel_of((p.e + 10.0, p.n), p)
    assert abs(u - 640) < 1e-6
    ge, gn, rng, dep = ray_ground((u, v), K, D0, p.e, p.n, 90.0, -12.0, 0.0, MOUNT)
    assert abs(ge - (p.e + 10)) < 1e-6 and abs(gn - p.n) < 1e-6 and abs(rng - 10) < 1e-6
    assert ray_ground((640, 0), K, D0, p.e, p.n, 90.0, 20.0, 0.0, MOUNT) is None  # above the horizon


def test_offset_corrected_vs_phone_tag():
    p = pose(heading=30.0)
    psi = np.radians(30.0)
    target = (
        np.array([p.e, p.n]) + 15 * np.array([np.sin(psi), np.cos(psi)]) + 2 * np.array([-np.cos(psi), np.sin(psi)])
    )
    u, v = pixel_of(target, p)
    o = geolocate("d", "pothole", (u - 20, v - 8, u + 20, v + 8), (1280, 720), p, MOUNT, K, D0, 0.005)
    assert o.status == "resolved" and np.hypot(o.e - target[0], o.n - target[1]) < 0.05
    assert abs(np.hypot(o.phone_e - target[0], o.phone_n - target[1]) - np.hypot(15, 2)) < 1e-6
    # upright asset: the ground contact is the bottom of the box
    ub, vb = pixel_of(target, p)
    ut = pixel_of(target, p, z=2.0)
    a = geolocate("a", "signboard", (ub - 5, ut[1], ub + 5, vb), (1280, 720), p, MOUNT, K, D0, 0.005)
    assert np.hypot(a.e - target[0], a.n - target[1]) < 0.05


def test_unresolved_rules():
    p = pose()
    lim = GeoLimits()
    far = pixel_of((p.e + 60, p.n), p)
    cases = {
        "range": geolocate(
            "x", "pothole", (far[0] - 3, far[1] - 2, far[0] + 3, far[1] + 2), (1280, 720), p, MOUNT, K, D0, 0.005
        ),
        "cut": geolocate("x", "signboard", (600, 300, 620, 720), (1280, 720), p, MOUNT, K, D0, 0.005),
        "border": geolocate("x", "pothole", (0, 600, 40, 640), (1280, 720), p, MOUNT, K, D0, 0.005),
        "pose": geolocate("x", "pothole", (600, 600, 640, 620), (1280, 720), None, MOUNT, K, D0, 0.005),
        "heading": geolocate("x", "pothole", (600, 600, 640, 620), (1280, 720), pose(sh=8.0), MOUNT, K, D0, 0.005),
        "horizon": geolocate("x", "pothole", (600, 140, 640, 160), (1280, 720), p, MOUNT, K, D0, 0.005, lim),
    }
    for k, o in cases.items():
        assert o.status == "unresolved" and o.reason and o.e is None, k
    assert "image bottom" in cases["cut"].reason and "heading" in cases["heading"].reason


def test_uncertainty_grows_with_range_and_heading_lever():
    p = pose(heading=0.0, sig=1.0, sh=1.0)
    near = pixel_of((p.e, p.n + 6), p)
    far = pixel_of((p.e, p.n + 22), p)
    a = geolocate(
        "a", "pothole", (near[0] - 20, near[1] - 8, near[0] + 20, near[1] + 8), (1280, 720), p, MOUNT, K, D0, 0.005
    )
    b = geolocate("b", "pothole", (far[0] - 6, far[1] - 2, far[0] + 6, far[1] + 2), (1280, 720), p, MOUNT, K, D0, 0.005)
    assert np.trace(b.cov_indep) > np.trace(a.cov_indep)
    # heading error moves the point sideways (east) by ~ range x sigma_heading
    assert abs(b.j_heading[0]) > abs(a.j_heading[0]) and abs(b.j_heading[0]) == pytest.approx(
        np.radians(1) * 22, rel=0.1
    )
    assert b.cov_total()[0, 0] >= 1.0  # never below the GNSS position variance


def test_quality_sigma_floor_never_centimetre():
    assert quality_sigma(0.05, 0.3, 1.0) == 1.0
    assert quality_sigma(None, 4.53, 1.0) == pytest.approx(3.0)
    assert quality_sigma(2.0, None) == 2.0


def _turn_data(gyro_sign=-1.0, bias_dps=0.4, stop=(30, 45)):
    rng = np.random.default_rng(0)
    t = np.arange(0, 90, 0.02)
    rate_dps = np.where((t > 20) & (t < 70), 3.0, 0.0)  # clockwise turn while moving
    rate_dps[(t >= stop[0]) & (t <= stop[1])] = 0.0
    heading = (40 + np.cumsum(rate_dps) * 0.02) % 360
    moving = ~((t >= stop[0]) & (t <= stop[1]))
    tg = np.arange(0, 90, 1.0)
    idx = (tg / 0.02).astype(int)
    h = np.where(moving[idx], (heading[idx] + rng.normal(0, 1.0, len(tg))) % 360, np.nan)
    hs = np.where(np.isnan(h), np.nan, 1.0)
    w = gyro_sign * np.radians(rate_dps) + np.radians(bias_dps) + np.radians(0.1) * rng.standard_normal(len(t))
    return (tg * NS).astype(np.int64), h, hs, (t * NS).astype(np.int64), w, heading, t


def test_heading_fusion_calibrates_gyro_and_bridges_stops():
    from margatlas.positioning.heading import fuse_heading

    tg, h, hs, tw, w, truth, t = _turn_data()
    sol = fuse_heading(tg, h, hs, tw, w)
    cal = sol.calibration
    assert cal["status"] == "estimated" and abs(cal["scale"] + 1) < 0.15
    mid = int(37.0 / 0.02)
    got = sol.at(int(37.0 * NS))
    assert got is not None  # inside the stop: no GNSS course, gyro bridges
    err = (got[0] - truth[mid] + 180) % 360 - 180
    assert abs(err) < 2.0 and got[1] < 5.0
    no = fuse_heading(tg, h, hs, None, None)
    assert no.at(int(37.0 * NS)) is None  # GNSS only: unknown during the stop
    # opposite sign convention is detected, not assumed
    tg2, h2, hs2, tw2, w2, *_ = _turn_data(gyro_sign=+1.0)
    assert fuse_heading(tg2, h2, hs2, tw2, w2).calibration["scale"] > 0.8


def _obs(i, e, n, t_s, sig_pos=1.0, ind=0.2):
    return GeoObs(
        f"o{i}", int(t_s * NS), "resolved", None, e, n, 10.0, np.eye(2) * ind**2, sig_pos, np.array([0.1, 0.0]), 0.5
    )


def test_gls_correlated_errors_and_outliers():
    same_time = [_obs(i, 0.0, 0.0, 1.0 + 0.1 * i) for i in range(10)]
    f = gls(same_time)
    assert np.sqrt(f.P[0, 0]) > 0.95  # correlated GNSS error: repetition gives no false confidence
    spread = [_obs(i, 0.0, 0.0, 1.0 + 300 * i) for i in range(10)]
    assert np.sqrt(gls(spread).P[0, 0]) < 0.5  # independent passes do average
    bad = [_obs(i, 0.0, 0.0, 1 + 0.5 * i, sig_pos=0.1, ind=0.1) for i in range(6)] + [
        _obs(9, 8.0, 0.0, 2.0, sig_pos=0.1, ind=0.1)
    ]
    fb = gls(bad)
    assert len(fb.rejected) == 1 and fb.rejected[0][0].det_id == "o9" and abs(fb.x[0]) < 0.2
    a, b, ang, r95 = ellipse(np.diag([4.0, 1.0]))
    assert a == pytest.approx(2.0) and b == pytest.approx(1.0) and 2.0 < r95 < 5.0


def _obj(k, x, P=0.04, frames=(), t=0, label="pothole", sig=1.0):
    from margatlas.positioning.multiframe import Fused

    o = _obs(0, x[0], x[1], t, sig_pos=sig)
    return Obj(
        k,
        "pothole" if label == "pothole" else label,
        label,
        set(frames),
        int(t * NS),
        int(t * NS),
        Fused(np.array(x, float), np.eye(2) * P + np.eye(2) * sig**2, [o]),
        [o],
    )


def test_duplicate_decisions():
    p = DupParams()
    a = _obj("a", (0, 0), t=0)
    b = _obj("b", (0.3, 0), t=5)
    assert assess_pair(a, b, [a, b], p)[0] == "merged"  # same place, shared GNSS error cancels
    co = _obj("d", (0.3, 0), frames={("s", 1)}, t=5)
    a2 = _obj("a2", (0, 0), frames={("s", 1)}, t=0)
    assert assess_pair(a2, co, [a2, co], p)[0] == "kept_separate"
    far = _obj("e", (9, 0), t=5)
    assert assess_pair(a, far, [a, far], p)[0] == "kept_separate"
    nb = _obj("f", (0.9, 0.2), t=50)
    assert assess_pair(a, b, [a, b, nb], p)[0] == "undecided"  # another pothole nearby: ambiguous
    cr = _obj("g", (0.2, 0), t=5, label="alligator_crack")
    assert assess_pair(a, cr, [a, cr], p)[0] == "kept_separate"


def _prov():
    return {
        "data_status": "synthetic",
        "producer_module": "processing.positioning",
        "producer_version": "0",
        "created_utc": "2026-12-19T00:00:00Z",
    }


def test_positioning_contracts():
    from margatlas.contracts.positioning import DuplicateResolution, ObjectLocation, ObjectReference

    ev = [
        {
            "evidence_id": derived_id("evd", RUN, 1),
            "kind": "record",
            "survey_id": derived_id("svy", RUN, 1),
            "record_id": derived_id("det", RUN, 1),
        }
    ]
    base = dict(
        object_location_id=derived_id("loc", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        object_track_id=derived_id("obs", RUN, 1),
        category="defect",
        class_label="pothole",
        status="resolved",
        position={"type": "Point", "coordinates": [80.2, 13.0]},
        position_uncertainty={"value": 1.2, "unit": "m", "kind": "std_dev", "confidence_level": 0.68, "method": "gls"},
        covariance_en_m2=[1.5, 0.1, 1.4],
        radius_95_m=3.0,
        local_crs_epsg=32644,
        observations_used=3,
        observations_rejected=0,
        duplicate_status="unique",
        provenance=_prov(),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=ev,
    )
    ObjectLocation(**base)
    for bad in (
        {"status": "unresolved"},
        {"covariance_en_m2": [1.0, 2.0, 1.0]},
        {"duplicate_status": "merged_duplicates"},
        {"merged_track_ids": [derived_id("obs", RUN, 1)], "duplicate_status": "merged_duplicates"},
    ):
        with pytest.raises(ValidationError):
            ObjectLocation(**(base | bad))
    ObjectLocation(
        **(
            base
            | {
                "status": "unresolved",
                "position": None,
                "position_uncertainty": None,
                "covariance_en_m2": None,
                "radius_95_m": None,
                "local_crs_epsg": None,
                "unresolved_reason": "no range",
            }
        )
    )
    dr = dict(
        duplicate_resolution_id=derived_id("dup", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        track_ids=[derived_id("obs", RUN, 1), derived_id("obs", RUN, 2)],
        source="m10_spatial_scan",
        decision="merged",
        co_observed=False,
        reasons=["r"],
        provenance=_prov(),
    )
    DuplicateResolution(**dr)
    with pytest.raises(ValidationError):
        DuplicateResolution(**(dr | {"co_observed": True}))
    ref = dict(
        object_reference_id=derived_id("oref", RUN, 1),
        site_id="S1",
        object_label="P1",
        class_label="pothole",
        position={"type": "Point", "coordinates": [80.2, 13.0]},
        position_uncertainty={"value": 0.03, "unit": "m", "kind": "std_dev", "confidence_level": 0.68, "method": "rtk"},
        instrument="rtk_gnss",
        measured_utc="2027-01-10T04:30:00Z",
        measured_by_role="surveyor-A",
        independent_of_capture=True,
        provenance=_prov(),
    )
    ObjectReference(**ref)
    with pytest.raises(ValidationError):
        ObjectReference(
            **(
                ref
                | {
                    "position_uncertainty": {
                        "value": 2.0,
                        "unit": "m",
                        "kind": "std_dev",
                        "confidence_level": 0.68,
                        "method": "phone",
                    }
                }
            )
        )


def test_simulation_offset_correction_beats_phone_tagging():
    from margatlas.positioning.simulate import GeoSimConfig, run

    r = run(GeoSimConfig(seed=0))
    m, ph = r["methods"]["m10_gls"], r["methods"]["phone_tag"]
    assert m["median_m"] < ph["median_m"] / 4 and m["p95_m"] < ph["p95_m"] / 4
    assert m["median_m"] > 0.5  # smartphone GNSS-limited: no centimetre-level result
    assert r["resolved_fraction"] > 0.9 and r["m10_r95_coverage"] > 0.85
    assert r["duplicates"]["distinct_neighbours"].get("merged", 0) == 0
    assert r["duplicates"]["true_duplicates"].get("merged", 0) > 0


# ------------------------------------------------------------------ end-to-end


def test_pipeline_end_to_end_and_reference_validation(tmp_path):
    import shutil

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    from margatlas.alignment.pipeline import align_survey
    from margatlas.calibration.projection import GroundProjector, MountState
    from margatlas.contracts.calibration import MountCalibration
    from margatlas.contracts.capture import CameraIntrinsics, DeviceCalibration
    from margatlas.contracts.derived import VisualDetection
    from margatlas.contracts.ingest import FrameQuality
    from margatlas.contracts.positioning import ObjectLocation
    from margatlas.contracts.records import validate_jsonl
    from margatlas.fusion.geoloc import PoseTrack
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.package.synthetic import generate
    from margatlas.package.validate import sha256_file
    from margatlas.positioning import validation as V
    from margatlas.positioning.pipeline import locate_survey
    from margatlas.tracking.pipeline import track_survey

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
    proj = GroundProjector(
        np.array([[500.0, 0, 320], [0, 500.0, 180], [0, 0, 1]]), np.zeros(5), MountState(1.1, -15.0, 0.0)
    )
    poses = PoseTrack.from_alignment_run(ali)
    man = json.loads((pkg / "manifest.json").read_text())
    seg_id = man["video_segments"][0]["segment_id"]
    fq = [
        FrameQuality.model_validate_json(x)
        for x in (ing / "video" / seg_id / "frame_quality.jsonl").read_text().splitlines()
    ]
    mid = next(q for q in fq if q.t_mono_ns and poses.at(q.t_mono_ns) and poses.at(q.t_mono_ns)["speed"] > 5)
    p0 = poses.at(mid.t_mono_ns)
    psi = np.radians(p0["heading_deg"])
    f0, l0 = np.array([np.sin(psi), np.cos(psi)]), np.array([-np.cos(psi), np.sin(psi)])
    targets = {"P": np.array([p0["e"], p0["n"]]) + 14 * f0 + 0.5 * l0}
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
        d = targets["P"] - np.array([ps["e"], ps["n"]])
        x, y = float(d @ np.array([np.sin(h), np.cos(h)])), float(d @ np.array([-np.cos(h), np.sin(h)]))
        px = proj.to_pixel(x, y) if 4 < x < 18 else None
        if px is None or not (5 <= px[0] < 635 and 5 <= px[1] < 355):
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
                bbox_px=(u - 6, v - 3, u + 6, v + 3),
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
    assert len(rows) >= 3
    (det_run / "detections.jsonl").write_text("".join(r.model_dump_json() + "\n" for r in rows))
    (det_run / "run.json").write_text(
        json.dumps(
            {
                "run_id": "run_DET0000000000000000000000000",
                "inputs": {"manifest.json": sha256_file(pkg / "manifest.json")},
            }
        )
    )
    trk = track_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", [det_run], runs)
    out = locate_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", trk, runs)
    for name in ("object_locations.jsonl", "duplicate_resolutions.jsonl"):
        assert validate_jsonl(out / name).valid, name
    locs = [ObjectLocation.model_validate_json(x) for x in (out / "object_locations.jsonl").read_text().splitlines()]
    res = [o for o in locs if o.status == "resolved"]
    assert len(res) == 1
    o = res[0]
    from margatlas.alignment.geo import Projector

    e, n = Projector(poses.epsg).to_local(np.array([o.position.coordinates[0]]), np.array([o.position.coordinates[1]]))
    err = float(np.hypot(e[0] - targets["P"][0], n[0] - targets["P"][1]))
    assert err < 1.0, err  # offset-corrected: the object, not the phone
    assert o.phone_tag_offset_m > 5.0 and o.radius_95_m >= 1.0 and "SCALE_UNVERIFIED" in o.quality_flags
    summ = json.loads((out / "positioning_summary.json").read_text())
    assert summ["heading_calibration"] and summ["objects_resolved"] == 1
    assert (out / "frame_poses.csv").read_text().count("\n") > 10
    with pytest.raises(FileExistsError):
        locate_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", trk, runs)
    from margatlas.calibration.survey import orient_survey

    ori = orient_survey(pkg, runs, tmp_path / "mount.json")
    out_o = locate_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", trk, runs, orientation_run=ori)
    assert out_o != out and validate_jsonl(out_o / "object_locations.jsonl").valid
    with pytest.raises(ValueError):
        locate_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", ing, runs, force=True)
    # field-reference workflow (synthetic reference = the true target)
    lon, lat = Projector(poses.epsg).to_wgs84(np.array([targets["P"][0]]), np.array([targets["P"][1]]))
    tpl = V.write_template(tmp_path / "tpl.csv")
    with pytest.raises(ValueError, match="example row"):
        V.import_references(tpl, tmp_path / "x.jsonl")
    lines = tpl.read_text().splitlines()
    good = (
        lines[0]
        + "\n"
        + f"S1,P1,pothole,{lat[0]:.8f},{lon[0]:.8f},0.02,rtk_gnss,2027-01-10T04:30:00Z,surveyor-A,true,\n"
    )
    (tmp_path / "refs.csv").write_text(good)
    V.import_references(tmp_path / "refs.csv", tmp_path / "refs.jsonl", synthetic=True)
    rep = V.validate([out], tmp_path / "refs.jsonl", tmp_path / "val")
    assert rep["data_status"] == "synthetic" and rep["matched"] == 1 and not rep["sufficient_references"]
    assert rep["m10_offset_corrected"]["median_m"] < 1.0 < rep["phone_position_tagging_baseline"]["median_m"]
    bad = (
        lines[0]
        + "\n"
        + f"S1,P1,pothole,{lat[0]:.8f},{lon[0]:.8f},1.5,rtk_gnss,2027-01-10T04:30:00Z,surveyor-A,true,\n"
    )
    (tmp_path / "bad.csv").write_text(bad)
    with pytest.raises(ValueError, match="0.5 m"):
        V.import_references(tmp_path / "bad.csv", tmp_path / "y.jsonl")
