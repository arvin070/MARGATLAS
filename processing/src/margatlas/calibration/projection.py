"""Pixel <-> road-plane projection with explicit rejection rules and propagated uncertainty.

Model: flat road plane under the vehicle; camera at height h above it with pitch/roll/yaw relative to that
plane (frames.py). A pixel is undistorted to a ray r_C, rotated into the vehicle frame and intersected with
z_V = 0:  X = C + s r_V, C = (0, y_offset, h), s = -h / r_V,z.

Rejected (null result with a reason) when: no intrinsics; no mount height; |pitch| or |roll| beyond limits
(extreme angles, strong lean); road slope known and too steep (or unknown and ``require_slope``); the ray is
less than min_depression_deg below the horizon (near-horizon points, where small angle errors explode); the
ground distance exceeds max_range_m; or the propagated relative uncertainty exceeds max_rel_uncertainty.
``metric_status`` is 'verified_scale' only when the mount calibration passed a physical scale check.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .frames import r_vehicle_from_camera
from .intrinsics import undistort_points


@dataclass(frozen=True)
class ProjectionLimits:
    max_abs_pitch_deg: float = 30.0
    max_abs_roll_deg: float = 15.0
    max_abs_slope_deg: float = 4.0
    require_slope: bool = False
    min_depression_deg: float = 3.0
    max_range_m: float = 30.0
    max_rel_uncertainty: float = 0.15


@dataclass(frozen=True)
class MountState:
    height_m: float | None
    pitch_deg: float | None
    roll_deg: float | None
    yaw_deg: float = 0.0
    lateral_offset_m: float = 0.0
    sigma_height_m: float = 0.02
    sigma_pitch_deg: float = 0.3
    sigma_roll_deg: float = 0.3
    sigma_yaw_deg: float = 0.5
    scale_verified: bool = False


@dataclass
class GroundPoint:
    x_m: float | None  # forward
    y_m: float | None  # left
    sigma_x_m: float | None
    sigma_y_m: float | None
    range_m: float | None
    depression_deg: float | None
    status: str  # ok | rejected
    reason: str | None
    metric_status: str  # verified_scale | unverified_scale | unavailable


def _intersect(
    nrm: np.ndarray, h: float, pitch: float, roll: float, yaw: float, yoff: float
) -> tuple[np.ndarray, np.ndarray]:
    R = r_vehicle_from_camera(pitch, roll, yaw)
    rays = np.column_stack([nrm, np.ones(len(nrm))]) @ R.T
    with np.errstate(divide="ignore", invalid="ignore"):
        s = -h / rays[:, 2]
    xy = np.column_stack([s * rays[:, 0], yoff + s * rays[:, 1]])
    return xy, rays


class GroundProjector:
    def __init__(
        self,
        K: np.ndarray | None,
        dist: np.ndarray | None,
        mount: MountState,
        limits: ProjectionLimits = ProjectionLimits(),
        sigma_px: float = 1.0,
    ):
        self.K, self.dist, self.m, self.lim, self.sigma_px = K, dist, mount, limits, sigma_px

    def _reject(self, reason: str, metric: str = "unavailable") -> GroundPoint:
        return GroundPoint(None, None, None, None, None, None, "rejected", reason, metric)

    def project(
        self,
        u: float,
        v: float,
        slope_deg: float | None = None,
        roll_deg: float | None = None,
        pitch_deg: float | None = None,
    ) -> GroundPoint:
        """Project one pixel. roll_deg/pitch_deg override the static mount (e.g. dynamic lean from the IMU)."""
        m, L = self.m, self.lim
        if self.K is None or self.dist is None:
            return self._reject("no camera intrinsics (calibration missing)")
        if m.height_m is None:
            return self._reject("mount height unknown: no metric scale")
        pitch = m.pitch_deg if pitch_deg is None else pitch_deg
        roll = m.roll_deg if roll_deg is None else roll_deg
        if pitch is None or roll is None:
            return self._reject("camera pitch/roll unknown")
        if abs(pitch) > L.max_abs_pitch_deg:
            return self._reject(f"extreme pitch {pitch:.1f} deg")
        if abs(roll) > L.max_abs_roll_deg:
            return self._reject(f"extreme roll/lean {roll:.1f} deg")
        if slope_deg is None and L.require_slope:
            return self._reject("road slope unknown")
        if slope_deg is not None and abs(slope_deg) > L.max_abs_slope_deg:
            return self._reject(
                f"road slope {slope_deg:.1f} deg exceeds {L.max_abs_slope_deg} deg (flat-plane model invalid)"
            )
        metric = "verified_scale" if m.scale_verified else "unverified_scale"
        nrm = undistort_points(np.array([[u, v]]), self.K, self.dist)
        xy, rays = _intersect(nrm, m.height_m, pitch, roll, m.yaw_deg, m.lateral_offset_m)
        r = rays[0] / np.linalg.norm(rays[0])
        dep = float(np.degrees(np.arcsin(-r[2])))
        if dep < L.min_depression_deg:
            return GroundPoint(
                None,
                None,
                None,
                None,
                None,
                dep,
                "rejected",
                f"ray depression {dep:.1f} deg (< {L.min_depression_deg}): at, above or near the horizon",
                metric,
            )
        x, y = float(xy[0, 0]), float(xy[0, 1])
        rng = float(np.hypot(x, y - m.lateral_offset_m))
        if rng > L.max_range_m:
            return GroundPoint(
                None, None, None, None, rng, dep, "rejected", f"range {rng:.1f} m > {L.max_range_m} m", metric
            )
        sx, sy = self._uncertainty(u, v, pitch, roll)
        if max(sx, sy) / max(rng, 1e-6) > L.max_rel_uncertainty:
            return GroundPoint(
                x,
                y,
                sx,
                sy,
                rng,
                dep,
                "rejected",
                f"relative uncertainty {max(sx, sy) / rng:.0%} > {L.max_rel_uncertainty:.0%}",
                metric,
            )
        return GroundPoint(x, y, sx, sy, rng, dep, "ok", None, metric)

    def _uncertainty(self, u: float, v: float, pitch: float, roll: float) -> tuple[float, float]:
        """First-order propagation via a numerical Jacobian over (u, v, pitch, roll, yaw, height)."""
        m = self.m
        p0 = np.array([u, v, pitch, roll, m.yaw_deg, m.height_m], float)
        sig = np.array(
            [self.sigma_px, self.sigma_px, m.sigma_pitch_deg, m.sigma_roll_deg, m.sigma_yaw_deg, m.sigma_height_m]
        )
        steps = np.array([0.5, 0.5, 0.01, 0.01, 0.01, 0.001])

        def f(p):
            nrm = undistort_points(np.array([[p[0], p[1]]]), self.K, self.dist)
            return _intersect(nrm, p[5], p[2], p[3], p[4], m.lateral_offset_m)[0][0]

        J = np.zeros((2, 6))
        for i in range(6):
            dp = np.zeros(6)
            dp[i] = steps[i]
            J[:, i] = (f(p0 + dp) - f(p0 - dp)) / (2 * steps[i])
        C = J @ np.diag(sig**2) @ J.T
        return float(np.sqrt(C[0, 0])), float(np.sqrt(C[1, 1]))

    def to_pixel(
        self, x_m: float, y_m: float, roll_deg: float | None = None, pitch_deg: float | None = None
    ) -> tuple[float, float] | None:
        """Inverse: road point (vehicle frame) -> pixel, or None if behind the camera."""
        import cv2

        m = self.m
        R = r_vehicle_from_camera(
            m.pitch_deg if pitch_deg is None else pitch_deg, m.roll_deg if roll_deg is None else roll_deg, m.yaw_deg
        )
        Xc = R.T @ (np.array([x_m, y_m, 0.0]) - np.array([0.0, m.lateral_offset_m, m.height_m]))
        if Xc[2] <= 0:
            return None
        px, _ = cv2.projectPoints(Xc.reshape(1, 1, 3), np.zeros(3), np.zeros(3), self.K, self.dist)
        return float(px[0, 0, 0]), float(px[0, 0, 1])
