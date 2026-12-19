"""SYNTHETIC road-scene renderer with exact pinhole + Brown-Conrady distortion (tests and simulation only).

Every pixel's ray is undistorted, rotated into the vehicle frame with the TRUE camera pose and intersected with the
scene: a road plane (optionally with a change of grade ahead), axis-aligned boxes (occluding objects) and sky.
Surface classes along the lateral offset from the centreline: carriageway (asphalt, optional edge lines inside the
edge and a dashed centre line), paved shoulder (asphalt), unpaved shoulder (earth), verge (grass). Ground truth
(the carriageway width perpendicular to the road axis) is therefore known exactly. Nothing rendered here is field
data.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..calibration.frames import r_vehicle_from_camera
from .ipm import CameraPose

BGR = tuple[float, float, float]


@dataclass
class RoadScene:
    width_m: float | Callable[[np.ndarray], np.ndarray] = 7.0
    centre: tuple[float, float, float] = (0.0, 0.0, 0.0)  # y_c(x) = c0 + c1 x + c2 x^2 (vehicle frame)
    edge_lines: bool = True
    edge_line_width_m: float = 0.15
    centre_line: bool = True
    paved_shoulder_m: float = 0.0
    unpaved_shoulder_m: float = 1.2
    asphalt: BGR = (96, 96, 100)
    earth: BGR = (70, 112, 145)
    grass: BGR = (60, 125, 72)
    line: BGR = (225, 228, 230)
    texture_sigma: float = 9.0
    shadows: list[tuple[float, float]] = field(default_factory=list)  # bands of x + 0.3 y (m), darkened
    grade_break: tuple[float, float] | None = None  # (x_break_m, grade_deg) road rises/falls beyond x_break
    boxes: list[tuple[float, float, float, float, float]] = field(default_factory=list)  # x0, x1, y0, y1, height

    def w(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, float)
        return np.broadcast_to(self.width_m(x) if callable(self.width_m) else np.full_like(x, self.width_m), x.shape)

    def yc(self, x):
        c0, c1, c2 = self.centre
        return c0 + c1 * x + c2 * x * x

    def true_width(self, x: float) -> float:
        """Carriageway width perpendicular to the road axis at station x."""
        c0, c1, c2 = self.centre
        return float(self.w(np.array([x]))[0] * np.cos(np.arctan(c1 + 2 * c2 * x)))


def _noise(ix: np.ndarray, iy: np.ndarray, salt: int) -> np.ndarray:
    h = (ix.astype(np.int64) * 73856093) ^ (iy.astype(np.int64) * 19349663) ^ (salt * 83492791)
    h = (h ^ (h >> 13)) * 1274126177
    return ((h >> 8) & 0xFFFF).astype(np.float32) / 65535.0 - 0.5


def render(
    scene: RoadScene,
    K: np.ndarray,
    dist: np.ndarray,
    size: tuple[int, int],
    pose: CameraPose,
    *,
    sensor_noise: float = 2.5,
    blur_sigma_px: float = 0.6,
    seed: int = 0,
) -> np.ndarray:
    w, h = size
    us, vs = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
    pts = np.column_stack([us.ravel(), vs.ravel()])
    nrm = cv2.undistortPoints(
        pts.reshape(-1, 1, 2), K, dist, criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 30, 1e-9)
    ).reshape(-1, 2)
    R = r_vehicle_from_camera(pose.pitch_deg, pose.roll_deg, pose.yaw_deg)
    d = np.column_stack([nrm, np.ones(len(nrm))]) @ R.T
    C = np.array([0.0, pose.lateral_offset_m, pose.height_m])
    n = len(d)
    t = np.full(n, np.inf)
    down = d[:, 2] < -1e-9
    t[down] = -C[2] / d[down, 2]
    if scene.grade_break is not None:
        xb, g = scene.grade_break
        tg = np.tan(np.radians(g))
        x1 = C[0] + t * d[:, 0]
        beyond = ~np.isfinite(t) | (x1 > xb)
        with np.errstate(divide="ignore", invalid="ignore"):
            t2 = (tg * (C[0] - xb) - C[2]) / (d[:, 2] - tg * d[:, 0])
        ok2 = beyond & (t2 > 0) & (C[0] + t2 * d[:, 0] > xb)
        t = np.where(beyond, np.where(ok2, t2, np.inf), t)
    with np.errstate(invalid="ignore"):
        xg = C[0] + t * d[:, 0]
        yg = C[1] + t * d[:, 1]
    col = np.zeros((n, 3), np.float32)
    hit = np.isfinite(t)
    with np.errstate(invalid="ignore"):
        off = yg - scene.yc(xg)
    half = scene.w(np.where(hit, xg, 0.0)) / 2
    a = np.abs(off)
    ix, iy = np.floor(xg[hit] / 0.03), np.floor(yg[hit] / 0.03)
    tex = (
        _noise(ix, iy, seed)[:, None]
        + 0.5 * _noise(np.floor(xg[hit] / 0.25), np.floor(yg[hit] / 0.25), seed + 1)[:, None]
    )
    ah = a[hit]
    hh = half[hit]
    cls = np.full(hit.sum(), 3)  # 0 asphalt, 1 line, 2 earth, 3 grass
    cls[ah <= hh + scene.paved_shoulder_m] = 0
    cls[(ah > hh + scene.paved_shoulder_m) & (ah <= hh + scene.paved_shoulder_m + scene.unpaved_shoulder_m)] = 2
    if scene.edge_lines:
        cls[(ah <= hh) & (ah >= hh - scene.edge_line_width_m)] = 1
    if scene.centre_line:
        dash = np.mod(xg[hit], 7.5) < 3.0
        cls[(ah <= 0.05) & dash] = 1
    palette = np.array([scene.asphalt, scene.line, scene.earth, scene.grass], np.float32)
    sig = np.array([scene.texture_sigma, 4.0, scene.texture_sigma * 2.0, scene.texture_sigma * 2.2], np.float32)
    ch = palette[cls] + tex * sig[cls][:, None] * 2
    for x0, x1 in scene.shadows:
        sh = (xg[hit] + 0.3 * yg[hit] >= x0) & (xg[hit] + 0.3 * yg[hit] <= x1)
        ch[sh] *= 0.55
    col[hit] = ch
    # boxes (occluders): slab intersection, nearer than the ground
    for x0, x1, y0, y1, bh in scene.boxes:
        with np.errstate(divide="ignore", invalid="ignore"):
            lo = np.stack([(x0 - C[0]) / d[:, 0], (y0 - C[1]) / d[:, 1], (0 - C[2]) / d[:, 2]])
            hi = np.stack([(x1 - C[0]) / d[:, 0], (y1 - C[1]) / d[:, 1], (bh - C[2]) / d[:, 2]])
        tmin = np.nanmax(np.minimum(lo, hi), axis=0)
        tmax = np.nanmin(np.maximum(lo, hi), axis=0)
        hb = (tmax >= tmin) & (tmin > 0) & (tmin < t)
        col[hb] = np.array([40, 45, 140], np.float32) + 20 * _noise(np.arange(hb.sum()), np.zeros(hb.sum()), 7)[:, None]
        t = np.where(hb, tmin, t)
        hit |= hb
    sky = ~hit
    col[sky] = np.array([235, 215, 190], np.float32)
    img = col.reshape(h, w, 3)
    if blur_sigma_px:
        img = cv2.GaussianBlur(img, (0, 0), blur_sigma_px)
    if sensor_noise:
        img = img + np.random.default_rng(seed).normal(0, sensor_noise, img.shape).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)
