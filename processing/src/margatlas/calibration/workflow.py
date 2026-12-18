"""Calibration workflows and the local calibration store.

    <data_dir>/calibrations/<cal_id>/device_calibration.json   DeviceCalibration (intrinsics)
    <data_dir>/calibrations/<cal_id>/intrinsics_report.json    IntrinsicsReport (residuals, coverage, grade)
    <data_dir>/calibrations/<cal_id>/mount_calibration.json    MountCalibration (height, pitch/roll, scale check)

Calibration IDs are deterministic (hash of input file hashes + parameters), so repeating a calibration with
the same inputs reproduces the same ID and numbers.

Stationary mount workflow (vehicle parked on level ground, engine off, phone in its mount):
1. measure camera height (lens centre to road) with a tape;
2. lay the checkerboard flat on the road in front of the vehicle, rows pointing forward; capture a frame;
3. optionally record a short stationary package with the capture app (IMU reference attitude);
4. move the board to a different place on the road (e.g. further ahead and to one side); capture again:
   this second image is the INDEPENDENT physical scale check;
5. run ``margatlas calibrate mount``.
"""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from ..contracts.calibration import IntrinsicsReport, MountCalibration, ScaleCheckResult
from ..contracts.capture import CameraIntrinsics, DeviceCalibration
from ..contracts.common import _b32
from ..package.validate import sha256_file
from .frames import camera_angles_from_gravity, r_vehicle_from_camera
from .ground import corner_spacing_ok, ground_pose, scale_check
from .intrinsics import Board, calibrate, detect, frames_from_images, frames_from_video
from .projection import GroundProjector, MountState


