"""Offset-aware geolocation of image detections.

world_EN = P_EN(t) + x_fwd * f(psi) + y_left * l(psi)       (local UTM, metres)
  P_EN(t): smoothed vehicle/camera position at the frame time (M04; the phone is both camera and GNSS antenna)
  psi:     true heading (clockwise from north); f = (sin psi, cos psi), l = (-cos psi, sin psi)
  (x_fwd, y_left): ground-plane offset of the detection from the M05 projector (vehicle frame)

Covariance (2x2, first order): pose (sigma_pos^2 I) + R(psi) diag(sx^2, sy^2) R(psi)^T (projection, incl. pixel,
pitch, roll, height) + J_psi J_psi^T sigma_psi^2 (heading error x offset lever arm) + (speed * sigma_t)^2 f f^T
(frame-time uncertainty from M03 moves the pose along track).

Detections whose ground projection is rejected (no calibration, near horizon, extreme roll, ...) get NO position:
coordinates are never invented.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point

from ..alignment.geo import Projector

NS = 1_000_000_000
UPRIGHT = {"streetlight", "bus_stop", "signboard", "milestone", "guardrail", "culvert"}  # base touches the road plane


@dataclass
class PoseTrack:
    t: np.ndarray
    e: np.ndarray
    n: np.ndarray
    heading_deg: np.ndarray  # NaN where unknown (slow)
    sigma_pos: np.ndarray
    sigma_heading_deg: np.ndarray
    speed: np.ndarray
    chainage: np.ndarray  # NaN when not a path sample
    epsg: int
    path: LineString | None
    path_chainage: np.ndarray  # chainage at each path vertex
    max_gap_s: float = 3.0

    @staticmethod
    def from_alignment_run(run: Path) -> PoseTrack:
        summ = json.loads((run / "alignment_summary.json").read_text())
        epsg = int(summ["local_crs_epsg"])
        proj = Projector(epsg)
        rows = [r for r in csv.DictReader(open(run / "aligned_gnss.csv", newline="")) if r["smoothed_lat_deg"]]
        f = lambda k: np.array([float(r[k]) if r[k] else np.nan for r in rows])  # noqa: E731
        t = np.array([int(r["t_mono_ns"]) for r in rows], np.int64)
        e, n = proj.to_local(f("smoothed_lon_deg"), f("smoothed_lat_deg"))
        vert = np.array([r["path_vertex"] == "true" for r in rows])
        ch = f("chainage_m")
        path = LineString(np.column_stack([e[vert], n[vert]])) if vert.sum() >= 2 else None
        return PoseTrack(
            t,
            e,
            n,
            f("heading_deg"),
            f("position_sigma_m"),
            f("heading_sigma_deg"),
            f("smoothed_speed_mps"),
            ch,
            epsg,
            path,
            ch[vert] if path is not None else np.array([]),
        )

    def at(self, t_ns: int) -> dict | None:
        """Interpolated pose at t, or None outside coverage / across a gap. Heading: nearest known within 3 s."""
        i = int(np.searchsorted(self.t, t_ns))
        if i == 0 or i >= len(self.t):
            return None
        a, b = i - 1, i
        if (self.t[b] - self.t[a]) / NS > self.max_gap_s:
            return None
        w = (t_ns - self.t[a]) / (self.t[b] - self.t[a])
        e = self.e[a] + w * (self.e[b] - self.e[a])
        n = self.n[a] + w * (self.n[b] - self.n[a])
        h = sh = None
        for k in sorted(range(max(0, a - 3), min(len(self.t), b + 4)), key=lambda j: abs(self.t[j] - t_ns)):
            if not np.isnan(self.heading_deg[k]) and abs(self.t[k] - t_ns) / NS <= 3.0:
                h, sh = (
                    float(self.heading_deg[k]),
                    float(self.sigma_heading_deg[k]) if not np.isnan(self.sigma_heading_deg[k]) else 5.0,
                )
                break
        if h is None:
            return None  # stationary or unknown heading: offset direction undefined
        sp = (
            np.nanmax([self.speed[a], self.speed[b]])
            if not (np.isnan(self.speed[a]) and np.isnan(self.speed[b]))
            else 0.0
        )
        return {
            "e": float(e),
            "n": float(n),
            "heading_deg": h,
            "sigma_heading_deg": sh,
            "sigma_pos": float(np.nanmax([self.sigma_pos[a], self.sigma_pos[b]])),
            "speed": float(sp),
        }

    def chainage_and_offset(self, e: float, n: float) -> tuple[float | None, float | None]:
        if self.path is None:
            return None, None
        p = Point(e, n)
        s = self.path.project(p)
        q = self.path.interpolate(s)
        verts = np.asarray(self.path.coords)
        planar = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(verts, axis=0).T))])
        ch = float(np.interp(s, planar, self.path_chainage))
        q2 = self.path.interpolate(min(s + 0.5, self.path.length))
        q1 = self.path.interpolate(max(s - 0.5, 0.0))
        d = np.array([q2.x - q1.x, q2.y - q1.y])
        v = np.array([e - q.x, n - q.y])
        side = np.sign(d[0] * v[1] - d[1] * v[0])  # + = left of travel direction
        return ch, float(side * np.hypot(*v))


def ground_pixel(label: str, bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    x0, y0, x1, y1 = bbox
    return ((x0 + x1) / 2, y1) if label in UPRIGHT else ((x0 + x1) / 2, (y0 + y1) / 2)


@dataclass
class WorldPoint:
    e: float | None
    n: float | None
    cov: np.ndarray | None
    reason: str | None
    range_m: float | None


def locate(pose: dict | None, gp, frame_t_unc_ns: int | None) -> WorldPoint:
    """gp: GroundPoint from the M05 projector."""
    if pose is None:
        return WorldPoint(
            None, None, None, "no vehicle pose/heading at frame time (gap, outside track, or stationary)", None
        )
    if gp.status != "ok":
        return WorldPoint(None, None, None, f"ground projection rejected: {gp.reason}", gp.range_m)
    psi = np.radians(pose["heading_deg"])
    f = np.array([np.sin(psi), np.cos(psi)])
    lft = np.array([-np.cos(psi), np.sin(psi)])
    off = gp.x_m * f + gp.y_m * lft
    R = np.column_stack([f, lft])
    cov = np.eye(2) * pose["sigma_pos"] ** 2 + R @ np.diag([gp.sigma_x_m**2, gp.sigma_y_m**2]) @ R.T
    J = gp.x_m * np.array([np.cos(psi), -np.sin(psi)]) + gp.y_m * np.array([np.sin(psi), np.cos(psi)])
    cov += np.outer(J, J) * np.radians(pose["sigma_heading_deg"]) ** 2
    if frame_t_unc_ns:
        cov += np.outer(f, f) * (pose["speed"] * frame_t_unc_ns / NS) ** 2
    return WorldPoint(pose["e"] + off[0], pose["n"] + off[1], cov, None, gp.range_m)
