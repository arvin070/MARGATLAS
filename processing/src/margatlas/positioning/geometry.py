"""Camera pose, pixel-ray projection and per-detection offset-corrected geolocation (M10).

Frames: local metric map frame = UTM (easting, northing) + up, origin-free; vehicle V = x forward, y left, z up;
camera C = OpenCV. Camera pose for a frame:

    R_world_from_camera = R_world_from_vehicle(heading) . R_vehicle_from_camera(pitch, roll, mount yaw)
    C_world = P_antenna(t) + R_world_from_vehicle . (0, lateral_offset, height)

(the phone is both camera and GNSS antenna; lateral_offset is the M05 mount offset). A pixel is undistorted to a
ray, rotated to the world and intersected with the local road plane through the ground below the camera. The
ground-contact pixel is the bottom-centre of the box for upright assets and the centre for flat defects.

Range (camera-to-object ground distance) is reliable only when the ray is well below the horizon, the range is
moderate, the contact point is visible (box not cut by the image border), attitude and heading are known and the
propagated range uncertainty is small; otherwise the detection is UNRESOLVED (no coordinates, reason given).

Uncertainty: numerical Jacobian over (u, v, height, pitch, roll, mount yaw, easting, northing, heading, frame time)
split into a per-frame independent part and the GNSS position / heading parts that are correlated between frames
(used by the multi-frame GLS).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..calibration.frames import r_vehicle_from_camera
from ..calibration.intrinsics import undistort_points

UPRIGHT = {"streetlight", "bus_stop", "signboard", "milestone", "guardrail", "culvert"}


@dataclass(frozen=True)
class FramePose:
    t_ns: int
    e: float
    n: float
    sigma_pos_m: float  # per axis, quality-aware (never below the phone GNSS floor)
    heading_deg: float
    sigma_heading_deg: float
    speed_mps: float
    yaw_rate_dps: float
    pitch_deg: float  # camera vs road (mount + IMU deviation)
    roll_deg: float
    sigma_pitch_deg: float
    sigma_roll_deg: float
    phone_e: float | None = None  # raw phone GNSS position (BASELINE tagging only)
    phone_n: float | None = None


@dataclass(frozen=True)
class Mount:
    height_m: float
    yaw_deg: float = 0.0
    lateral_offset_m: float = 0.0
    sigma_height_m: float = 0.02
    sigma_yaw_deg: float = 0.5


@dataclass(frozen=True)
class GeoLimits:
    min_depression_deg: float = 3.0
    max_range_m: float = 30.0
    max_rel_range_sigma: float = 0.15
    max_heading_sigma_deg: float = 5.0
    max_abs_roll_deg: float = 15.0
    border_px: float = 3.0
    sigma_px: float = 1.5


def r_world_from_vehicle(heading_deg: float) -> np.ndarray:
    p = np.radians(heading_deg)
    f = np.array([np.sin(p), np.cos(p), 0.0])
    lft = np.array([-np.cos(p), np.sin(p), 0.0])
    return np.column_stack([f, lft, [0.0, 0.0, 1.0]])


def camera_pose(e, n, heading_deg, pitch_deg, roll_deg, m: Mount) -> tuple[np.ndarray, np.ndarray]:
    Rwv = r_world_from_vehicle(heading_deg)
    R = Rwv @ r_vehicle_from_camera(pitch_deg, roll_deg, m.yaw_deg)
    C = np.array([e, n, 0.0]) + Rwv @ np.array([0.0, m.lateral_offset_m, m.height_m])
    return R, C


def ray_ground(px, K, dist, e, n, heading_deg, pitch_deg, roll_deg, m: Mount):
    """World ground point (e, n), horizontal range from the camera and ray depression (deg); None above horizon."""
    nrm = undistort_points(np.array([px], float), K, dist)[0]
    R, C = camera_pose(e, n, heading_deg, pitch_deg, roll_deg, m)
    d = R @ np.array([nrm[0], nrm[1], 1.0])
    d /= np.linalg.norm(d)
    if d[2] >= -1e-9:
        return None
    s = -C[2] / d[2]
    g = C + s * d
    return float(g[0]), float(g[1]), float(np.hypot(g[0] - C[0], g[1] - C[1])), float(np.degrees(np.arcsin(-d[2])))


def contact_pixel(label: str, box, size, border: float = 3.0):
    x0, y0, x1, y1 = box
    W, H = size
    if label in UPRIGHT:
        if y1 >= H - border:
            return None, "ground contact not visible: box cut by the image bottom"
        return ((x0 + x1) / 2, y1), None
    if W and (x0 <= border or y0 <= border or x1 >= W - border or y1 >= H - border):
        return None, "object truncated at the image border: centre not observable"
    return ((x0 + x1) / 2, (y0 + y1) / 2), None


@dataclass
class GeoObs:
    det_id: str
    t_ns: int
    status: str  # resolved | unresolved
    reason: str | None = None
    e: float | None = None
    n: float | None = None
    range_m: float | None = None
    cov_indep: np.ndarray | None = None  # pixel, mount, attitude, frame time
    sigma_pos: float = 0.0  # correlated GNSS part (per axis)
    j_heading: np.ndarray | None = None  # d(e,n)/d(heading deg)
    sigma_heading: float = 0.0
    phone_e: float | None = None
    phone_n: float | None = None

    def cov_total(self) -> np.ndarray:
        return (
            self.cov_indep
            + np.eye(2) * self.sigma_pos**2
            + np.outer(self.j_heading, self.j_heading) * self.sigma_heading**2
        )


def geolocate(
    det_id,
    label,
    box,
    size,
    pose: FramePose | None,
    m: Mount,
    K,
    dist,
    frame_sigma_s: float,
    lim: GeoLimits = GeoLimits(),
) -> GeoObs:
    t = pose.t_ns if pose else 0
    base = dict(phone_e=pose.phone_e if pose else None, phone_n=pose.phone_n if pose else None)
    if pose is None:
        return GeoObs(
            det_id,
            t,
            "unresolved",
            "no camera pose at frame time (GNSS gap, outside survey or heading unknown)",
            **base,
        )
    if pose.sigma_heading_deg > lim.max_heading_sigma_deg:
        return GeoObs(det_id, t, "unresolved", f"heading uncertain ({pose.sigma_heading_deg:.1f} deg)", **base)
    if abs(pose.roll_deg) > lim.max_abs_roll_deg:
        return GeoObs(det_id, t, "unresolved", f"extreme roll/lean {pose.roll_deg:.1f} deg", **base)
    px, why = contact_pixel(label, box, size, lim.border_px)
    if px is None:
        return GeoObs(det_id, t, "unresolved", why, **base)
    g = ray_ground(px, K, dist, pose.e, pose.n, pose.heading_deg, pose.pitch_deg, pose.roll_deg, m)
    if g is None:
        return GeoObs(det_id, t, "unresolved", "contact ray at or above the horizon: no range", **base)
    ge, gn, rng, dep = g
    if dep < lim.min_depression_deg:
        return GeoObs(
            det_id,
            t,
            "unresolved",
            f"ray depression {dep:.1f} deg < {lim.min_depression_deg}: range unreliable",
            range_m=rng,
            **base,
        )
    if rng > lim.max_range_m:
        return GeoObs(det_id, t, "unresolved", f"range {rng:.1f} m > {lim.max_range_m} m", range_m=rng, **base)
    # Jacobian over p = [u, v, h, pitch, roll, mount_yaw, e, n, heading, dt]
    p0 = np.array(
        [px[0], px[1], m.height_m, pose.pitch_deg, pose.roll_deg, m.yaw_deg, pose.e, pose.n, pose.heading_deg, 0.0]
    )
    psi = np.radians(pose.heading_deg)

    def f(p):
        mm = Mount(p[2], p[5], m.lateral_offset_m)
        e0 = p[6] + pose.speed_mps * p[9] * np.sin(psi)
        n0 = p[7] + pose.speed_mps * p[9] * np.cos(psi)
        r = ray_ground((p[0], p[1]), K, dist, e0, n0, p[8] + pose.yaw_rate_dps * p[9], p[3], p[4], mm)
        return None if r is None else np.array(r[:2])

    steps = np.array([0.5, 0.5, 0.002, 0.02, 0.02, 0.02, 0.01, 0.01, 0.02, 0.005])
    J = np.zeros((2, 10))
    for i in range(10):
        d = np.zeros(10)
        d[i] = steps[i]
        a, b = f(p0 + d), f(p0 - d)
        if a is None or b is None:
            return GeoObs(
                det_id, t, "unresolved", "ray too close to the horizon for a stable solution", range_m=rng, **base
            )
        J[:, i] = (a - b) / (2 * steps[i])
    sig_ind = np.array(
        [
            lim.sigma_px,
            lim.sigma_px,
            m.sigma_height_m,
            pose.sigma_pitch_deg,
            pose.sigma_roll_deg,
            m.sigma_yaw_deg,
            0,
            0,
            0,
            frame_sigma_s,
        ]
    )
    Ji = J * sig_ind
    cov_ind = Ji @ Ji.T
    obs = GeoObs(
        det_id, t, "resolved", None, ge, gn, rng, cov_ind, pose.sigma_pos_m, J[:, 8], pose.sigma_heading_deg, **base
    )
    # range reliability: uncertainty along the line of sight from everything except the shared GNSS position
    los = np.array([ge - pose.e, gn - pose.n])
    los /= max(np.linalg.norm(los), 1e-9)
    Cr = cov_ind + np.outer(obs.j_heading, obs.j_heading) * obs.sigma_heading**2
    srange = float(np.sqrt(los @ Cr @ los))
    if srange / rng > lim.max_rel_range_sigma:
        return GeoObs(
            det_id,
            t,
            "unresolved",
            f"range uncertainty {srange / rng:.0%} > {lim.max_rel_range_sigma:.0%}",
            range_m=rng,
            **base,
        )
    return obs
