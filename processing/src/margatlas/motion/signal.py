"""M11 signal processing: timestamp cleaning, irregular sampling, orientation / gravity compensation, IMU frame
transformation (device -> vehicle) and noise filtering.

* Timestamps: sorted, exact duplicates and backwards steps removed, gaps reported; resampled to a uniform 100 Hz
  grid interpolating only inside gaps <= 50 ms (longer gaps stay NaN and split the signal into segments).
* Gravity: M05 complementary filter (accelerometer + gyroscope) gives the gravity "up" unit vector in the device
  frame per sample, so the vertical axis follows mount orientation changes. Without a gyroscope a 0.5 s low-pass
  of the accelerometer is used (flagged: braking/cornering then leak into tilt).
* Vertical linear acceleration a_z = (a - g u) . u; horizontal linear acceleration a_h = (a - g u) - a_z u.
* Forward axis: from the M05 mount (R_vehicle_from_camera, display rotation) when available, otherwise estimated
  as the horizontal device direction whose linear acceleration best matches the GNSS longitudinal acceleration
  (dv/dt). Lateral = up x forward. Without either, only vertical/total horizontal values are produced.
* IMU-GNSS timing: the lag between IMU longitudinal acceleration (low-passed) and GNSS dv/dt is estimated by
  cross-correlation (+-2 s) and reported; event times are corrected by it when it is significant.
* Filtering: zero-phase Butterworth band-pass 0.5-25 Hz (vertical vibration of the vehicle body and wheels),
  high-pass 25 Hz kept separately as the "high-frequency" band (engine / mount buzz).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.signal import butter, sosfiltfilt

from ..calibration.orientation import G, complementary_filter
from ..ingest.align import resample_uniform

NS = 1_000_000_000


@dataclass
class TimingReport:
    samples_in: int
    duplicates_removed: int
    backwards_removed: int
    median_dt_ms: float | None
    jitter_ms: float | None
    rate_hz: float | None
    gaps_over_50ms: int
    longest_gap_s: float


def clean_timestamps(t: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray, TimingReport]:
    t = np.asarray(t, np.int64)
    v = np.asarray(v, float).reshape(-1, 3)
    n0 = len(t)
    back = 0
    if n0:
        # drop samples that go backwards relative to the running maximum (clock glitches), then exact duplicates
        runmax = np.maximum.accumulate(t)
        keep = t >= runmax
        back = int((~keep).sum())
        t, v = t[keep], v[keep]
    dup = 0
    if len(t):
        k = np.concatenate([[True], np.diff(t) > 0])
        dup = int((~k).sum())
        t, v = t[k], v[k]
    d = np.diff(t) / 1e6 if len(t) > 1 else np.array([])
    rep = TimingReport(
        n0,
        dup,
        back,
        float(np.median(d)) if len(d) else None,
        float(1.4826 * np.median(np.abs(d - np.median(d)))) if len(d) else None,
        float(1000 / np.median(d)) if len(d) and np.median(d) > 0 else None,
        int((d > 50).sum()) if len(d) else 0,
        float(d.max() / 1000) if len(d) else 0.0,
    )
    return t, v, rep


@dataclass
class MotionSignals:
    t: np.ndarray  # uniform grid (ns)
    fs: float
    acc: np.ndarray  # device frame, NaN in long gaps
    gyr: np.ndarray | None
    up: np.ndarray  # gravity up unit vector (device frame)
    a_z: np.ndarray  # vertical linear acceleration (m/s^2), unfiltered
    a_z_bp: np.ndarray  # band-passed 0.5-25 Hz
    a_z_hf: np.ndarray  # > 25 Hz
    a_h: np.ndarray  # horizontal linear acceleration vectors (device frame)
    a_long: np.ndarray | None
    a_lat: np.ndarray | None
    pitch_rate: np.ndarray | None  # rad/s about the lateral axis
    forward_source: str  # mount | gnss_correlation | unknown
    orientation_source: str  # accel_gyro_filter | accel_lowpass
    valid: np.ndarray  # bool: sample inside a measured stretch
    timing: dict = field(default_factory=dict)


def _segments(valid: np.ndarray) -> list[tuple[int, int]]:
    out, i, n = [], 0, len(valid)
    while i < n:
        if not valid[i]:
            i += 1
            continue
        j = i
        while j < n and valid[j]:
            j += 1
        out.append((i, j))
        i = j
    return out


def _filt(x: np.ndarray, sos, valid) -> np.ndarray:
    y = np.full_like(x, np.nan)
    for a, b in _segments(valid):
        if b - a > 3 * 30:
            y[a:b] = sosfiltfilt(sos, x[a:b])
    return y


def _lowpass_up(acc: np.ndarray, fs: float, valid) -> np.ndarray:
    sos = butter(2, 0.5 / (fs / 2), btype="low", output="sos")  # 0.5 Hz: gravity direction only
    sm = np.column_stack([_filt(np.where(valid, acc[:, k], 0.0), sos, valid) for k in range(3)])
    sm = np.where(np.isnan(sm), acc, sm)
    return sm / np.maximum(np.linalg.norm(sm, axis=1, keepdims=True), 1e-9)


def forward_from_gnss(
    a_h: np.ndarray, t: np.ndarray, t_speed: np.ndarray, speed: np.ndarray, fs: float, valid
) -> tuple[np.ndarray | None, float]:
    """Horizontal device direction best matching GNSS longitudinal acceleration (and the match correlation)."""
    if len(t_speed) < 10:
        return None, 0.0
    ts = t_speed / 1e9
    acc_g = np.gradient(speed, ts)
    ag = np.interp(t / 1e9, ts, acc_g)
    sos = butter(2, 0.3 / (fs / 2), btype="low", output="sos")
    ah = np.column_stack([_filt(np.where(valid, a_h[:, k], 0.0), sos, valid) for k in range(3)])
    ok = valid & ~np.isnan(ah).any(axis=1)
    if ok.sum() < fs * 20 or np.std(ag[ok]) < 0.1:
        return None, 0.0
    f = ah[ok].T @ ag[ok]
    nf = np.linalg.norm(f)
    if nf < 1e-9:
        return None, 0.0
    f /= nf
    r = float(np.corrcoef(ah[ok] @ f, ag[ok])[0, 1])
    return f, r


def estimate_lag(
    t: np.ndarray, a_long: np.ndarray, t_speed: np.ndarray, speed: np.ndarray, fs: float, valid, max_lag_s: float = 2.0
) -> tuple[float | None, float]:
    """Lag (s) to ADD to IMU times so IMU longitudinal acceleration best matches GNSS dv/dt."""
    if a_long is None or len(t_speed) < 10:
        return None, 0.0
    ts = t_speed / 1e9
    ag = np.interp(t / 1e9, ts, np.gradient(speed, ts))
    sos = butter(2, 0.3 / (fs / 2), btype="low", output="sos")
    al = _filt(np.where(valid, a_long, 0.0), sos, valid)
    ok = valid & ~np.isnan(al)
    x, y = np.where(ok, al, 0.0), np.where(ok, ag, 0.0)
    x, y = x - x[ok].mean(), y - y[ok].mean()
    best, bl = -2.0, None
    step = max(1, int(fs * 0.02))
    for lag in range(-int(max_lag_s * fs), int(max_lag_s * fs) + 1, step):
        if lag >= 0:
            c = np.dot(x[: len(x) - lag], y[lag:])
        else:
            c = np.dot(x[-lag:], y[: len(y) + lag])
        c /= np.sqrt(np.dot(x, x) * np.dot(y, y)) + 1e-12
        if c > best:
            best, bl = c, lag / fs
    return bl, float(best)


def process_imu(
    t_acc,
    acc,
    t_gyr=None,
    gyr=None,
    *,
    fs: float = 100.0,
    max_gap_s: float = 0.05,
    R_vehicle_from_device: np.ndarray | None = None,
    t_speed: np.ndarray | None = None,
    speed: np.ndarray | None = None,
) -> MotionSignals:
    if t_acc is None or len(t_acc) < 2 * fs:
        raise ValueError("accelerometer data missing or too short: motion analysis needs an accelerometer")
    ta, a, rep_a = clean_timestamps(t_acc, acc)
    grid, A, flag = resample_uniform(ta, a, fs, max_gap_s)
    valid = ~np.isnan(A).any(axis=1)
    timing = {"accelerometer": rep_a.__dict__}
    G_ = None
    osrc = "accel_lowpass"
    if t_gyr is not None and len(t_gyr) > fs:
        tg, g, rep_g = clean_timestamps(t_gyr, gyr)
        timing["gyroscope"] = rep_g.__dict__
        Gg = np.column_stack([np.interp(grid, tg, g[:, k]) for k in range(3)])
        idx = np.clip(np.searchsorted(tg, grid), 1, len(tg) - 1)
        gyr_ok = (tg[idx] - tg[idx - 1]) / NS <= max_gap_s
        G_ = np.where(gyr_ok[:, None], Gg, np.nan)
        tr = complementary_filter(grid[valid], A[valid], tg, g)
        up = np.full_like(A, np.nan)
        up[valid] = tr.up_dev
        osrc = "accel_gyro_filter"
    else:
        up = _lowpass_up(np.where(valid[:, None], A, 0.0), fs, valid)
        up[~valid] = np.nan
    lin = A - G * up
    a_z = np.einsum("ij,ij->i", lin, up)
    a_h = lin - a_z[:, None] * up
    nyq = fs / 2
    bp = butter(4, [0.5 / nyq, min(25.0, nyq * 0.9) / nyq], btype="band", output="sos")
    hp = butter(4, min(25.0, nyq * 0.9) / nyq, btype="high", output="sos")
    a_bp = _filt(np.where(valid, a_z, 0.0), bp, valid)
    a_hf = _filt(np.where(valid, a_z, 0.0), hp, valid)
    fwd_src, f = "unknown", None
    if R_vehicle_from_device is not None:
        f_dev = R_vehicle_from_device.T @ np.array([1.0, 0.0, 0.0])
        f = f_dev
        fwd_src = "mount"
    elif t_speed is not None and speed is not None:
        f, r = forward_from_gnss(a_h, grid, t_speed, speed, fs, valid)
        timing["forward_axis_correlation"] = round(r, 3)
        if f is not None and r >= 0.5:
            fwd_src = "gnss_correlation"
        else:
            f = None
    a_long = a_lat = pr = None
    if f is not None:
        fh = f[None, :] - np.einsum("ij,j->i", up, f)[:, None] * up  # project on the horizontal plane per sample
        fh /= np.maximum(np.linalg.norm(fh, axis=1, keepdims=True), 1e-9)
        lat = np.cross(up, fh)
        a_long = np.einsum("ij,ij->i", a_h, fh)
        a_lat = np.einsum("ij,ij->i", a_h, lat)
        if G_ is not None:
            pr = np.einsum("ij,ij->i", G_, lat)
    if a_long is not None and t_speed is not None:
        lag, c = estimate_lag(grid, a_long, t_speed, speed, fs, valid)
        timing["imu_to_gnss_lag_s"] = lag
        timing["lag_correlation"] = round(c, 3)
    return MotionSignals(grid, fs, A, G_, up, a_z, a_bp, a_hf, a_h, a_long, a_lat, pr, fwd_src, osrc, valid, timing)
