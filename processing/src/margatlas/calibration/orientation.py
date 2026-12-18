"""Smartphone orientation (tilt) from accelerometer + gyroscope, and gravity compensation.

Complementary filter on the gravity ("up") unit vector in the device frame:
* predict: rotate u with the gyroscope (u is fixed in the world, the device rotates): u <- exp(-[w]x dt) u
* correct: blend towards the accelerometer direction with gain alpha = dt / (tau + dt), only when the
  specific-force magnitude is within accel_gate of g AND its direction is within angle_gate_deg of the
  gyro-predicted up vector (horizontal braking/turning acceleration barely changes the magnitude but tilts
  the direction). If corrections are rejected for longer than reacquire_s, the next one is applied anyway so
  gyro drift cannot lock the filter out (flagged by accel_used).
Yaw is unobservable without a magnetometer and is not estimated.

Gravity compensation: linear acceleration (device frame) = a_measured - g * u.
Limitations: sustained acceleration (long braking/turning) still biases tilt with time constant tau;
gyroscope bias is not estimated (sensor-calibrated values from Android are assumed).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .frames import angles_from_up_in_camera, r_device_from_camera

G = 9.80665


@dataclass(frozen=True)
class FilterConfig:
    tau_s: float = 2.0
    accel_gate_mps2: float = 1.0
    angle_gate_deg: float = 5.0
    reacquire_s: float = 5.0


@dataclass
class OrientationTrack:
    t_ns: np.ndarray
    up_dev: np.ndarray  # (n,3) unit up vector in device frame
    accel_used: np.ndarray  # bool: accelerometer correction applied
    linear_acc_dev: np.ndarray  # (n,3) gravity-compensated acceleration (device frame)

    def camera_angles(self, display_rotation_deg: int) -> tuple[np.ndarray, np.ndarray]:
        R = r_device_from_camera(display_rotation_deg)
        up_cam = self.up_dev @ R  # = (R^T u)^T
        pr = np.array([angles_from_up_in_camera(u) for u in up_cam])
        return pr[:, 0], pr[:, 1]


def tilt_from_accel(a: np.ndarray) -> np.ndarray:
    a = np.asarray(a, float)
    return a / np.linalg.norm(a, axis=-1, keepdims=True)


def _rodrigues_rotate(u: np.ndarray, w: np.ndarray, dt: float) -> np.ndarray:
    """Rotate vector u by angle |w| dt about -w (world-fixed vector seen from a rotating frame)."""
    th = np.linalg.norm(w) * dt
    if th < 1e-12:
        return u
    k = -w / np.linalg.norm(w)
    return u * np.cos(th) + np.cross(k, u) * np.sin(th) + k * np.dot(k, u) * (1 - np.cos(th))


def complementary_filter(
    t_acc: np.ndarray, acc: np.ndarray, t_gyr: np.ndarray, gyr: np.ndarray, cfg: FilterConfig = FilterConfig()
) -> OrientationTrack:
    """Outputs at accelerometer timestamps. Gyro samples are integrated between accelerometer samples."""
    n = len(t_acc)
    if n == 0:
        raise ValueError("no accelerometer samples")
    up = np.zeros((n, 3))
    used = np.zeros(n, dtype=bool)
    u = tilt_from_accel(acc[0])
    gi = 0
    t_prev = t_acc[0]
    last_used = t_acc[0]
    for k in range(n):
        t = t_acc[k]
        # integrate gyro from t_prev to t (zero-order hold of each gyro sample)
        while len(t_gyr) and gi < len(t_gyr) and t_gyr[gi] <= t:
            t_next = t_gyr[gi + 1] if gi + 1 < len(t_gyr) else t
            seg_end = min(t, t_next)
            seg_start = max(t_prev, t_gyr[gi])
            if seg_end > seg_start:
                u = _rodrigues_rotate(u, gyr[gi], (seg_end - seg_start) / 1e9)
            if t_next <= t:
                gi += 1
            else:
                break
        dt = max((t - t_prev) / 1e9, 1e-4) if k else 0.0
        m = np.linalg.norm(acc[k])
        ang = np.degrees(np.arccos(np.clip(np.dot(u, acc[k] / m), -1, 1))) if m > 0 else 180.0
        consistent = abs(m - G) <= cfg.accel_gate_mps2 and ang <= cfg.angle_gate_deg
        if k == 0 or consistent or (t - last_used) / 1e9 > cfg.reacquire_s:
            alpha = 1.0 if k == 0 else dt / (cfg.tau_s + dt)
            u = (1 - alpha) * u + alpha * acc[k] / m
            used[k] = True
            last_used = t
        u = u / np.linalg.norm(u)
        up[k] = u
        t_prev = t
    lin = acc - G * up
    return OrientationTrack(np.asarray(t_acc), up, used, lin)
