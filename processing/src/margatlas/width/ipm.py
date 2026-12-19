"""Distortion-corrected inverse perspective mapping (IPM) onto the road plane, ground-plane homography and
pixel <-> ground geometry for width measurement.

Frames (docs/CALIBRATION.md): vehicle V = x forward, y left, z up, origin on the road below the camera centre.
Camera pose per frame = calibrated mount (M05: height, yaw, lateral offset) with pitch/roll corrected by the IMU
(attitude.py). Flat road plane z_V = 0 under the vehicle; the metric scale comes ONLY from the calibrated camera
height - no relative (learned) monocular depth is used anywhere.

Ground-plane homography for an undistorted image:  p ~ K [r1 r2 t] (x, y, 1)^T with R_cv = R_vc^T, r1, r2 its first
two columns and t = -R_cv C (C = camera centre in V). The bird's-eye view (BEV) is sampled exactly through the lens
model instead: every BEV cell's ground point is projected with the full Brown-Conrady distortion
(cv2.projectPoints) and the frame is remapped once - distortion correction and IPM in one resampling.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ..calibration.frames import r_vehicle_from_camera
from ..calibration.intrinsics import undistort_points


@dataclass(frozen=True)
class BevGrid:
    """Metric BEV raster. Row i -> x (forward, increasing with i); column j -> y (left at j = 0)."""

    x_min_m: float = 4.0
    x_max_m: float = 20.0
    y_half_m: float = 9.0
    res_m: float = 0.05

    @property
    def rows(self) -> int:
        return int(round((self.x_max_m - self.x_min_m) / self.res_m))

    @property
    def cols(self) -> int:
        return int(round(2 * self.y_half_m / self.res_m))

    def x_of_row(self, i):
        return self.x_min_m + (np.asarray(i, float) + 0.5) * self.res_m

    def y_of_col(self, j):
        return self.y_half_m - (np.asarray(j, float) + 0.5) * self.res_m

    def row_of_x(self, x):
        return (np.asarray(x, float) - self.x_min_m) / self.res_m - 0.5

    def col_of_y(self, y):
        return (self.y_half_m - np.asarray(y, float)) / self.res_m - 0.5


@dataclass(frozen=True)
class CameraPose:
    """Camera relative to the local road plane for one frame (degrees, metres)."""

    height_m: float
    pitch_deg: float
    roll_deg: float
    yaw_deg: float = 0.0
    lateral_offset_m: float = 0.0

    def replace(self, **kw) -> CameraPose:
        d = dict(self.__dict__)
        d.update(kw)
        return CameraPose(**d)


def _rc(pose: CameraPose) -> tuple[np.ndarray, np.ndarray]:
    R_vc = r_vehicle_from_camera(pose.pitch_deg, pose.roll_deg, pose.yaw_deg)
    C = np.array([0.0, pose.lateral_offset_m, pose.height_m])
    return R_vc, C


def ground_homography(K: np.ndarray, pose: CameraPose) -> np.ndarray:
    """3x3 H mapping road-plane (x, y, 1) in V to UNDISTORTED pixel coordinates (homogeneous)."""
    R_vc, C = _rc(pose)
    R_cv = R_vc.T
    H = K @ np.column_stack([R_cv[:, 0], R_cv[:, 1], -R_cv @ C])
    return H / H[2, 2] if abs(H[2, 2]) > 1e-12 else H


def ground_to_camera(xy: np.ndarray, pose: CameraPose) -> np.ndarray:
    R_vc, C = _rc(pose)
    P = np.column_stack([xy[:, 0], xy[:, 1], np.zeros(len(xy))])
    return (P - C) @ R_vc  # = (R_vc^T (P - C))^T


def ground_to_pixel(xy: np.ndarray, K: np.ndarray, dist: np.ndarray, pose: CameraPose) -> tuple[np.ndarray, np.ndarray]:
    """Road points (n, 2) -> distorted pixels (n, 2) and a mask of points in front of the camera."""
    xy = np.atleast_2d(np.asarray(xy, float))
    Xc = ground_to_camera(xy, pose)
    front = Xc[:, 2] > 0.05
    px = np.full((len(xy), 2), np.nan)
    if front.any():
        p, _ = cv2.projectPoints(Xc[front].reshape(-1, 1, 3), np.zeros(3), np.zeros(3), K, dist)
        px[front] = p.reshape(-1, 2)
    return px, front


def pixel_to_ground(px: np.ndarray, K: np.ndarray, dist: np.ndarray, pose: CameraPose) -> np.ndarray:
    """Distorted pixels (n, 2) -> road points (n, 2); NaN for rays at/above the horizon."""
    nrm = undistort_points(np.atleast_2d(np.asarray(px, float)), K, dist)
    R_vc, C = _rc(pose)
    rays = np.column_stack([nrm, np.ones(len(nrm))]) @ R_vc.T
    out = np.full((len(nrm), 2), np.nan)
    down = rays[:, 2] < -1e-9
    s = -C[2] / rays[down, 2]
    out[down, 0] = C[0] + s * rays[down, 0]
    out[down, 1] = C[1] + s * rays[down, 1]
    return out


def undistort_frame(img: np.ndarray, K: np.ndarray, dist: np.ndarray) -> np.ndarray:
    """Lens-distortion-corrected frame with the same camera matrix (for evidence / homography use)."""
    return cv2.undistort(img, K, dist)


def _normalised_fov_box(K: np.ndarray, dist: np.ndarray, size: tuple[int, int]) -> tuple[float, float, float, float]:
    """Bounding box of the image border in undistorted normalised coordinates (guards projectPoints from
    distortion-polynomial fold-over for points far outside the field of view)."""
    w, h = size
    t = np.linspace(0, 1, 33)
    border = np.concatenate(
        [
            np.column_stack([t * (w - 1), np.zeros_like(t)]),
            np.column_stack([t * (w - 1), np.full_like(t, h - 1)]),
            np.column_stack([np.zeros_like(t), t * (h - 1)]),
            np.column_stack([np.full_like(t, w - 1), t * (h - 1)]),
        ]
    )
    n = undistort_points(border, K, dist)
    return float(n[:, 0].min()), float(n[:, 0].max()), float(n[:, 1].min()), float(n[:, 1].max())


@dataclass
class Bev:
    image: np.ndarray  # (rows, cols, 3) uint8
    valid: np.ndarray  # (rows, cols) bool: ground cell seen by the camera and usable
    map_u: np.ndarray  # (rows, cols) float32 source pixel u (NaN where invalid)
    map_v: np.ndarray
    grid: BevGrid
    pose: CameraPose


def make_bev(
    img: np.ndarray,
    K: np.ndarray,
    dist: np.ndarray,
    pose: CameraPose,
    grid: BevGrid = BevGrid(),
    *,
    min_depression_deg: float = 3.0,
    max_range_m: float = 30.0,
    border_px: int = 2,
) -> Bev:
    h, w = img.shape[:2]
    xs, ys = grid.x_of_row(np.arange(grid.rows)), grid.y_of_col(np.arange(grid.cols))
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    xy = np.column_stack([X.ravel(), Y.ravel()])
    Xc = ground_to_camera(xy, pose)
    rng = np.hypot(xy[:, 0], xy[:, 1] - pose.lateral_offset_m)
    dep = np.degrees(np.arctan2(pose.height_m, rng))
    x0, x1, y0, y1 = _normalised_fov_box(K, dist, (w, h))
    with np.errstate(divide="ignore", invalid="ignore"):
        nx, ny = Xc[:, 0] / Xc[:, 2], Xc[:, 1] / Xc[:, 2]
    ok = (Xc[:, 2] > 0.05) & (dep >= min_depression_deg) & (rng <= max_range_m)
    ok &= (nx >= x0) & (nx <= x1) & (ny >= y0) & (ny <= y1)
    mu = np.full(len(xy), np.nan, np.float32)
    mv = np.full(len(xy), np.nan, np.float32)
    if ok.any():
        p, _ = cv2.projectPoints(Xc[ok].reshape(-1, 1, 3), np.zeros(3), np.zeros(3), K, dist)
        p = p.reshape(-1, 2)
        mu[ok], mv[ok] = p[:, 0], p[:, 1]
    inside = ok & (mu >= border_px) & (mu <= w - 1 - border_px) & (mv >= border_px) & (mv <= h - 1 - border_px)
    mu[~inside] = np.nan
    mv[~inside] = np.nan
    mu, mv = mu.reshape(grid.rows, grid.cols), mv.reshape(grid.rows, grid.cols)
    valid = np.isfinite(mu)
    bev = cv2.remap(
        img,
        np.where(valid, mu, -1).astype(np.float32),
        np.where(valid, mv, -1).astype(np.float32),
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    return Bev(bev, valid, mu, mv, grid, pose)


@dataclass(frozen=True)
class PoseSigmas:
    """1-sigma uncertainties. static = mount calibration (correlated over the whole survey); dynamic = per-frame
    attitude correction from the IMU (independent between frames, up to the filter time constant)."""

    sigma_px: float = 1.0
    sigma_height_m: float = 0.02
    sigma_pitch_static_deg: float = 0.3
    sigma_roll_static_deg: float = 0.3
    sigma_yaw_deg: float = 0.5
    sigma_pitch_dynamic_deg: float = 0.2
    sigma_roll_dynamic_deg: float = 0.2


def width_uncertainty(
    p_left: np.ndarray,
    p_right: np.ndarray,
    normal: np.ndarray,
    K: np.ndarray,
    dist: np.ndarray,
    pose: CameraPose,
    s: PoseSigmas,
) -> dict[str, float] | None:
    """First-order width uncertainty components for two edge points (vehicle frame, metres) measured along the
    unit cross-section direction ``normal``. Width = |(G(px_l) - G(px_r)) . n| re-projected from the edge pixels
    with perturbed pixel coordinates and pose parameters (numerical Jacobian)."""
    px, front = ground_to_pixel(np.vstack([p_left, p_right]), K, dist, pose)
    if not front.all() or not np.isfinite(px).all():
        return None
    p0 = np.array([*px[0], *px[1], pose.height_m, pose.pitch_deg, pose.roll_deg, pose.yaw_deg])

    def f(p):
        ps = pose.replace(height_m=p[4], pitch_deg=p[5], roll_deg=p[6], yaw_deg=p[7])
        g = pixel_to_ground(np.array([[p[0], p[1]], [p[2], p[3]]]), K, dist, ps)
        return float(abs((g[0] - g[1]) @ normal))

    steps = np.array([0.5, 0.5, 0.5, 0.5, 0.002, 0.02, 0.02, 0.02])
    J = np.zeros(8)
    for i in range(8):
        d = np.zeros(8)
        d[i] = steps[i]
        a, b = f(p0 + d), f(p0 - d)
        if not (np.isfinite(a) and np.isfinite(b)):
            return None
        J[i] = (a - b) / (2 * steps[i])
    edge = float(np.sqrt(np.sum((J[:4] * s.sigma_px) ** 2)))
    static = float(
        np.sqrt(
            (J[4] * s.sigma_height_m) ** 2
            + (J[5] * s.sigma_pitch_static_deg) ** 2
            + (J[6] * s.sigma_roll_static_deg) ** 2
            + (J[7] * s.sigma_yaw_deg) ** 2
        )
    )
    dyn = float(np.sqrt((J[5] * s.sigma_pitch_dynamic_deg) ** 2 + (J[6] * s.sigma_roll_dynamic_deg) ** 2))
    return {"edge_px": edge, "mount_static": static, "attitude_dynamic": dyn, "width_reprojected_m": f(p0)}
