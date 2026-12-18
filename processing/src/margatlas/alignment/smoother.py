"""Constant-velocity Kalman filter + Rauch-Tung-Striebel smoother in the local metric frame (E, N).

State x = [E, N, vE, vN]. Measurements per fix:
* position, R = (h_acc / 1.515)^2 I  (Android 68 % radius -> per-axis sigma);
* Doppler velocity from speed + bearing when speed >= min_doppler_speed, with along-track sigma from
  speed accuracy and cross-track sigma = speed x bearing accuracy;
* zero velocity (ZUPT) during detected stationary periods, so stationary GNSS drift adds no length.
Innovation gating (chi-square, 2 dof, p = 0.999) rejects position outliers; rejected fixes are reported.

Limitation: GNSS errors are time-correlated (multipath, atmosphere); a white-noise measurement model makes
the stated sigmas optimistic. Process noise q is a tuning parameter, not a measured property of the vehicle.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

CHI2_2DOF_999 = 13.8155


@dataclass(frozen=True)
class SmootherConfig:
    accel_psd: float = 1.0  # m^2/s^3, white-acceleration process noise (tuning)
    min_doppler_speed_mps: float = 1.0
    default_speed_acc_mps: float = 0.5
    default_bearing_acc_deg: float = 10.0
    zupt_sigma_mps: float = 0.05
    gate_chi2: float = CHI2_2DOF_999
    gate_min_sigma_m: float = 2.0  # never gate tighter than this (protects against optimistic h_acc)


@dataclass
class SmoothResult:
    x: np.ndarray  # (n, 4) smoothed states
    P: np.ndarray  # (n, 4, 4) smoothed covariances
    gated: np.ndarray  # bool, position measurement rejected by the innovation gate


def _F(dt: float) -> np.ndarray:
    return np.array([[1, 0, dt, 0], [0, 1, 0, dt], [0, 0, 1, 0], [0, 0, 0, 1]], float)


def _Q(dt: float, q: float) -> np.ndarray:
    a, b, c = dt**3 / 3, dt**2 / 2, dt
    return q * np.array([[a, 0, b, 0], [0, a, 0, b], [b, 0, c, 0], [0, b, 0, c]], float)


def _update(x, P, z, H, R):
    y = z - H @ x
    S = H @ P @ H.T + R
    K = P @ H.T @ np.linalg.inv(S)
    x = x + K @ y
    ikh = np.eye(4) - K @ H
    P = ikh @ P @ ikh.T + K @ R @ K.T  # Joseph form
    return x, P


def smooth(
    t_s: np.ndarray,
    e: np.ndarray,
    n: np.ndarray,
    sigma_pos: np.ndarray,
    speed: np.ndarray,
    speed_acc: np.ndarray,
    bearing_deg: np.ndarray,
    bearing_acc_deg: np.ndarray,
    stationary: np.ndarray,
    cfg: SmootherConfig,
) -> SmoothResult:
    m = len(t_s)
    xs_f = np.zeros((m, 4))
    Ps_f = np.zeros((m, 4, 4))
    xs_p = np.zeros((m, 4))
    Ps_p = np.zeros((m, 4, 4))
    gated = np.zeros(m, dtype=bool)
    Hp = np.array([[1, 0, 0, 0], [0, 1, 0, 0]], float)
    Hv = np.array([[0, 0, 1, 0], [0, 0, 0, 1]], float)
    x = np.array([e[0], n[0], 0.0, 0.0])
    P = np.diag([sigma_pos[0] ** 2, sigma_pos[0] ** 2, 25.0, 25.0])
    for k in range(m):
        if k > 0:
            dt = max(t_s[k] - t_s[k - 1], 1e-3)
            F = _F(dt)
            x = F @ x
            P = F @ P @ F.T + _Q(dt, cfg.accel_psd)
        xs_p[k], Ps_p[k] = x, P
        # position with gating
        sp = max(sigma_pos[k], 1e-3)
        R = np.eye(2) * sp**2
        y = np.array([e[k], n[k]]) - Hp @ x
        S = Hp @ P @ Hp.T + R
        S_gate = S + np.eye(2) * max(cfg.gate_min_sigma_m**2 - sp**2, 0)
        if k > 0 and float(y @ np.linalg.solve(S_gate, y)) > cfg.gate_chi2:
            gated[k] = True
        else:
            x, P = _update(x, P, np.array([e[k], n[k]]), Hp, R)
        # velocity: ZUPT when stationary, Doppler otherwise
        if stationary[k]:
            x, P = _update(x, P, np.zeros(2), Hv, np.eye(2) * cfg.zupt_sigma_mps**2)
        elif not np.isnan(speed[k]) and speed[k] >= cfg.min_doppler_speed_mps and not np.isnan(bearing_deg[k]):
            b = np.radians(bearing_deg[k])
            s = speed[k]
            sa = speed_acc[k] if not np.isnan(speed_acc[k]) else cfg.default_speed_acc_mps
            ba = np.radians(bearing_acc_deg[k] if not np.isnan(bearing_acc_deg[k]) else cfg.default_bearing_acc_deg)
            u_along = np.array([np.sin(b), np.cos(b)])  # (E, N) unit vector of travel
            u_cross = np.array([np.cos(b), -np.sin(b)])
            Rv = sa**2 * np.outer(u_along, u_along) + (s * ba) ** 2 * np.outer(u_cross, u_cross) + np.eye(2) * 1e-6
            x, P = _update(x, P, s * u_along, Hv, Rv)
        xs_f[k], Ps_f[k] = x, P
    # RTS backward pass
    xs = xs_f.copy()
    Ps = Ps_f.copy()
    for k in range(m - 2, -1, -1):
        dt = max(t_s[k + 1] - t_s[k], 1e-3)
        F = _F(dt)
        C = Ps_f[k] @ F.T @ np.linalg.inv(Ps_p[k + 1])
        xs[k] = xs_f[k] + C @ (xs[k + 1] - xs_p[k + 1])
        Ps[k] = Ps_f[k] + C @ (Ps[k + 1] - Ps_p[k + 1]) @ C.T
    return SmoothResult(xs, Ps, gated)


def heading_deg(x: np.ndarray, P: np.ndarray, min_speed_mps: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Heading (deg clockwise from grid north of the local CRS) and 1-sigma uncertainty; NaN when slow."""
    ve, vn = x[:, 2], x[:, 3]
    sp = np.hypot(ve, vn)
    h = (np.degrees(np.arctan2(ve, vn)) + 360) % 360
    # linearised: sigma_theta^2 = (vn^2 var_ve + ve^2 var_vn - 2 ve vn cov) / sp^4
    var = (vn**2 * P[:, 2, 2] + ve**2 * P[:, 3, 3] - 2 * ve * vn * P[:, 2, 3]) / np.maximum(sp, 1e-9) ** 4
    sig = np.degrees(np.sqrt(np.maximum(var, 0)))
    slow = sp < min_speed_mps
    return np.where(slow, np.nan, h), np.where(slow, np.nan, sig)
