"""Vehicle heading from GNSS course + IMU yaw rate (M10).

* Yaw rate about the vertical: omega_up = gyro . u, with u the gravity "up" unit vector in the device frame from
  the M05 complementary filter (works for any phone orientation in the mount).
* Gyro-to-heading calibration: heading rate from consecutive GNSS courses (M04, valid only when moving) is
  regressed on the mean omega_up over the same interval, rate = s * omega_up + b. The scale s absorbs the sign
  convention (a right-handed gyro about "up" gives s ~ -1 for a clockwise heading) and any mount/axis ambiguity;
  it is estimated robustly only when the survey contains enough turning, otherwise the physical default s = -1 is
  used and flagged.
* Fusion: Kalman filter on (heading, rate bias) at 10 Hz driven by the calibrated yaw rate, corrected by GNSS
  course with its M04 sigma (only when moving), followed by a Rauch-Tung-Striebel smoother. The gyro bridges slow
  segments, stops and short GNSS gaps with growing uncertainty; without gyro data the GNSS course is interpolated.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..calibration.orientation import complementary_filter


@dataclass(frozen=True)
class HeadingParams:
    grid_hz: float = 10.0
    gyro_noise_dps: float = 0.3  # per sqrt(s): heading random walk from gyro noise / vibration
    bias_walk_dps_per_sqrt_s: float = 0.01
    initial_bias_sigma_dps: float = 0.5
    min_turn_std_dps: float = 1.0
    min_pairs: int = 20
    max_gnss_dt_s: float = 2.5
    max_bridge_s: float = 30.0  # gyro-only bridging beyond this marks heading invalid


@dataclass
class HeadingSolution:
    t: np.ndarray  # ns
    heading_deg: np.ndarray
    sigma_deg: np.ndarray
    yaw_rate_dps: np.ndarray
    source: np.ndarray  # "fused" | "gnss_only" | "none"
    calibration: dict

    def at(self, t_ns: int) -> tuple[float, float, float] | None:
        if not len(self.t) or t_ns < self.t[0] or t_ns > self.t[-1]:
            return None
        i = int(np.clip(np.searchsorted(self.t, t_ns), 1, len(self.t) - 1))
        a, b = i - 1, i
        if np.isnan(self.heading_deg[a]) or np.isnan(self.heading_deg[b]):
            return None
        w = (t_ns - self.t[a]) / max(self.t[b] - self.t[a], 1)
        d = (self.heading_deg[b] - self.heading_deg[a] + 180) % 360 - 180
        return (
            float((self.heading_deg[a] + w * d) % 360),
            float(max(self.sigma_deg[a], self.sigma_deg[b])),
            float(self.yaw_rate_dps[a] + w * (self.yaw_rate_dps[b] - self.yaw_rate_dps[a])),
        )


def yaw_rate_up(t_acc, acc, t_gyr, gyr) -> tuple[np.ndarray, np.ndarray]:
    """omega_up (rad/s) at gyroscope timestamps."""
    tr = complementary_filter(
        np.asarray(t_acc, np.int64), np.asarray(acc, float), np.asarray(t_gyr, np.int64), np.asarray(gyr, float)
    )
    up = np.column_stack([np.interp(t_gyr, tr.t_ns, tr.up_dev[:, k]) for k in range(3)])
    up /= np.linalg.norm(up, axis=1, keepdims=True)
    return np.asarray(t_gyr, np.int64), np.einsum("ij,ij->i", np.asarray(gyr, float), up)


def _grid_mean(t_src, v_src, grid, half) -> np.ndarray:
    out = np.full(len(grid), np.nan)
    if not len(t_src):
        return out
    cs = np.concatenate([[0.0], np.cumsum(v_src)])
    lo = np.searchsorted(t_src, grid - half)
    hi = np.searchsorted(t_src, grid + half)
    n = hi - lo
    ok = n > 0
    out[ok] = (cs[hi[ok]] - cs[lo[ok]]) / n[ok]
    return out


def calibrate_gyro(t_h, h_deg, t_w, w_up, p: HeadingParams) -> dict:
    """Robust regression of GNSS heading rate on mean omega_up between consecutive valid GNSS courses."""
    ok = ~np.isnan(h_deg)
    th, hh = t_h[ok], h_deg[ok]
    rates, ws = [], []
    cs = np.concatenate([[0.0], np.cumsum(w_up)])
    for k in range(len(th) - 1):
        dt = (th[k + 1] - th[k]) / 1e9
        if not 0 < dt <= p.max_gnss_dt_s:
            continue
        lo, hi = np.searchsorted(t_w, th[k]), np.searchsorted(t_w, th[k + 1])
        if hi - lo < 3:
            continue
        rates.append(np.radians((hh[k + 1] - hh[k] + 180) % 360 - 180) / dt)
        ws.append((cs[hi] - cs[lo]) / (hi - lo))
    rates, ws = np.array(rates), np.array(ws)
    out = {"pairs": int(len(rates)), "scale": -1.0, "bias_dps": 0.0, "status": "default_sign_right_handed"}
    if len(rates) < p.min_pairs:
        out["note"] = "too few moving GNSS course pairs: physical default scale -1 (right-handed gyro), bias 0"
        return out
    if np.degrees(np.std(ws)) < p.min_turn_std_dps:
        b = float(np.median(rates + ws))
        out |= {
            "bias_dps": round(float(np.degrees(b)), 4),
            "note": "too little turning to estimate the scale: default -1",
        }
        return out
    A = np.column_stack([ws, np.ones(len(ws))])
    keep = np.ones(len(ws), bool)
    for _ in range(5):
        coef, *_ = np.linalg.lstsq(A[keep], rates[keep], rcond=None)
        r = rates - A @ coef
        s = 1.4826 * np.median(np.abs(r[keep])) + 1e-6
        keep = np.abs(r) <= 3 * s
    scale, bias = float(coef[0]), float(coef[1])
    status = "estimated" if 0.8 <= abs(scale) <= 1.2 else "implausible_scale_default_used"
    if status != "estimated":
        scale, bias = -1.0, float(np.median(rates + ws))
    sign = "right_handed_up(-1)" if scale < 0 else "opposite_sign(+1): check the phone/IMU axis convention"
    return out | {
        "scale": round(scale, 4),
        "bias_dps": round(float(np.degrees(bias)), 4),
        "status": status,
        "sign": sign,
        "residual_dps": round(float(np.degrees(s)), 4),
    }


def fuse_heading(
    t_h: np.ndarray,
    h_deg: np.ndarray,
    h_sig_deg: np.ndarray,
    t_w: np.ndarray | None,
    w_up: np.ndarray | None,
    p: HeadingParams = HeadingParams(),
) -> HeadingSolution:
    t_h = np.asarray(t_h, np.int64)
    valid_h = ~np.isnan(h_deg)
    if not valid_h.any():
        raise ValueError("no GNSS course available (vehicle never moving or no GNSS): heading cannot be estimated")
    t0 = int(min(t_h[0], t_w[0] if t_w is not None and len(t_w) else t_h[0]))
    t1 = int(max(t_h[-1], t_w[-1] if t_w is not None and len(t_w) else t_h[-1]))
    step = int(1e9 / p.grid_hz)
    grid = np.arange(t0, t1 + step, step, dtype=np.int64)
    if t_w is None or not len(t_w):
        hu = np.degrees(np.unwrap(np.radians(h_deg[valid_h])))
        th = t_h[valid_h]
        hd = np.interp(grid, th, hu)
        sd = np.interp(grid, th, h_sig_deg[valid_h])
        j = np.clip(np.searchsorted(th, grid), 1, len(th) - 1) if len(th) > 1 else np.zeros(len(grid), int)
        gap = np.minimum(np.abs(grid - th[j - 1]), np.abs(th[j] - grid)) / 1e9 if len(th) > 1 else np.zeros(len(grid))
        sd = np.where(gap > p.max_gnss_dt_s, np.nan, sd)
        hd = np.where(np.isnan(sd), np.nan, hd % 360)
        rate = np.gradient(np.degrees(np.unwrap(np.radians(np.nan_to_num(hd)))), grid / 1e9)
        return HeadingSolution(grid, hd, sd, rate, np.where(np.isnan(sd), "none", "gnss_only"), {"status": "no_gyro"})
    cal = calibrate_gyro(t_h, h_deg, t_w, w_up, p)
    w = _grid_mean(t_w, w_up, grid, step / 2)
    w = np.where(np.isnan(w), 0.0, w)
    rate_in = cal["scale"] * w  # rad/s, before bias
    dt = step / 1e9
    n = len(grid)
    # GNSS course measurements mapped to the grid
    meas = np.full(n, np.nan)
    msig = np.full(n, np.nan)
    idx = np.clip(np.round((t_h[valid_h] - t0) / step).astype(int), 0, n - 1)
    meas[idx] = np.radians(h_deg[valid_h])
    msig[idx] = np.radians(np.maximum(h_sig_deg[valid_h], 0.5))
    x = np.zeros((n, 2))
    P = np.zeros((n, 2, 2))
    xp = np.zeros((n, 2))
    Pp = np.zeros((n, 2, 2))
    first = int(np.argmax(~np.isnan(meas)))
    xk = np.array([meas[first], np.radians(cal["bias_dps"])])
    Pk = np.diag([msig[first] ** 2, np.radians(p.initial_bias_sigma_dps) ** 2])
    F = np.array([[1.0, dt], [0.0, 1.0]])
    Q = np.diag([np.radians(p.gyro_noise_dps) ** 2 * dt, np.radians(p.bias_walk_dps_per_sqrt_s) ** 2 * dt])
    last_meas = np.full(n, np.inf)
    since = np.inf
    for k in range(n):
        if k > 0:
            xk = F @ xk + np.array([rate_in[k - 1] * dt, 0.0])
            Pk = F @ Pk @ F.T + Q
        xp[k], Pp[k] = xk, Pk
        if not np.isnan(meas[k]):
            r = (meas[k] - xk[0] + np.pi) % (2 * np.pi) - np.pi
            S = Pk[0, 0] + msig[k] ** 2
            Kg = Pk[:, 0] / S
            xk = xk + Kg * r
            Pk = Pk - np.outer(Kg, Pk[0, :])
            since = 0.0
        else:
            since += dt
        last_meas[k] = since
        x[k], P[k] = xk, Pk
    xs, Ps = x.copy(), P.copy()
    for k in range(n - 2, -1, -1):  # RTS smoother
        C = P[k] @ F.T @ np.linalg.inv(Pp[k + 1])
        dx = xs[k + 1] - xp[k + 1]
        dx[0] = (dx[0] + np.pi) % (2 * np.pi) - np.pi
        xs[k] = x[k] + C @ dx
        Ps[k] = P[k] + C @ (Ps[k + 1] - Pp[k + 1]) @ C.T
    # distance (s) to the nearest GNSS course, forwards or backwards: bridging length
    nxt = np.full(n, np.inf)
    s2 = np.inf
    for k in range(n - 1, -1, -1):
        s2 = 0.0 if not np.isnan(meas[k]) else s2 + dt
        nxt[k] = s2
    bridge = np.minimum(last_meas, nxt)
    sig = np.degrees(np.sqrt(np.maximum(Ps[:, 0, 0], 0)))
    hd = np.degrees(xs[:, 0]) % 360
    ok = bridge <= p.max_bridge_s
    yaw = np.degrees(rate_in + xs[:, 1])
    return HeadingSolution(
        grid,
        np.where(ok, hd, np.nan),
        np.where(ok, sig, np.nan),
        yaw,
        np.where(ok, "fused", "none"),
        cal,
    )
