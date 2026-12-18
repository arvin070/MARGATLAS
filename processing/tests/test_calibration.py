"""M05 tests: frames, intrinsics, distortion, ground-board mount calibration, scale check, orientation, projection."""

import json
import shutil

import cv2
import numpy as np
import pytest

from margatlas.calibration.frames import (
    angles_from_r_vehicle_from_camera,
    camera_angles_from_gravity,
    r_device_from_camera,
    r_vehicle_from_camera,
)
from margatlas.calibration.ground import ground_pose, scale_check
from margatlas.calibration.intrinsics import Board, calibrate, detect, scale_profile, undistort_points
from margatlas.calibration.orientation import G, complementary_filter
from margatlas.calibration.projection import GroundProjector, MountState, ProjectionLimits
from margatlas.calibration.render import ground_board_pose, look_at_board, render_board
from margatlas.calibration.survey import orient_survey
from margatlas.calibration.workflow import imu_rest_attitude, load_projector, run_intrinsics, run_mount
from margatlas.contracts.calibration import IntrinsicsReport, MountCalibration
from margatlas.contracts.capture import DeviceCalibration
from margatlas.package.synthetic import generate

K = np.array([[700.0, 0, 322], [0, 700, 238], [0, 0, 1]])
DIST = np.array([-0.18, 0.05, 0.0005, -0.0003, 0.0])
SIZE = (640, 480)
CAL_BOARD = Board(9, 6, 0.03)
GROUND_BOARD = Board(9, 6, 0.10)
TRUE_MOUNT = (1.10, -25.0, 1.5, 0.8)  # height, pitch, roll, yaw (board must be fully in view)


@pytest.fixture(scope="module")
def views():
    rng = np.random.default_rng(0)
    out = []
    for i in range(16):
        R, t = look_at_board(
            CAL_BOARD,
            rng.uniform(0.35, 0.6),
            rng.uniform(-30, 30),
            rng.uniform(-30, 30),
            rng.uniform(-15, 15),
            (rng.uniform(-0.08, 0.08), rng.uniform(-0.06, 0.06)),
        )
        out.append((f"v{i:02d}", render_board(K, DIST, SIZE, R, t, CAL_BOARD, 2, i)))
    return out


@pytest.fixture(scope="module")
def ground_imgs():
    h, p, r, y = TRUE_MOUNT
    R, t = ground_board_pose(h, p, r, y, (1.6, 0.45))
    g = render_board(K, DIST, SIZE, R, t, GROUND_BOARD, 2, 50)
    R2, t2 = ground_board_pose(h, p, r, y, (1.3, 0.3))
    s = render_board(K, DIST, SIZE, R2, t2, GROUND_BOARD, 2, 51)
    return g, s


# ------------------------------------------------------------------ frames / conventions


@pytest.mark.parametrize("p,r,y", [(-8, 0, 0), (-12, 4, 2), (10, -15, -5), (0, 0, 0)])
def test_vehicle_camera_rotation_round_trip(p, r, y):
    R = r_vehicle_from_camera(p, r, y)
    assert np.allclose(R.T @ R, np.eye(3)) and np.isclose(np.linalg.det(R), 1)
    assert np.allclose(angles_from_r_vehicle_from_camera(R), (p, r, y), atol=1e-9)


def test_level_camera_axes():
    R = r_vehicle_from_camera(0, 0, 0)
    assert np.allclose(R @ [0, 0, 1], [1, 0, 0])  # optical axis forward
    assert np.allclose(R @ [1, 0, 0], [0, -1, 0])  # image right = vehicle right (-y)
    assert np.allclose(R @ [0, 1, 0], [0, 0, -1])  # image down = vehicle down


def test_device_camera_frames_and_kotlin_consistency():
    for rot in (0, 90, 180, 270):
        R = r_device_from_camera(rot)
        assert np.isclose(np.linalg.det(R), 1) and np.allclose(
            R @ [0, 0, 1], [0, 0, -1]
        )  # rear camera looks along -z_D
    # same cases as mobile CoreTest (MountGeometry): level landscape, pitch -10, roll +5 (rotation 90 and 270)
    assert np.allclose(camera_angles_from_gravity([9.81, 0, 0], 90), (0, 0), atol=1e-9)
    t = np.radians(10)
    assert np.allclose(camera_angles_from_gravity([9.81 * np.cos(t), 0, 9.81 * np.sin(t)], 90), (-10, 0), atol=1e-9)
    t = np.radians(5)
    assert np.allclose(camera_angles_from_gravity([9.81 * np.cos(t), -9.81 * np.sin(t), 0], 90), (0, 5), atol=1e-9)
    assert np.allclose(camera_angles_from_gravity([-9.81 * np.cos(t), 9.81 * np.sin(t), 0], 270), (0, 5), atol=1e-9)
    with pytest.raises(ValueError):
        r_device_from_camera(45)


