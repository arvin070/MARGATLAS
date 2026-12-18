"""Stationary mount calibration: checkerboard lying flat on the road in front of the mounted camera.

solvePnP gives the board pose in the camera frame; with the board plane = road plane this yields the camera
height above the road and its pitch/roll/yaw relative to the road (vehicle frame with x forward along the
board's forward axis). The same image provides a *scale check*: board corners are projected back to the road
with the estimated mount and compared with the known square size.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .frames import angles_from_r_vehicle_from_camera
from .intrinsics import Board, detect


@dataclass
class GroundPose:
    height_m: float
    pitch_deg: float
    roll_deg: float
    yaw_deg: float
    reprojection_rms_px: float
    board_distance_m: float
    corners: int


def ground_pose(
    gray: np.ndarray, board: Board, K: np.ndarray, dist: np.ndarray, *, board_forward: str = "rows"
) -> GroundPose:
    """Board convention: lying flat, its row direction (+y_B) pointing AWAY from the vehicle (forward) and its
    column direction (+x_B) to the vehicle's right, unless board_forward='cols'. Raises if not found."""
    c = detect(gray, board)
    if c is None:
        raise ValueError("ground checkerboard not detected")
    ok, mind = corner_spacing_ok(c, board)
    if not ok:
        raise ValueError(
            f"ground board too foreshortened (adjacent corners {mind:.1f} px apart): move it closer or use larger squares"
        )
    pose = _solve(c, board, K, dist, board_forward)
    if abs(pose.yaw_deg) > 90:
        # corner order came back rotated 180 deg (detector ordering is not guaranteed); the workflow places the
        # board ahead of the vehicle with rows forward, so the solution facing the board is the valid one
        pose = _solve(c[::-1].copy(), board, K, dist, board_forward)
    return pose


def _solve(c: np.ndarray, board: Board, K: np.ndarray, dist: np.ndarray, board_forward: str) -> GroundPose:
    objp = board.object_points()
    ok, rvec, tvec = cv2.solvePnP(objp, c, K, dist, flags=cv2.SOLVEPNP_IPPE)
    if not ok:
        raise ValueError("solvePnP failed")
    rvec, tvec = cv2.solvePnPRefineLM(objp, c, K, dist, rvec, tvec)
    proj, _ = cv2.projectPoints(objp, rvec, tvec, K, dist)
    rms = float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - c.reshape(-1, 2)) ** 2, axis=1))))
    R_cb, _ = cv2.Rodrigues(rvec)  # board -> camera
    # board frame -> vehicle-like ground frame G: x_G forward, y_G left, z_G up
    if board_forward == "rows":
        R_gb = np.array([[0, 1, 0], [-1, 0, 0], [0, 0, 1]], float)  # x_B (right) -> -y_G ; y_B (forward) -> x_G
    else:
        R_gb = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]], float)
    # z_B must point up (towards the camera); flip if the board's z points down
    cam_in_board = -R_cb.T @ tvec.ravel()
    if cam_in_board[2] < 0:
        R_gb = R_gb @ np.diag([1, -1, -1])
        cam_in_board = np.diag([1, -1, -1]) @ cam_in_board
    R_gc = R_gb @ R_cb.T  # camera -> ground
    cam_g = R_gb @ (-R_cb.T @ tvec.ravel())
    pitch, roll, yaw = angles_from_r_vehicle_from_camera(R_gc)
    return GroundPose(float(cam_g[2]), pitch, roll, yaw, rms, float(np.linalg.norm(tvec)), len(objp))


@dataclass
class ScaleCheck:
    square_m: float
    measured_mean_m: float
    error_mean_pct: float
    error_max_pct: float
    pairs: int
    passed: bool


def scale_check(corner_ground_xy: np.ndarray, board: Board, max_error_pct: float = 2.0) -> ScaleCheck:
    """Compare distances between adjacent projected corners (N,2 in metres, board order) with the square size."""
    g = corner_ground_xy.reshape(board.rows, board.cols, 2)
    d = np.concatenate(
        [np.linalg.norm(np.diff(g, axis=1), axis=2).ravel(), np.linalg.norm(np.diff(g, axis=0), axis=2).ravel()]
    )
    err = (d / board.square_m - 1) * 100
    return ScaleCheck(
        board.square_m,
        float(d.mean()),
        float(err.mean()),
        float(np.abs(err).max()),
        int(len(d)),
        bool(abs(err.mean()) <= max_error_pct and np.abs(err).max() <= 3 * max_error_pct),
    )


def corner_spacing_ok(corners: np.ndarray, board: Board, min_px: float = 6.0) -> tuple[bool, float]:
    """Smallest distance (px) between adjacent detected corners. Strongly foreshortened boards (far away on
    the road) give unreliable sub-pixel corners; below min_px the detection must not be used."""
    g = corners.reshape(board.rows, board.cols, 2)
    d = np.concatenate(
        [np.linalg.norm(np.diff(g, axis=1), axis=2).ravel(), np.linalg.norm(np.diff(g, axis=0), axis=2).ravel()]
    )
    m = float(d.min())
    return m >= min_px, m
