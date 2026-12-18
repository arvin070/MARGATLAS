"""GNSS sample validation, spike rejection and stationary-period detection.

Every raw fix is kept in the output with a status; nothing is deleted from the record.
Status codes: ok | rejected:<reason>. Reasons: mock, no_accuracy, low_accuracy, duplicate_time,
outside_recording, spike (implied speed), gate (Kalman innovation test, set later).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np

NS = 1_000_000_000
# Android Location.getAccuracy(): radius of 68 % confidence. For a circular 2-D Gaussian the 68 % radius is
# 1.515 sigma, so the per-axis sigma is h_acc / 1.515.
H_ACC_68_TO_SIGMA = 1.0 / 1.515


@dataclass
class RawGnss:
    t: np.ndarray
    utc_ms: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    h_acc: np.ndarray
    speed: np.ndarray
    speed_acc: np.ndarray
    bearing: np.ndarray
    bearing_acc: np.ndarray
    mock: np.ndarray

    def __len__(self) -> int:
        return len(self.t)


def _f(v: str) -> float:
    return float(v) if v not in ("", None) else np.nan


def load_raw(path: Path) -> RawGnss:
    cols: dict[str, list] = {k: [] for k in ("t", "u", "lat", "lon", "h", "s", "sa", "b", "ba", "m")}
    with path.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            cols["t"].append(int(r["t_mono_ns"]))
            cols["u"].append(int(r["utc_time_ms"]))
            cols["lat"].append(float(r["lat_deg"]))
            cols["lon"].append(float(r["lon_deg"]))
            cols["h"].append(_f(r["h_acc_m"]))
            cols["s"].append(_f(r["speed_mps"]))
            cols["sa"].append(_f(r["speed_acc_mps"]))
            cols["b"].append(_f(r["bearing_deg"]))
            cols["ba"].append(_f(r["bearing_acc_deg"]))
            cols["m"].append(r["is_mock"] == "true")
    a = {k: np.array(v) for k, v in cols.items()}
    return RawGnss(
        a["t"].astype(np.int64),
        a["u"].astype(np.int64),
        a["lat"].astype(float),
        a["lon"].astype(float),
        a["h"].astype(float),
        a["s"].astype(float),
        a["sa"].astype(float),
        a["b"].astype(float),
        a["ba"].astype(float),
        a["m"].astype(bool),
    )


def validate_samples(
    g: RawGnss, max_h_acc_m: float, window: tuple[int | None, int | None], window_tol_s: float = 2.0
) -> np.ndarray:
    """Return an object array of status strings ('ok' or 'rejected:<reason>')."""
    st = np.full(len(g), "ok", dtype=object)
    st[g.mock] = "rejected:mock"
    st[(st == "ok") & np.isnan(g.h_acc)] = "rejected:no_accuracy"
    st[(st == "ok") & (g.h_acc > max_h_acc_m)] = "rejected:low_accuracy"
    dup = np.concatenate([[False], np.diff(g.t) <= 0])
    st[(st == "ok") & dup] = "rejected:duplicate_time"
    lo, hi = window
    tol = int(window_tol_s * NS)
    if lo is not None:
        st[(st == "ok") & (g.t < lo - tol)] = "rejected:outside_recording"
    if hi is not None:
        st[(st == "ok") & (g.t > hi + tol)] = "rejected:outside_recording"
    return st


def reject_spikes(
    t: np.ndarray, e: np.ndarray, n: np.ndarray, h_acc: np.ndarray, ok: np.ndarray, v_max_mps: float
) -> np.ndarray:
    """Mark isolated position spikes: a fix whose implied speed to BOTH neighbours exceeds v_max while the
    neighbours are mutually consistent. Distances get a tolerance of the fixes' accuracy radii.
    Returns a boolean mask of spikes (indices into the full arrays). Iterates until stable."""
    spikes = np.zeros(len(t), dtype=bool)
    for _ in range(5):
        idx = np.flatnonzero(ok & ~spikes)
        if len(idx) < 3:
            break
        tt, ee, nn, hh = t[idx] / NS, e[idx], n[idx], np.nan_to_num(h_acc[idx])

        def vel(i, j, ee=ee, nn=nn, hh=hh, tt=tt):
            d = np.hypot(ee[j] - ee[i], nn[j] - nn[i]) - (hh[i] + hh[j])
            return np.maximum(d, 0) / np.maximum(tt[j] - tt[i], 1e-3)

        i = np.arange(1, len(idx) - 1)
        bad = (vel(i - 1, i) > v_max_mps) & (vel(i, i + 1) > v_max_mps) & (vel(i - 1, i + 1) <= v_max_mps)
        new = idx[i[bad]]
        if not len(new):
            break
        spikes[new] = True
    return spikes


def imu_stationary_at(
    times: np.ndarray,
    imu_t_acc: np.ndarray,
    acc_mag: np.ndarray,
    imu_t_gyr: np.ndarray,
    gyr_mag: np.ndarray,
    half_window_ns: int = NS,
    max_acc_std: float = 0.35,
    max_gyr_mean: float = 0.08,
) -> np.ndarray:
    """Per-time IMU stationarity: 1 = stationary, 0 = moving, -1 = no IMU data in the window."""
    out = np.full(len(times), -1, dtype=np.int8)
    if len(imu_t_acc) < 2:
        return out
    c1 = np.concatenate([[0.0], np.cumsum(acc_mag)])
    c2 = np.concatenate([[0.0], np.cumsum(acc_mag**2)])
    lo = np.searchsorted(imu_t_acc, times - half_window_ns)
    hi = np.searchsorted(imu_t_acc, times + half_window_ns, side="right")
    cnt = hi - lo
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = (c1[hi] - c1[lo]) / cnt
        std = np.sqrt(np.maximum((c2[hi] - c2[lo]) / cnt - mean**2, 0))
    acc_still = std <= max_acc_std
    gyr_still = np.ones(len(times), dtype=bool)
    if len(imu_t_gyr) >= 2:
        g1 = np.concatenate([[0.0], np.cumsum(gyr_mag)])
        glo = np.searchsorted(imu_t_gyr, times - half_window_ns)
        ghi = np.searchsorted(imu_t_gyr, times + half_window_ns, side="right")
        gc = ghi - glo
        with np.errstate(invalid="ignore", divide="ignore"):
            gyr_still = np.where(gc > 0, (g1[ghi] - g1[glo]) / gc <= max_gyr_mean, True)
    has = cnt >= 10
    out[has] = (acc_still & gyr_still)[has].astype(np.int8)
    return out


def stationary_mask(speed: np.ndarray, imu_still: np.ndarray, max_speed_mps: float) -> np.ndarray:
    """Stationary if GNSS Doppler speed is low AND the IMU agrees (or IMU is unavailable at that time)."""
    gnss_slow = np.nan_to_num(speed, nan=np.inf) <= max_speed_mps
    return gnss_slow & (imu_still != 0)


def runs_of(mask: np.ndarray) -> list[tuple[int, int]]:
    """[start, end] inclusive index runs where mask is True."""
    out = []
    i = 0
    n = len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j + 1 < n and mask[j + 1]:
                j += 1
            out.append((i, j))
            i = j + 1
        else:
            i += 1
    return out