# ------------------------------------------------------------------ intrinsics and distortion


def test_intrinsic_calibration_recovers_truth(views):
    r = calibrate(views, CAL_BOARD)
    assert r.views_used >= 14 and r.rms_px < 0.3
    assert r.K[0, 0] == pytest.approx(700, rel=0.005) and r.K[1, 1] == pytest.approx(700, rel=0.005)
    assert abs(r.K[0, 2] - 322) < 2 and abs(r.K[1, 2] - 238) < 2
    assert r.dist[0] == pytest.approx(-0.18, abs=0.01)
    assert r.grade in ("good", "acceptable")


def test_too_few_views_and_resolution_mismatch(views):
    with pytest.raises(ValueError, match="at least 3 views"):
        calibrate(views[:2], CAL_BOARD)
    mixed = views[:12] + [("small", cv2.resize(views[12][1], (320, 240)))]
    r = calibrate(mixed, CAL_BOARD)
    assert any("resolution differs" in x for x in r.views_rejected)
    r2 = calibrate(views[:6], CAL_BOARD)
    assert r2.grade == "poor" and any("usable views" in x for x in r2.grade_reasons)


def test_undistort_round_trip():
    pts = np.array([[10.0, 20.0, 1.0], [-0.1, 0.05, 1.0], [0.3, -0.2, 1.0]])
    px, _ = cv2.projectPoints(pts.reshape(-1, 1, 3), np.zeros(3), np.zeros(3), K, DIST)
    nrm = undistort_points(px.reshape(-1, 2), K, DIST)
    assert np.allclose(nrm[1:], pts[1:, :2], atol=1e-6)


def test_resolution_profiles():
    K2 = scale_profile(K, (640, 480), (1280, 960))
    assert K2[0, 0] == pytest.approx(1400) and K2[0, 2] == pytest.approx((322 + 0.5) * 2 - 0.5)
    with pytest.raises(ValueError, match="aspect ratio"):
        scale_profile(K, (640, 480), (1280, 720))


# ------------------------------------------------------------------ ground board, scale


def test_ground_pose_recovers_mount(ground_imgs):
    pose = ground_pose(ground_imgs[0], GROUND_BOARD, K, DIST)
    h, p, r, y = TRUE_MOUNT
    assert pose.height_m == pytest.approx(h, abs=0.01)
    assert pose.pitch_deg == pytest.approx(p, abs=0.2) and pose.roll_deg == pytest.approx(r, abs=0.2)
    assert pose.yaw_deg == pytest.approx(y, abs=0.3) and pose.reprojection_rms_px < 0.5


def test_ground_pose_foreshortened_board_rejected():
    h, p, r, y = TRUE_MOUNT
    R, t = ground_board_pose(h, p, r, y, (6.0, 0.0))
    img = render_board(K, DIST, SIZE, R, t, GROUND_BOARD, 2, 9)
    with pytest.raises(ValueError, match="foreshortened|not detected"):
        ground_pose(img, GROUND_BOARD, K, DIST)


def test_known_reference_measurement_and_wrong_height_fails(ground_imgs):
    """Known reference: 0.10 m squares on the road, measured through the projection (synthetic)."""
    h, p, r, y = TRUE_MOUNT
    c = detect(ground_imgs[1], GROUND_BOARD).reshape(-1, 2)
    good = GroundProjector(K, DIST, MountState(h, p, r, y))
    xy = np.array([[q.x_m, q.y_m] for q in (good.project(*pt) for pt in c)])
    s = scale_check(xy, GROUND_BOARD)
    assert s.passed and abs(s.error_mean_pct) < 1.0
    wrong = GroundProjector(K, DIST, MountState(h * 1.08, p, r, y))  # 8 % height error -> ~8 % scale error
    xy2 = np.array([[q.x_m, q.y_m] for q in (wrong.project(*pt) for pt in c)])
    s2 = scale_check(xy2, GROUND_BOARD)
    assert not s2.passed and s2.error_mean_pct == pytest.approx(8, abs=1.5)


# ------------------------------------------------------------------ projection


