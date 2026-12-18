"""Temporal association of video frames with GNSS and IMU on the device monotonic clock.

Rules (no silent interpolation):
* GNSS positions are interpolated linearly only between two *good* fixes (h_acc <= max_h_acc_m, not mock)
  whose gap is <= max_gnss_gap_s. Otherwise the nearest good fix within nearest_tolerance_s is used
  ("nearest"), else the position is unavailable with a reason.
* Position uncertainty (conservative, linear sum): max h_acc of the bracketing fixes
  + |speed| x frame-time uncertainty (timing error becomes along-track error)
  + |dv| x gap / 4 (deviation from constant velocity inside the gap).
* IMU statistics are taken over a window of +/- max(half frame interval, frame-time uncertainty) (capped).
* IMU uniform resampling interpolates only across gaps <= max_imu_gap_s; longer gaps stay NaN and flagged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

NS = 1_000_000_000
EARTH_R = 6_371_008.8


@dataclass(frozen=True)
class AlignConfig:
    max_gnss_gap_s: float = 2.5
    nearest_tolerance_s: float = 0.5
    max_h_acc_m: float = 30.0
    imu_window_cap_s: float = 0.5
    min_imu_fraction: float = 0.5
    imu_nominal_hz: float = 100.0
    max_imu_gap_s: float = 0.05


@dataclass
class GnssArrays:
    t: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    h_acc: np.ndarray  # NaN when unknown
    speed: np.ndarray  # NaN when unknown
    good: np.ndarray  # bool


@dataclass
class ImuArrays:
    t_acc: np.ndarray
    acc: np.ndarray  # (n,3)
    t_gyr: np.ndarray
    gyr: np.ndarray


def associate_gnss(
    frame_t: np.ndarray, frame_unc: np.ndarray, g: GnssArrays, cfg: AlignConfig
) -> dict[str, np.ndarray]:
    """Vectorised association. Returns arrays (NaN = unavailable) plus status codes 0=unavail,1=interp,2=nearest."""
    n = len(frame_t)
    out = {k: np.full(n, np.nan) for k in ("lat", "lon", "unc", "gap", "speed")}
    status = np.zeros(n, dtype=np.int8)
    reason = np.full(n, "", dtype=object)
    gi = np.flatnonzero(g.good)
    if len(gi) == 0:
        reason[:] = "no good GNSS fixes"
        out["status"] = status
        out["reason"] = reason
        return out
    t = g.t[gi]
    lat, lon, hacc, spd = g.lat[gi], g.lon[gi], g.h_acc[gi], g.speed[gi]
    idx = np.searchsorted(t, frame_t)
    has_prev = idx > 0
    has_next = idx < len(t)
    p = np.clip(idx - 1, 0, len(t) - 1)
    q = np.clip(idx, 0, len(t) - 1)
    gap = (t[q] - t[p]) / NS
    interp = has_prev & has_next & (gap <= cfg.max_gnss_gap_s) & (gap > 0)
    w = np.where(interp, (frame_t - t[p]) / np.maximum(t[q] - t[p], 1), 0.0)
    # local equirectangular interpolation (gap <= a few seconds: error negligible vs GNSS accuracy)
    lat_i = lat[p] + w * (lat[q] - lat[p])
    lon_i = lon[p] + w * (lon[q] - lon[p])
    sp_p, sp_q = spd[p], spd[q]
    both = ~np.isnan(sp_p) & ~np.isnan(sp_q)
    sp = np.where(both, sp_p + w * (sp_q - sp_p), np.where(~np.isnan(sp_p), sp_p, sp_q))
    dist_pq = _haversine(lat[p], lon[p], lat[q], lon[q])
    sp = np.where(np.isnan(sp) & interp & (gap > 0), dist_pq / np.maximum(gap, 1e-9), sp)
    dv = np.abs(np.nan_to_num(spd[q]) - np.nan_to_num(spd[p]))
    hmax = np.fmax(hacc[p], hacc[q])
    unc_i = hmax + np.nan_to_num(sp) * frame_unc / NS + dv * gap / 4
    # nearest fallback
    dprev = np.where(has_prev, np.abs(frame_t - t[p]), np.inf)
    dnext = np.where(has_next, np.abs(t[q] - frame_t), np.inf)
    use_q = dnext < dprev
    nn = np.where(use_q, q, p)
    dnear = np.minimum(dprev, dnext) / NS
    nearest = ~interp & (dnear <= cfg.nearest_tolerance_s)
    unc_n = hacc[nn] + np.nan_to_num(spd[nn]) * (dnear + frame_unc / NS)
    status[interp] = 1
    status[nearest] = 2
    out["lat"] = np.where(interp, lat_i, np.where(nearest, lat[nn], np.nan))
    out["lon"] = np.where(interp, lon_i, np.where(nearest, lon[nn], np.nan))
    out["unc"] = np.where(interp, unc_i, np.where(nearest, unc_n, np.nan))
    out["gap"] = np.where(interp, gap, np.nan)
    out["speed"] = np.where(interp, sp, np.where(nearest, spd[nn], np.nan))
    outside = ~has_prev | ~has_next
    reason[(status == 0) & outside] = "frame outside GNSS coverage"
    reason[(status == 0) & ~outside] = (
        f"GNSS gap > {cfg.max_gnss_gap_s} s and no fix within {cfg.nearest_tolerance_s} s"
    )
    out["status"] = status
    out["reason"] = reason
    return out


def _haversine(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R * np.arcsin(np.minimum(1.0, np.sqrt(a)))


def imu_window_stats(
    frame_t: np.ndarray, half_window_ns: np.ndarray, imu: ImuArrays, cfg: AlignConfig
) -> dict[str, np.ndarray]:
    """Per-frame IMU window statistics using cumulative sums (O(n log n), no per-frame copies)."""
    res: dict[str, np.ndarray] = {}
    for name, t, v in (("acc", imu.t_acc, imu.acc), ("gyr", imu.t_gyr, imu.gyr)):
        if len(t) == 0:
            res[f"{name}_n"] = np.zeros(len(frame_t), dtype=np.int64)
            res[f"{name}_mean"] = np.full(len(frame_t), np.nan)
            res[f"{name}_std"] = np.full(len(frame_t), np.nan)
            continue
        mag = np.linalg.norm(v, axis=1)
        c1 = np.concatenate([[0.0], np.cumsum(mag)])
        c2 = np.concatenate([[0.0], np.cumsum(mag * mag)])
        lo = np.searchsorted(t, frame_t - half_window_ns)
        hi = np.searchsorted(t, frame_t + half_window_ns, side="right")
        cnt = hi - lo
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = (c1[hi] - c1[lo]) / cnt
            var = np.maximum((c2[hi] - c2[lo]) / cnt - mean * mean, 0.0)
        res[f"{name}_n"] = cnt
        res[f"{name}_mean"] = np.where(cnt > 0, mean, np.nan)
        res[f"{name}_std"] = np.where(cnt > 1, np.sqrt(var), np.nan)
    return res


def resample_uniform(
    t: np.ndarray, v: np.ndarray, rate_hz: float, max_gap_s: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Resample (t, v[n,k]) to a uniform grid. Interpolate only inside gaps <= max_gap_s.

    Returns (grid_t, values with NaN in long gaps, flag: 0=interpolated-from-short-gap-or-normal, 1=long gap).
    """
    if len(t) < 2:
        return np.array([], dtype=np.int64), np.empty((0, v.shape[1])), np.array([], dtype=np.int8)
    step = int(round(NS / rate_hz))
    grid = np.arange(t[0], t[-1] + 1, step, dtype=np.int64)
    out = np.column_stack([np.interp(grid, t, v[:, k]) for k in range(v.shape[1])])
    idx = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
    gap = (t[idx] - t[idx - 1]) / NS
    long_gap = gap > max_gap_s
    out[long_gap] = np.nan
    return grid, out, long_gap.astype(np.int8)


def gaps(t: np.ndarray, threshold_s: float) -> list[tuple[int, int, float]]:
    """(start_ns, end_ns, duration_s) of gaps longer than threshold."""
    if len(t) < 2:
        return []
    d = np.diff(t)
    ix = np.flatnonzero(d > threshold_s * NS)
    return [(int(t[i]), int(t[i + 1]), float(d[i] / NS)) for i in ix]


def round_or_none(x: float, nd: int = 3) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)