def _cal_id(*parts: str) -> str:
    return "cal_" + _b32(hashlib.sha256("\x1f".join(parts).encode()).digest()[:17])


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _write(path: Path, model) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(model.model_dump(mode="json"), indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_intrinsics(
    store: Path,
    board: Board,
    *,
    images: list[Path] | None = None,
    video: Path | None = None,
    every_s: float = 0.5,
    manufacturer: str = "unknown",
    model: str = "unknown",
    camera_id: str = "back",
) -> Path:
    if (images is None) == (video is None):
        raise ValueError("give either images or a video")
    inputs = {p.name: sha256_file(p) for p in (images or [video])}
    params = f"{board.cols}x{board.rows}@{board.square_m}|every={every_s}|{manufacturer}|{model}|{camera_id}"
    cid = _cal_id("intrinsics", json.dumps(inputs, sort_keys=True), params)
    frames = frames_from_images(images) if images else frames_from_video(video, every_s)
    r = calibrate(frames, board)
    K, d = r.K, r.dist
    dc = DeviceCalibration(
        calibration_id=cid,
        device_manufacturer=manufacturer,
        device_model=model,
        camera_id=camera_id,
        intrinsics=CameraIntrinsics(
            width_px=r.width_px,
            height_px=r.height_px,
            fx_px=float(K[0, 0]),
            fy_px=float(K[1, 1]),
            cx_px=float(K[0, 2]),
            cy_px=float(K[1, 2]),
            distortion_model="brown_conrady_k1k2p1p2k3",
            distortion=[float(x) for x in d],
            source="checkerboard_calibration",
            reprojection_rms_px=round(r.rms_px, 4),
        ),
        calibrated_utc=_now(),
        method_notes=f"OpenCV calibrateCamera, {r.views_used} views from {'video' if video else 'images'}; grade {r.grade}",
    )
    rep = IntrinsicsReport(
        calibration_id=cid,
        source="video" if video else "images",
        board={"cols": board.cols, "rows": board.rows, "square_m": board.square_m},
        width_px=r.width_px,
        height_px=r.height_px,
        rms_px=round(r.rms_px, 4),
        per_view_rms_px={k: round(v, 4) for k, v in r.per_view_rms_px.items()},
        views_used=r.views_used,
        views_rejected=r.views_rejected,
        coverage_fraction=round(r.coverage_fraction, 4),
        std_intrinsics={k: round(v, 6) for k, v in r.std_intrinsics.items()},
        grade=r.grade,
        grade_reasons=r.grade_reasons,
        input_sha256=inputs,
    )
    out = store / cid
    _write(out / "device_calibration.json", dc)
    _write(out / "intrinsics_report.json", rep)
    return out


def load_device_calibration(path: Path) -> DeviceCalibration:
    path = Path(path)
    p = path / "device_calibration.json" if path.is_dir() else path
    return DeviceCalibration.model_validate_json(p.read_text())


def k_dist(dc: DeviceCalibration) -> tuple[np.ndarray, np.ndarray]:
    i = dc.intrinsics
    K = np.array([[i.fx_px, 0, i.cx_px], [0, i.fy_px, i.cy_px], [0, 0, 1.0]])
    d = np.array(i.distortion if i.distortion else [0.0] * 5, float)
    return K, d


def imu_rest_attitude(pkg: Path, display_rotation_deg: int, max_std: float = 0.1) -> tuple[float, float, int]:
    """Camera pitch/roll vs gravity from accelerometer samples before recording_start + first 2 s.
    Raises if the phone was not at rest (std of magnitude > max_std m/s^2)."""
    ev = {}
    with (pkg / "events.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            ev.setdefault(r["event"], int(r["t_mono_ns"]))
    t1 = ev.get("recording_start", 0) + 2_000_000_000
    acc = []
    with (pkg / "imu.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            if r["sensor"] == "accelerometer" and int(r["t_mono_ns"]) <= t1:
                acc.append((float(r["x"]), float(r["y"]), float(r["z"])))
    a = np.array(acc)
    if len(a) < 50:
        raise ValueError(f"only {len(a)} accelerometer samples in the rest window")
    if np.linalg.norm(a, axis=1).std() > max_std:
        raise ValueError("phone was not at rest in the reference window (accelerometer magnitude varies)")
    p, r = camera_angles_from_gravity(np.median(a, axis=0), display_rotation_deg)
    return p, r, len(a)


def run_mount(
    store: Path,
    device_cal: Path,
    *,
    display_rotation_deg: int = 90,
    board: Board | None = None,
    ground_image: Path | None = None,
    scale_image: Path | None = None,
    tape_height_m: float | None = None,
    tape_sigma_m: float = 0.01,
    rest_package: Path | None = None,
    lateral_offset_m: float = 0.0,
) -> Path:
    dc = load_device_calibration(device_cal)
    K, d = k_dist(dc)
    notes: list[str] = []
    reasons: list[str] = []
    grade = "good"

    def lower(to, why):
        nonlocal grade
        order = ["good", "acceptable", "poor"]
        grade = to if order.index(to) > order.index(grade) else grade
        reasons.append(f"[{to}] {why}")

    pose = None
    if ground_image is not None:
        if board is None:
            raise ValueError("--board/--square required with a ground image")
        g = cv2.imread(str(ground_image), cv2.IMREAD_GRAYSCALE)
        if g is None:
            raise ValueError(f"cannot read {ground_image}")
        if (g.shape[1], g.shape[0]) != (dc.intrinsics.width_px, dc.intrinsics.height_px):
            raise ValueError("ground image resolution differs from the intrinsic calibration")
        pose = ground_pose(g, board, K, d)
        if pose.reprojection_rms_px > 1.0:
            lower("acceptable", f"ground-board PnP RMS {pose.reprojection_rms_px:.2f} px > 1")
    rest = None
    if rest_package is not None:
        rest = imu_rest_attitude(rest_package, display_rotation_deg)
    # height
    if tape_height_m is not None:
        height, sig_h = tape_height_m, tape_sigma_m
        method_h = "tape_checked_by_pnp" if pose else "measured_tape"
    elif pose is not None:
        height, sig_h, method_h = pose.height_m, 0.02, "ground_board_pnp"
        notes.append("height from PnP only (no tape measurement); sigma 0.02 m assumed")
    else:
        height, sig_h, method_h = None, None, "unknown"
        lower("poor", "no mount height: metric projection impossible")
    tape_minus = None
    if pose is not None and tape_height_m is not None:
        tape_minus = tape_height_m - pose.height_m
        if abs(tape_minus) > 0.05:
            lower("poor", f"tape and PnP heights disagree by {tape_minus * 100:.1f} cm (> 5 cm)")
        elif abs(tape_minus) > 0.02:
            lower("acceptable", f"tape and PnP heights disagree by {tape_minus * 100:.1f} cm")
    # orientation
    yaw = None
    if pose is not None:
        pitch, roll, yaw = pose.pitch_deg, pose.roll_deg, pose.yaw_deg
        method_o = "ground_board_pnp"
        f = float(K[0, 0])
        sig_o = max(0.1, float(np.degrees(pose.reprojection_rms_px / f)) * 5)
        notes.append(
            "yaw from the board's forward axis: valid only if the board rows were aligned with the vehicle axis"
        )
    elif rest is not None:
        pitch, roll = rest[0], rest[1]
        method_o, sig_o = "imu_gravity_at_rest", 0.5
        notes.append("orientation from gravity: assumes the vehicle stood on level ground")
        lower("acceptable", "orientation from IMU gravity only (level-ground assumption)")
    else:
        pitch = roll = None
        method_o, sig_o = "unknown", None
        lower("poor", "no orientation (neither ground board nor stationary IMU)")
    imu_minus = rest[0] - pose.pitch_deg if (rest is not None and pose is not None) else None
    if imu_minus is not None and abs(imu_minus) > 1.5:
        reasons.append(
            f"[note] IMU-vs-board pitch differs by {imu_minus:.1f} deg (ground not level, or board not flat)"
        )
    # independent scale check
    sc = None
    verified = False
    if scale_image is not None and height is not None and pitch is not None and board is not None:
        if ground_image is not None and sha256_file(scale_image) == sha256_file(ground_image):
            notes.append("scale image identical to the pose image: not an independent check, scale not verified")
        si = cv2.imread(str(scale_image), cv2.IMREAD_GRAYSCALE)
        c = detect(si, board) if si is not None else None
        spacing_ok, mind = corner_spacing_ok(c, board) if c is not None else (False, 0.0)
        if c is None:
            lower("acceptable", "scale-check board not detected")
        elif not spacing_ok:
            lower("acceptable", f"scale-check board too foreshortened ({mind:.1f} px corner spacing): check not used")
        else:
            gp = GroundProjector(K, d, MountState(height, pitch, roll, yaw or 0.0, lateral_offset_m))
            pts = [gp.project(float(x), float(y)) for x, y in c.reshape(-1, 2)]
            if any(p.status != "ok" for p in pts):
                lower("acceptable", "some scale-check corners not projectable (too far or near horizon)")
            else:
                s = scale_check(np.array([[p.x_m, p.y_m] for p in pts]), board)
                sc = ScaleCheckResult(
                    square_m=s.square_m,
                    measured_mean_m=round(s.measured_mean_m, 5),
                    error_mean_pct=round(s.error_mean_pct, 3),
                    error_max_pct=round(s.error_max_pct, 3),
                    pairs=s.pairs,
                    passed=s.passed,
                )
                independent = ground_image is None or sha256_file(scale_image) != sha256_file(ground_image)
                verified = s.passed and independent
                if not s.passed:
                    lower("poor", f"scale check failed: mean {s.error_mean_pct:+.2f} %, max {s.error_max_pct:.2f} %")
    if not verified:
        lower("acceptable" if grade == "good" else grade, "physical scale not verified by an independent check")
    if not reasons:
        reasons.append("no issue detected")
    inputs = (
        [dc.calibration_id, display_rotation_deg, tape_height_m, lateral_offset_m]
        + [sha256_file(p) if p else None for p in (ground_image, scale_image)]
        + [sha256_file(rest_package / "manifest.json") if rest_package else None]
    )
    cid = _cal_id("mount", json.dumps(inputs, default=str))
    R = r_vehicle_from_camera(pitch, roll, yaw or 0.0).ravel().tolist() if pitch is not None else None
    mc = MountCalibration(
        calibration_id=cid,
        device_calibration_id=dc.calibration_id,
        display_rotation_deg=display_rotation_deg,
        height_m=None if height is None else round(height, 4),
        sigma_height_m=sig_h,
        height_method=method_h,
        pitch_deg=None if pitch is None else round(pitch, 4),
        roll_deg=None if roll is None else round(roll, 4),
        yaw_deg=None if yaw is None else round(yaw, 4),
        sigma_pitch_deg=sig_o,
        sigma_roll_deg=sig_o,
        orientation_method=method_o,
        lateral_offset_m=lateral_offset_m,
        R_vehicle_from_camera=None if R is None else [round(x, 8) for x in R],
        reference_gravity_pitch_deg=None if rest is None else round(rest[0], 4),
        reference_gravity_roll_deg=None if rest is None else round(rest[1], 4),
        ground_pnp_rms_px=None if pose is None else round(pose.reprojection_rms_px, 4),
        tape_minus_pnp_height_m=None if tape_minus is None else round(tape_minus, 4),
        imu_minus_pnp_pitch_deg=None if imu_minus is None else round(imu_minus, 4),
        scale_check=sc,
        scale_verified=verified,
        grade=grade,
        grade_reasons=reasons,
        calibrated_utc=_now(),
        notes=notes,
    )
    out = store / cid
    _write(out / "mount_calibration.json", mc)
    (out / "device_calibration_ref.txt").write_text(str(Path(device_cal).resolve()) + "\n")
    return out


def load_projector(device_cal: Path, mount_cal: Path, **kw) -> tuple[GroundProjector, MountCalibration]:
    dc = load_device_calibration(device_cal)
    mount_cal = Path(mount_cal)
    p = mount_cal / "mount_calibration.json" if mount_cal.is_dir() else mount_cal
    mc = MountCalibration.model_validate_json(p.read_text())
    if mc.device_calibration_id != dc.calibration_id:
        raise ValueError("mount calibration was made with a different device calibration")
    K, d = k_dist(dc)
    ms = MountState(
        mc.height_m,
        mc.pitch_deg,
        mc.roll_deg,
        mc.yaw_deg or 0.0,
        mc.lateral_offset_m,
        mc.sigma_height_m or 0.02,
        mc.sigma_pitch_deg or 0.5,
        mc.sigma_roll_deg or 0.5,
        0.5,
        mc.scale_verified,
    )
    return GroundProjector(K, d, ms, **kw), mc