def test_projection_round_trip_and_analytic_row():
    Kf = np.array([[1400.0, 0, 960], [0, 1400, 540], [0, 0, 1]])
    gp = GroundProjector(Kf, np.zeros(5), MountState(1.1, -8.0, 0.0))
    for x, y in [(5, 0), (10, 1.5), (20, -2)]:
        q = gp.project(*gp.to_pixel(x, y))
        assert q.status == "ok" and q.x_m == pytest.approx(x, abs=1e-6) and q.y_m == pytest.approx(y, abs=1e-6)
    v_expected = 540 + 1400 * np.tan(np.radians(np.degrees(np.arctan(1.1 / 10)) - 8))
    assert gp.to_pixel(10, 0)[1] == pytest.approx(v_expected, abs=1e-6)
    a, b = gp.project(*gp.to_pixel(5, 0)), gp.project(*gp.to_pixel(20, 0))
    assert b.sigma_x_m > 4 * a.sigma_x_m  # uncertainty grows ~ range^2
    assert a.metric_status == "unverified_scale"


def test_projection_rejections():
    m = MountState(1.1, -8.0, 0.0)
    assert GroundProjector(None, None, m).project(320, 400).reason.startswith("no camera intrinsics")
    assert "height unknown" in GroundProjector(K, DIST, MountState(None, -8, 0)).project(320, 400).reason
    gp = GroundProjector(K, DIST, m)
    assert "horizon" in gp.project(320, 150).reason  # above the horizon
    assert "roll" in gp.project(320, 400, roll_deg=25).reason
    assert "slope" in gp.project(320, 400, slope_deg=7).reason
    assert "unknown" in GroundProjector(K, DIST, m, ProjectionLimits(require_slope=True)).project(320, 400).reason
    far = gp.project(*gp.to_pixel(28, 0))
    assert far.status == "rejected" and (
        "uncertainty" in far.reason or "range" in far.reason or "horizon" in far.reason
    )
    assert "extreme pitch" in GroundProjector(K, DIST, MountState(1.1, -40, 0)).project(320, 400).reason


# ------------------------------------------------------------------ orientation


def _imu(n, rate, up_fn, w_fn, acc_lin_fn=lambda t: np.zeros(3), noise=0.02, seed=0):
    rng = np.random.default_rng(seed)
    t = (np.arange(n) * 1e9 / rate).astype(np.int64)
    acc = np.array([G * up_fn(ti / 1e9) + acc_lin_fn(ti / 1e9) for ti in t]) + rng.normal(0, noise, (n, 3))
    gyr = np.array([w_fn(ti / 1e9) for ti in t]) + rng.normal(0, 0.002, (n, 3))
    return t, acc, t + 1000, gyr


def test_static_tilt_recovered():
    th = np.radians(12)
    up = np.array([np.cos(th), 0, np.sin(th)])
    t, a, tg, g = _imu(500, 100, lambda s: up, lambda s: np.zeros(3))
    tr = complementary_filter(t, a, tg, g)
    p, r = tr.camera_angles(90)
    assert np.median(p[-100:]) == pytest.approx(-12, abs=0.3) and abs(np.median(r[-100:])) < 0.3
    assert np.abs(tr.linear_acc_dev[-100:]).mean() < 0.05


def test_rotation_tracked_and_dynamic_acceleration_gated():
    # device rolls (camera roll) at 5 deg/s about the camera optical axis (-z_D) for 4 s while braking 3 m/s^2
    omega = np.radians(5.0)

    def up(s):
        a = omega * min(s, 4.0)
        return np.array([np.cos(a), -np.sin(a), 0.0])

    def w(s):
        return np.array([0.0, 0.0, omega if s < 4.0 else 0.0])  # rotation about +z_D by angle a: up turns towards -y_D

    def brake(s):
        return (
            np.array([0, 0, 3.0]) if 1.0 <= s < 3.0 else np.zeros(3)
        )  # along -z_D... specific force along optical axis

    t, a, tg, g = _imu(600, 100, up, w, brake)
    tr = complementary_filter(t, a, tg, g)
    p, r = tr.camera_angles(90)
    k = int(2.5 * 100)
    true_roll = np.degrees(omega * 2.5)
    acc_only = camera_angles_from_gravity(a[k], 90)
    assert abs(r[k] - true_roll) < 1.0
    assert abs(acc_only[0]) > 15  # accelerometer-only tilt is badly biased by braking
    assert abs(p[k]) < 1.0  # the filter is not (direction gate + gyro integration)
    assert not tr.accel_used[k]
    assert tr.linear_acc_dev[k][2] == pytest.approx(3.0, abs=0.5)


# ------------------------------------------------------------------ workflow + store + survey orientation


