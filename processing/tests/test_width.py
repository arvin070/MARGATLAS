"""M08 tests: IPM / homography geometry, segmentation and cross-sections on SYNTHETIC rendered roads, rejection
rules (occlusion, grade change, low contrast, orientation), pitch refinement, IMU attitude, profile aggregation and
narrow sections, contracts, field-validation workflow (invalid input refused), and an end-to-end survey run."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pytest
from pydantic import ValidationError

from margatlas.contracts.common import derived_id
from margatlas.width.ipm import (
    BevGrid,
    CameraPose,
    PoseSigmas,
    ground_homography,
    ground_to_pixel,
    make_bev,
    pixel_to_ground,
)
from margatlas.width.render import RoadScene, render
from margatlas.width.section import measure_frame

RUN = "run_" + "0" * 26
K = np.array([[1000.0, 0, 640], [0, 1000.0, 360], [0, 0, 1]])
DIST = np.array([-0.10, 0.03, 0.0, 0.0, 0.0])
SIZE = (1280, 720)
POSE = CameraPose(1.2, -12.0, 0.0)


def _valid(fr):
    return [c for c in fr.sections if c.status == "ok"]


def test_homography_matches_projection_and_inverse_round_trip():
    pose = CameraPose(1.3, -10.0, 2.0, 1.0, 0.1)
    xy = np.array([[6.0, 1.0], [12.0, -3.0], [20.0, 4.0]])
    H = ground_homography(K, pose)
    p = (H @ np.column_stack([xy, np.ones(3)]).T).T
    p = p[:, :2] / p[:, 2:]
    px0, front = ground_to_pixel(xy, K, np.zeros(5), pose)
    assert front.all() and np.allclose(p, px0, atol=1e-6)
    px, _ = ground_to_pixel(xy, K, DIST, pose)
    back = pixel_to_ground(px, K, DIST, pose)
    assert np.allclose(back, xy, atol=1e-3)
    # rays above the horizon have no ground point
    assert np.isnan(pixel_to_ground(np.array([[640.0, 0.0]]), K, DIST, CameraPose(1.2, 10.0, 0.0))).all()


def test_bev_is_metric_and_distortion_corrected():
    sc = RoadScene(6.0, centre=(0.4, 0, 0), centre_line=False)
    img = render(sc, K, DIST, SIZE, POSE, sensor_noise=0, seed=3)
    bev = make_bev(img, K, DIST, POSE, BevGrid())
    g = bev.grid
    # the left edge line (inner 0.15 m of the carriageway at y = 0.4 + 3.0) must sit at the right BEV columns
    i = int(round(float(g.row_of_x(10.0))))
    col_line = int(round(float(g.col_of_y(0.4 + 3.0 - 0.075))))
    col_road = int(round(float(g.col_of_y(0.4 + 2.0))))
    L = bev.image[i].astype(float).mean(axis=1)
    assert bev.valid[i, col_line] and L[col_line] > L[col_road] + 60
    assert not bev.valid[0, 0]  # near-left corner is outside the field of view


@pytest.mark.parametrize(
    "scene,tol",
    [
        (RoadScene(7.0, centre=(0.8, 0.0, 0.0)), 0.15),
        (RoadScene(5.0, centre=(0.3, 0.01, 0.002), edge_lines=False, centre_line=False), 0.15),
        (RoadScene(3.5, centre=(-0.2, -0.02, 0.0), edge_lines=False, unpaved_shoulder_m=1.0), 0.15),
    ],
)
def test_width_on_rendered_roads(scene, tol):
    fr = measure_frame(render(scene, K, DIST, SIZE, POSE, seed=1), K, DIST, POSE)
    ok = _valid(fr)
    assert len(ok) >= 4, [(c.code, c.reason) for c in fr.sections]
    for c in ok:
        assert abs(c.width_m - scene.true_width(c.station_x_m)) < tol
        assert 0 < c.sigma_m <= 0.5 and 0 <= c.confidence <= 1
        assert set(c.sigma_components) == {"edge_px", "segmentation", "mount_static", "attitude_dynamic"}


def test_paved_shoulder_differentiated_by_edge_line():
    sc = RoadScene(6.0, centre=(0.5, 0.0, 0.0), paved_shoulder_m=1.5)
    ok = _valid(measure_frame(render(sc, K, DIST, SIZE, POSE, seed=2), K, DIST, POSE))
    assert ok
    for c in ok:
        assert c.shoulder_status == "paved_shoulder_detected"
        assert c.edge_source_left == c.edge_source_right == "edge_marking"
        assert abs(c.width_m - 6.0) < 0.15 and abs(c.surface_width_m - 9.0) < 0.25
        assert abs(c.shoulder_left_m - 1.5) < 0.2 and abs(c.shoulder_right_m - 1.5) < 0.2
    # no edge lines: shoulder cannot be told apart -> not_determined, never a fabricated shoulder width
    sc2 = RoadScene(6.0, centre=(0.5, 0.0, 0.0), edge_lines=False)
    for c in _valid(measure_frame(render(sc2, K, DIST, SIZE, POSE, seed=2), K, DIST, POSE)):
        assert c.shoulder_status == "not_determined" and c.shoulder_left_m is None


def test_occluding_vehicle_is_rejected_not_measured():
    sc = RoadScene(7.0, centre=(0.5, 0, 0), boxes=[(9.0, 13.5, 2.2, 4.0, 1.5)])
    fr = measure_frame(render(sc, K, DIST, SIZE, POSE, seed=4), K, DIST, POSE)
    for c in _valid(fr):  # anything accepted must still be right
        assert abs(c.width_m - 7.0) < 0.3
    assert fr.code in ("boundary_discontinuity",) or all(c.status == "rejected" for c in fr.sections)


def test_detector_boxes_mark_occlusion():
    sc = RoadScene(7.0, centre=(0.5, 0, 0))
    img = render(sc, K, DIST, SIZE, POSE, seed=5)
    fr = measure_frame(img, K, DIST, POSE, occluder_boxes=[(0.0, 0.0, 400.0, 720.0)])
    rej = [c for c in fr.sections if c.code == "occluded_by_object"]
    assert rej and all(c.occluded for c in rej)


def test_grade_change_and_low_contrast_are_rejected():
    sc = RoadScene(7.0, centre=(0.5, 0, 0), grade_break=(9.0, 5.0))
    fr = measure_frame(render(sc, K, DIST, SIZE, POSE, seed=6), K, DIST, POSE)
    assert not _valid(fr), [(c.width_m, c.code) for c in fr.sections]
    lc = RoadScene(6.0, edge_lines=False, centre_line=False, earth=(98, 98, 102), grass=(98, 98, 102))
    fr2 = measure_frame(render(lc, K, DIST, SIZE, POSE, seed=7), K, DIST, POSE)
    assert not _valid(fr2)


def test_camera_looking_at_sky_rejects_with_reason():
    fr = measure_frame(
        render(RoadScene(), K, DIST, SIZE, CameraPose(1.2, 25.0, 0.0)), K, DIST, CameraPose(1.2, 25.0, 0.0)
    )
    assert fr.code == "seed_not_visible" and not _valid(fr)


def test_pitch_refinement_recovers_calibration_error():
    sc = RoadScene(7.0, centre=(0.6, 0.01, 0.0))
    img = render(sc, K, DIST, SIZE, POSE, seed=8)
    wrong = POSE.replace(pitch_deg=POSE.pitch_deg + 0.6)  # mount pitch off by 0.6 deg
    sig = PoseSigmas(sigma_pitch_static_deg=0.6)
    raw = measure_frame(img, K, DIST, wrong, sig, refine_pitch=False)
    ref = measure_frame(img, K, DIST, wrong, sig, refine_pitch=True)
    assert ref.refined and abs(ref.pose_used.pitch_deg - POSE.pitch_deg) < 0.25
    e_ref = [abs(c.width_m - 7.0) for c in _valid(ref)]
    e_raw = [abs(c.width_m - 7.0) for c in _valid(raw)]
    assert e_ref and max(e_ref) < 0.2
    assert not e_raw or np.mean(e_raw) > np.mean(e_ref)


def test_attitude_track(tmp_path):
    from margatlas.width.attitude import AttitudeTrack, static_attitude

    p = tmp_path / "o"
    p.mkdir()
    rows = ["t_mono_ns,pitch_deviation_deg,road_roll_deg,projection_allowed,reason"]
    for k in range(20):
        t = 1_000_000_000 + k * 100_000_000
        ok = k < 15
        rows.append(f"{t},{0.1 * k if ok else 3.0},{0.5},{'true' if ok else 'false'},{'' if ok else 'pitch_deviation'}")
    rows.append(f"{1_000_000_000 + 25 * 100_000_000},0,0,true,")  # 0.6 s gap
    (p / "orientation.csv").write_text("\n".join(rows) + "\n")
    tr = AttitudeTrack.from_orientation_run(p)
    a = tr.at(1_050_000_000, -12.0)
    assert a.allowed and abs(a.pitch_deg - (-12.0 + 0.05)) < 1e-9 and a.roll_deg == 0.5
    assert tr.at(2_700_000_000, -12.0).code == "steep_slope_or_pitch_change"
    assert tr.at(3_200_000_000, -12.0).code == "orientation_unavailable"  # gap
    assert tr.at(10, -12.0).code == "orientation_unavailable"
    assert not static_attitude(None, 0.0).allowed


def _sec(ch, w, frame, ok=True, s_rand=0.1, s_stat=0.05):
    return {
        "id": derived_id("wid", RUN, ch, frame),
        "chainage_m": ch,
        "status": "ok" if ok else "rejected",
        "code": None if ok else "edge_out_of_view",
        "width_m": w if ok else None,
        "sigma_random_m": s_rand,
        "sigma_static_m": s_stat,
        "frame_key": ("v", frame),
        "t_mono_ns": int(ch * 1e8),
        "road_segment_id": derived_id("rseg", RUN, 0),
        "confidence": 0.5,
        "surface_width_m": w,
    }


def test_profile_aggregation_and_narrow_sections():
    from margatlas.width.profile import ProfileParams, aggregate, narrow_sections

    secs = []
    for b in range(20):
        w = 4.0 if 8 <= b <= 10 else 7.0
        for f in range(3):
            for k in range(4):  # 4 stations in the same frame: correlated, counted once
                secs.append(_sec(b * 10 + 2 + k, w + 0.02 * f, b * 10 + f))
    secs.append(_sec(205.0, 7.0, 999, ok=False))
    bins = aggregate(secs, ProfileParams())
    assert len(bins) == 21 and bins[-1]["width_m"] is None and bins[-1]["code"] == "edge_out_of_view"
    b0 = bins[0]
    assert b0["frames"] == 3 and abs(b0["width_m"] - 7.02) < 1e-9
    assert b0["sigma_static_m"] == 0.05 and b0["sigma_m"] >= 0.05  # static part does not average down
    ns = narrow_sections(bins, ProfileParams(narrow_threshold_m=5.5))
    kinds = {s["kind"]: s for s in ns}
    assert kinds["below_threshold"]["chainage_start_m"] == 80 and kinds["below_threshold"]["chainage_end_m"] == 110
    assert "local_constriction" in kinds and kinds["local_constriction"]["reference_width_m"] > 6.9
    # an uncertain bin is NOT called narrow
    unc = aggregate([_sec(5, 5.3, 1, s_rand=0.5, s_stat=0.3)], ProfileParams())
    assert not narrow_sections(unc, ProfileParams())


def _prov(status="synthetic"):
    return {
        "data_status": status,
        "producer_module": "processing.width",
        "producer_version": "0",
        "created_utc": "2026-12-19T00:00:00Z",
    }


def _evd():
    return {
        "evidence_id": derived_id("evd", RUN, 1),
        "kind": "record",
        "survey_id": derived_id("svy", RUN, 1),
        "record_id": derived_id("wid", RUN, 9),
    }


def _ws(**kw):
    from margatlas.contracts.derived import WidthSample

    base = dict(
        width_sample_id=derived_id("wid", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        road_segment_id=derived_id("rseg", RUN, 1),
        chainage_m=10.0,
        t_mono_ns=1,
        position=None,
        width_m=6.0,
        width_uncertainty={"value": 0.2, "unit": "m", "kind": "std_dev", "confidence_level": 0.68, "method": "x"},
        method="monocular_ground_plane",
        provenance=_prov(),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=[_evd()],
        scale_source="calibrated_mount_height",
    )
    base.update(kw)
    return WidthSample(**base)


def test_width_contracts():
    from margatlas.contracts.width import NarrowRoadSection

    _ws()
    with pytest.raises(ValidationError):
        _ws(scale_source="none")  # monocular width without metric scale source
    with pytest.raises(ValidationError):
        _ws(rejection_code="edge_out_of_view")
    with pytest.raises(ValidationError):
        _ws(width_m=None)  # null needs a reason (and no uncertainty)
    _ws(width_m=None, width_uncertainty=None, width_unavailable_reason="x", rejection_code="edge_out_of_view")
    with pytest.raises(ValidationError):
        _ws(surface_width_m=5.0)  # surface narrower than carriageway
    with pytest.raises(ValidationError):
        _ws(shoulder_status="not_determined", shoulder_left_m=1.0)
    with pytest.raises(ValidationError):
        _ws(quality_flags=[])  # synthetic without SYNTHETIC_INPUT
    with pytest.raises(ValidationError):
        _ws(measurement_kind="profile_bin", frame_index=3)
    ns = dict(
        narrow_section_id=derived_id("nrs", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        road_segment_ids=[derived_id("rseg", RUN, 1)],
        kind="below_threshold",
        chainage_start_m=10.0,
        chainage_end_m=30.0,
        min_width_m=4.0,
        min_width_uncertainty={"value": 0.2, "unit": "m", "kind": "std_dev", "confidence_level": 0.68, "method": "x"},
        reference_width_m=5.5,
        z_score=1.645,
        width_sample_ids=[derived_id("wid", RUN, 1)],
        provenance=_prov(),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=[_evd()],
    )
    NarrowRoadSection(**ns)
    with pytest.raises(ValidationError):
        NarrowRoadSection(**(ns | {"min_width_m": 6.0}))
    with pytest.raises(ValidationError):
        NarrowRoadSection(**(ns | {"chainage_end_m": 5.0}))


def _ref_csv(path, rows):
    import csv

    from margatlas.width.validation import REF_COLUMNS

    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REF_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({c: "" for c in REF_COLUMNS} | r)


def _ref_row(i, lat, lon, width, **kw):
    return {
        "site_id": f"S{i // 5}",
        "cross_section_label": f"CS{i}",
        "lat_deg": f"{lat:.8f}",
        "lon_deg": f"{lon:.8f}",
        "position_sigma_m": "0.3",
        "reading_1_m": f"{width:.3f}",
        "reading_2_m": f"{width + 0.01:.3f}",
        "instrument": "steel_tape",
        "edge_definition": "carriageway_edge_line_outer",
        "measured_utc": "2027-01-10T04:30:00Z",
        "measured_by_role": "surveyor-A",
        "independent_of_capture": "true",
    } | kw


def test_reference_import_refuses_invalid_rows(tmp_path):
    from margatlas.width.validation import import_references, write_template

    t = write_template(tmp_path / "t.csv")
    with pytest.raises(ValueError, match="example row"):
        import_references(t, tmp_path / "r.jsonl")
    bad = tmp_path / "bad.csv"
    _ref_csv(
        bad,
        [
            _ref_row(0, 13.0, 80.2, 7.0),
            _ref_row(1, 13.0, 80.2, 7.0, independent_of_capture="false"),
            _ref_row(2, 95.0, 80.2, 7.0),
            _ref_row(3, 13.0, 80.2, 7.0, reading_2_m="7.6"),
            _ref_row(4, 13.0, 80.2, 7.0, instrument="eyeball"),
            _ref_row(5, 13.0, 80.2, 7.0, reading_1_m="abc"),
        ],
    )
    with pytest.raises(ValueError) as e:
        import_references(bad, tmp_path / "r.jsonl")
    msg = str(e.value)
    assert "5 invalid row(s)" in msg and "row 3" in msg and "independent_of_capture" in msg
    assert not (tmp_path / "r.jsonl").exists()  # all-or-nothing
    good = tmp_path / "good.csv"
    _ref_csv(good, [_ref_row(0, 13.0, 80.2, 7.0)])
    refs = import_references(good, tmp_path / "r.jsonl")
    assert len(refs) == 1 and abs(refs[0].width_m - 7.005) < 1e-6 and refs[0].width_uncertainty.value > 0.01


# ------------------------------------------------------------------ end-to-end (synthetic package, rendered road)


def _calibs(tmp_path, w, h, f):
    from margatlas.contracts.calibration import MountCalibration
    from margatlas.contracts.capture import CameraIntrinsics, DeviceCalibration

    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    dc = DeviceCalibration(
        calibration_id=derived_id("cal", RUN, "dev"),
        device_manufacturer="SYNTHETIC",
        device_model="SIM",
        camera_id="back",
        intrinsics=CameraIntrinsics(
            width_px=w,
            height_px=h,
            fx_px=f,
            fy_px=f,
            cx_px=w / 2,
            cy_px=h / 2,
            source="checkerboard_calibration",
            reprojection_rms_px=0.3,
        ),
        calibrated_utc=now,
    )
    mc = MountCalibration(
        calibration_id=derived_id("cal", RUN, "mount"),
        device_calibration_id=dc.calibration_id,
        display_rotation_deg=90,
        height_m=1.2,
        sigma_height_m=0.02,
        height_method="measured_tape",
        pitch_deg=-12.0,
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
    return tmp_path / "dev.json", tmp_path / "mount.json"


@pytest.fixture(scope="module")
def width_survey(tmp_path_factory):
    import shutil

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    from margatlas.alignment.pipeline import align_survey
    from margatlas.calibration.survey import orient_survey
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.package.synthetic import generate
    from margatlas.width.pipeline import measure_survey

    tmp = tmp_path_factory.mktemp("width")
    w, h, f = 640, 360, 500.0
    Kp = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])
    pose = CameraPose(1.2, -12.0, 0.0)
    wide = render(RoadScene(7.0, centre=(0.6, 0, 0)), Kp, np.zeros(5), (w, h), pose, seed=11)
    narrow = render(RoadScene(4.0, centre=(0.3, 0, 0), edge_lines=False), Kp, np.zeros(5), (w, h), pose, seed=12)
    dur, fps = 40.0, 10.0
    nfr = int(dur * fps)
    pkg = generate(
        tmp / "pkg",
        seed=43,
        duration_s=dur,
        cruise_mps=8,
        with_video=True,
        video_size=(w, h),
        video_fps=fps,
        video_frame_source=lambda i: wide if i < nfr * 0.55 else narrow,
    )
    runs = tmp / "runs"
    ing = process_survey(pkg, runs, ProcessParams(sample_interval_s=0.5, save_frames=False))
    ali = align_survey(pkg, runs, ingest_run=ing)
    dev, mount = _calibs(tmp, w, h, f)
    ori = orient_survey(pkg, runs, mount)
    out = measure_survey(pkg, ing, ali, dev, mount, runs, orientation_run=ori)
    return {"pkg": pkg, "ing": ing, "ali": ali, "ori": ori, "dev": dev, "mount": mount, "runs": runs, "out": out}


def test_pipeline_end_to_end(width_survey):
    from margatlas.contracts.derived import WidthSample
    from margatlas.contracts.records import validate_jsonl
    from margatlas.contracts.width import NarrowRoadSection

    out = width_survey["out"]
    for name in ("width_samples.jsonl", "width_profile.jsonl", "narrow_sections.jsonl"):
        rep = validate_jsonl(out / name)
        assert rep.valid, (name, rep.issues[:3])
    summ = json.loads((out / "width_summary.json").read_text())
    assert summ["data_status"] == "synthetic" and summ["cross_sections_valid"] > 20, summ
    ws = [WidthSample.model_validate_json(x) for x in (out / "width_samples.jsonl").read_text().splitlines()]
    ok = [s for s in ws if s.width_m is not None]
    assert all("SYNTHETIC_INPUT" in s.quality_flags and "SCALE_UNVERIFIED" in s.quality_flags for s in ws)
    assert all(s.segment_id and s.frame_index is not None and s.mount_calibration_id for s in ok)
    assert all(s.orientation_source == "mount_plus_imu" for s in ok)
    rej = [s for s in ws if s.width_m is None]
    assert all(s.rejection_code and s.width_unavailable_reason for s in rej)
    near = [abs(s.width_m - 7.0) for s in ok if s.width_m > 5.5]
    far = [abs(s.width_m - 4.0) for s in ok if s.width_m <= 5.5]
    assert near and far and np.median(near) < 0.2 and np.median(far) < 0.2
    nar = [NarrowRoadSection.model_validate_json(x) for x in (out / "narrow_sections.jsonl").read_text().splitlines()]
    below = [n for n in nar if n.kind == "below_threshold"]
    assert below and all(3.5 < n.min_width_m < 4.5 for n in below)
    prof = (out / "width_profile.csv").read_text().splitlines()
    assert prof[0].startswith("chainage_start_m") and len(prof) > 5


def test_pipeline_refuses_bad_inputs(width_survey, tmp_path):
    from margatlas.width.pipeline import measure_survey

    s = width_survey
    with pytest.raises(FileExistsError):
        measure_survey(s["pkg"], s["ing"], s["ali"], s["dev"], s["mount"], s["runs"], orientation_run=s["ori"])
    with pytest.raises(ValueError, match="orientation run"):
        measure_survey(s["pkg"], s["ing"], s["ali"], s["dev"], s["mount"], s["runs"])
    with pytest.raises(ValueError, match="alignment"):
        measure_survey(s["pkg"], s["ing"], s["ing"], s["dev"], s["mount"], s["runs"], orientation_run=s["ori"])
    m = json.loads(s["mount"].read_text())
    m2 = tmp_path / "mount2.json"
    m2.write_text(json.dumps(m | {"sigma_pitch_deg": 0.4}))
    with pytest.raises(ValueError, match="different mount calibration"):
        measure_survey(s["pkg"], s["ing"], s["ali"], s["dev"], m2, s["runs"], orientation_run=s["ori"])
    m3 = tmp_path / "mount3.json"
    m3.write_text(json.dumps(m | {"height_m": None, "height_method": "unknown"}))
    from margatlas.width.pipeline import WidthParams

    with pytest.raises(ValueError, match="no metric scale"):
        measure_survey(s["pkg"], s["ing"], s["ali"], s["dev"], m3, s["runs"], params=WidthParams(imu_correction=False))


def test_field_validation_workflow_on_synthetic_survey(width_survey, tmp_path):
    from margatlas.contracts.derived import WidthSample
    from margatlas.width.validation import import_references, validate

    out = width_survey["out"]
    ws = [WidthSample.model_validate_json(x) for x in (out / "width_samples.jsonl").read_text().splitlines()]
    ok = [s for s in ws if s.width_m is not None and s.position is not None]
    rows, picked = [], []
    for s in ok:  # synthetic "field" references at measured cross-sections, true width from the render
        if all(abs(s.chainage_m - p) > 8 for p in picked):
            picked.append(s.chainage_m)
            truth = 7.0 if s.width_m > 5.5 else 4.0
            lon, lat = s.position.coordinates
            rows.append(_ref_row(len(rows), lat, lon, truth))
    assert len(rows) >= 5
    csvp = tmp_path / "refs.csv"
    _ref_csv(csvp, rows)
    refs = import_references(csvp, tmp_path / "refs.jsonl", synthetic=True)
    rep = validate([out], tmp_path / "refs.jsonl", tmp_path / "val", bootstrap=200)
    assert rep["data_status"] == "synthetic" and "NOT a field validation" in rep["what"]
    assert rep["references_with_valid_estimate"] >= 5 and rep["coverage"] > 0.5
    assert rep["per_reference"]["mae_m"] < 0.3
    assert rep["provisional_target"]["status"] == "insufficient_references"  # < 20 references
    assert rep["by_camera_pitch_deg"] and rep["by_camera_abs_roll_deg"]
    assert (tmp_path / "val" / "validation_matches.csv").is_file() and len(refs) == len(rows)
    rep2 = validate([out], tmp_path / "refs.jsonl", tmp_path / "val2", exclude_sites=("S0",), bootstrap=50)
    assert rep2["references"] == len(rows) - min(5, len(rows))
