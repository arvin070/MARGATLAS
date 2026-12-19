"""Per-frame camera pitch/roll relative to the road from the M05 orientation run (IMU-based correction).

M05 ``orientation.csv`` gives, at 10 Hz, the complementary-filter attitude change since the mount calibration
reference: ``pitch_deviation_deg`` (camera pitch vs gravity minus the reference) and ``road_roll_deg`` (mount roll
plus the roll change, i.e. two-wheeler lean / body roll; crossfall assumed negligible) and ``projection_allowed``.
Frame attitude used for IPM = (mount pitch + pitch deviation, road roll). The correction assumes the attitude
change is the vehicle body moving over a locally flat road (dive, squat, lean); a change of road grade looks
identical to the IMU, which is why M05 disallows projection beyond 2 deg of pitch deviation and M08 additionally
checks edge parallelism in the BEV (section.py).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class Attitude:
    pitch_deg: float | None
    roll_deg: float | None
    source: str  # mount_plus_imu | mount_static
    allowed: bool
    code: str | None  # rejection code when not allowed
    reason: str | None


class AttitudeTrack:
    def __init__(self, t: np.ndarray, dpitch: np.ndarray, road_roll: np.ndarray, allowed: np.ndarray, why: list[str]):
        self.t, self.dp, self.rr, self.ok, self.why = t, dpitch, road_roll, allowed, why

    @staticmethod
    def from_orientation_run(run: Path) -> AttitudeTrack:
        rows = list(csv.DictReader(open(Path(run) / "orientation.csv", newline="")))
        if not rows:
            raise ValueError(f"{run}: orientation.csv is empty")
        t = np.array([int(r["t_mono_ns"]) for r in rows], np.int64)
        if np.any(np.diff(t) <= 0):
            raise ValueError(f"{run}: orientation timestamps not increasing")
        return AttitudeTrack(
            t,
            np.array([float(r["pitch_deviation_deg"]) for r in rows]),
            np.array([float(r["road_roll_deg"]) for r in rows]),
            np.array([r["projection_allowed"] == "true" for r in rows]),
            [r["reason"] for r in rows],
        )

    def at(self, t_ns: int | None, mount_pitch_deg: float, *, max_gap_s: float = 0.3) -> Attitude:
        if t_ns is None:
            return Attitude(None, None, "mount_plus_imu", False, "orientation_unavailable", "frame has no time")
        i = int(np.searchsorted(self.t, t_ns))
        if i == 0 or i >= len(self.t):
            return Attitude(
                None, None, "mount_plus_imu", False, "orientation_unavailable", "frame outside IMU coverage"
            )
        a, b = i - 1, i
        if (self.t[b] - self.t[a]) / 1e9 > max_gap_s:
            return Attitude(None, None, "mount_plus_imu", False, "orientation_unavailable", "IMU gap at frame time")
        w = (t_ns - self.t[a]) / (self.t[b] - self.t[a])
        dp = float(self.dp[a] + w * (self.dp[b] - self.dp[a]))
        rr = float(self.rr[a] + w * (self.rr[b] - self.rr[a]))
        if not (self.ok[a] and self.ok[b]):
            why = self.why[a] or self.why[b] or "projection not allowed"
            code = "steep_slope_or_pitch_change" if "pitch" in why else "orientation_uncertain"
            return Attitude(
                mount_pitch_deg + dp,
                rr,
                "mount_plus_imu",
                False,
                code,
                f"M05 orientation: {why} (pitch dev {dp:.1f} deg, roll {rr:.1f} deg)",
            )
        return Attitude(mount_pitch_deg + dp, rr, "mount_plus_imu", True, None, None)


def static_attitude(mount_pitch_deg: float | None, mount_roll_deg: float | None) -> Attitude:
    if mount_pitch_deg is None or mount_roll_deg is None:
        return Attitude(None, None, "mount_static", False, "mount_incomplete", "mount pitch/roll unknown")
    return Attitude(mount_pitch_deg, mount_roll_deg, "mount_static", True, None, None)
