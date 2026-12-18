"""SYNTHETIC checkerboard image renderer with exact pinhole + Brown-Conrady distortion (tests only).

For every output pixel the ray is undistorted, intersected with the board plane and shaded by the board
pattern (2x2 supersampling for anti-aliased edges). Ground truth is therefore known exactly.
"""

from __future__ import annotations

import cv2
import numpy as np

from .intrinsics import Board


def render_board(
    K: np.ndarray,
    dist: np.ndarray,
    size: tuple[int, int],
    R_cb: np.ndarray,
    t_cb: np.ndarray,
    board: Board,
    noise_sigma: float = 0.0,
    seed: int = 0,
) -> np.ndarray:
    """R_cb, t_cb: board -> camera (X_c = R X_b + t). Board drawn with a one-square white margin."""
    w, h = size
    ss = 2
    us, vs = np.meshgrid((np.arange(w * ss) + 0.5) / ss - 0.5, (np.arange(h * ss) + 0.5) / ss - 0.5)
    pts = np.column_stack([us.ravel(), vs.ravel()]).astype(np.float64)
    nrm = cv2.undistortPoints(
        pts.reshape(-1, 1, 2), K, dist, criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, 1e-9)
    ).reshape(-1, 2)
    rays = np.column_stack([nrm, np.ones(len(nrm))])  # camera frame
    # intersect with board plane z_b = 0: X_b = R^T (s*ray - t); z_b = 0 -> s = (R^T t)_z / (R^T ray)_z
    Rt = R_cb.T
    rb = rays @ Rt.T
    tb = Rt @ t_cb.ravel()
    with np.errstate(divide="ignore", invalid="ignore"):
        s = tb[2] / rb[:, 2]
    xb = s * rb[:, 0] - tb[0]
    yb = s * rb[:, 1] - tb[1]
    sq = board.square_m
    # inner corners at (i*sq, j*sq), i in [0, cols-1]; squares extend from -sq to cols*sq
    inside = (s > 0) & (xb >= -sq) & (xb <= board.cols * sq) & (yb >= -sq) & (yb <= board.rows * sq)
    ci = np.floor(xb / sq).astype(np.int64)
    cj = np.floor(yb / sq).astype(np.int64)
    black = ((ci + cj) % 2 == 0) & inside
    margin = (s > 0) & (xb >= -2 * sq) & (xb <= (board.cols + 1) * sq) & (yb >= -2 * sq) & (yb <= (board.rows + 1) * sq)
    val = np.full(len(pts), 110.0)  # grey background (road)
    val[margin] = 235.0
    val[black] = 25.0
    img = val.reshape(h * ss, w * ss)
    img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
    if noise_sigma:
        img = img + np.random.default_rng(seed).normal(0, noise_sigma, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def look_at_board(
    board: Board,
    distance_m: float,
    tilt_x_deg: float,
    tilt_y_deg: float,
    roll_deg: float,
    offset: tuple[float, float] = (0.0, 0.0),
) -> tuple[np.ndarray, np.ndarray]:
    """Board pose facing the camera at a given distance with tilts (for intrinsic calibration views)."""
    cx, cy = (board.cols - 1) * board.square_m / 2, (board.rows - 1) * board.square_m / 2
    rv = np.radians([tilt_x_deg, tilt_y_deg, roll_deg])
    R, _ = cv2.Rodrigues(np.array(rv))
    t = np.array([offset[0], offset[1], distance_m]) - R @ np.array([cx, cy, 0.0])
    return R, t


def ground_board_pose(
    height_m: float, pitch_deg: float, roll_deg: float, yaw_deg: float, origin_xy: tuple[float, float]
) -> tuple[np.ndarray, np.ndarray]:
    """Board lying on the road (vehicle frame), rows pointing forward (+y_B -> +x_V), columns to the right
    (+x_B -> -y_V), first inner corner at origin_xy. Returns board -> camera (R, t) for a camera at height h."""
    from .frames import r_vehicle_from_camera

    R_vc = r_vehicle_from_camera(pitch_deg, roll_deg, yaw_deg)
    R_vb = np.array([[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    C = np.array([0.0, 0.0, height_m])
    o = np.array([origin_xy[0], origin_xy[1], 0.0])
    return R_vc.T @ R_vb, R_vc.T @ (o - C)