@pytest.fixture(scope="module")
def store(tmp_path_factory, views, ground_imgs):
    root = tmp_path_factory.mktemp("m05")
    d = root / "imgs"
    d.mkdir()
    for name, img in views:
        cv2.imwrite(str(d / f"{name}.png"), img)
    gi, si = root / "ground.png", root / "scale.png"
    cv2.imwrite(str(gi), ground_imgs[0])
    cv2.imwrite(str(si), ground_imgs[1])
    dev = run_intrinsics(
        root / "cal", CAL_BOARD, images=sorted(d.glob("*.png")), manufacturer="SYNTHETIC", model="RENDER"
    )
    return root, dev, gi, si


def test_intrinsics_store_and_determinism(store):
    root, dev, _, _ = store
    dc = DeviceCalibration.model_validate_json((dev / "device_calibration.json").read_text())
    rep = IntrinsicsReport.model_validate_json((dev / "intrinsics_report.json").read_text())
    assert dc.intrinsics.source == "checkerboard_calibration" and dc.intrinsics.reprojection_rms_px == rep.rms_px
    again = run_intrinsics(
        root / "cal2", CAL_BOARD, images=sorted((root / "imgs").glob("*.png")), manufacturer="SYNTHETIC", model="RENDER"
    )
    assert again.name == dev.name
    assert json.loads((again / "intrinsics_report.json").read_text())["rms_px"] == rep.rms_px


def test_mount_workflow_verified_scale(store):
    root, dev, gi, si = store
    m = run_mount(root / "cal", dev, board=GROUND_BOARD, ground_image=gi, scale_image=si, tape_height_m=1.10)
    mc = MountCalibration.model_validate_json((m / "mount_calibration.json").read_text())
    assert mc.scale_verified and mc.scale_check.passed and mc.height_method == "tape_checked_by_pnp"
    assert mc.pitch_deg == pytest.approx(TRUE_MOUNT[1], abs=0.3) and abs(mc.tape_minus_pnp_height_m) < 0.02
    gp, _ = load_projector(dev, m)
    assert gp.project(320, 420).metric_status == "verified_scale"


def test_mount_workflow_not_independent_or_incomplete(store):
    root, dev, gi, _ = store
    same = run_mount(root / "cal", dev, board=GROUND_BOARD, ground_image=gi, scale_image=gi, tape_height_m=1.10)
    mc = MountCalibration.model_validate_json((same / "mount_calibration.json").read_text())
    assert not mc.scale_verified and any("not an independent check" in n for n in mc.notes)
    bare = run_mount(root / "cal", dev, tape_height_m=1.05)
    mb = MountCalibration.model_validate_json((bare / "mount_calibration.json").read_text())
    assert mb.grade == "poor" and mb.orientation_method == "unknown" and mb.pitch_deg is None
    gp, _ = load_projector(dev, bare)
    assert gp.project(320, 420).reason == "camera pitch/roll unknown"


def test_mount_from_imu_rest_and_survey_orientation(store, tmp_path):
    root, dev, _, _ = store
    pkg = generate(tmp_path / "pkg", seed=31, duration_s=40)
    p, r, n = imu_rest_attitude(pkg, 90)
    assert abs(p) < 1.0 and abs(r) < 1.0 and n > 50  # synthetic phone level in landscape
    m = run_mount(root / "cal", dev, rest_package=pkg, tape_height_m=1.0)
    mc = MountCalibration.model_validate_json((m / "mount_calibration.json").read_text())
    assert mc.orientation_method == "imu_gravity_at_rest" and mc.reference_gravity_pitch_deg is not None
    run = orient_survey(pkg, tmp_path / "runs", m)
    s = json.loads((run / "orientation_summary.json").read_text())
    assert 0 < s["projection_allowed_fraction"] <= 1 and s["samples"] > 1000
    rows = (run / "orientation.csv").read_text().splitlines()
    assert rows[0].startswith("t_mono_ns,camera_pitch_vs_gravity_deg") and len(rows) > 100


def test_projector_refuses_mismatched_calibrations(store, tmp_path):
    root, dev, gi, si = store
    m = run_mount(root / "cal", dev, board=GROUND_BOARD, ground_image=gi, scale_image=si, tape_height_m=1.10)
    other = tmp_path / "dev2"
    shutil.copytree(dev, other)
    j = json.loads((other / "device_calibration.json").read_text())
    j["calibration_id"] = "cal_" + "1" * 26
    (other / "device_calibration.json").write_text(json.dumps(j))
    with pytest.raises(ValueError, match="different device calibration"):
        load_projector(other, m)
