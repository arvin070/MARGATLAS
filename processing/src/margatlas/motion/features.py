"""M11 explainable features: windowed RMS / FFT bands / speed normalisation, vibration peaks and events, mount
quality. All accelerations in m/s^2 (vertical, gravity removed); frequencies in Hz; spatial frequency in cycles/m.

Window features (1 s windows, 0.5 s hop): rms_z (band-passed), peak_abs_z, crest = peak/rms, kurtosis, FFT band
energies (Hann window) 0.5-3 Hz (body bounce), 3-8 Hz, 8-20 Hz (wheel hop / impacts), >25 Hz rms (engine / mount),
dominant frequency, speed, spatial frequency = f/v, and a speed-normalised vibration index:
    log(rms_z) = log(a) + b log(v)   fitted robustly over the survey's moving windows,
    vib_index = rms_z / (a v^b)      (1.0 = typical for this vehicle, mount and speed)
These are smartphone vibration indices for ONE vehicle + mount: they are not IRI and not comparable across
vehicles without calibration.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .signal import MotionSignals

BANDS = {"e_0p5_3hz": (0.5, 3.0), "e_3_8hz": (3.0, 8.0), "e_8_20hz": (8.0, 20.0)}


def _kurt(x):
    x = x - x.mean()
    s2 = np.mean(x * x)
    return float(np.mean(x**4) / (s2 * s2)) if s2 > 0 else 0.0


@dataclass(frozen=True)
class WindowParams:
    win_s: float = 1.0
    hop_s: float = 0.5
    min_valid: float = 0.9
    moving_speed_mps: float = 2.0


def windows(sig: MotionSignals, speed_at, p: WindowParams = WindowParams()) -> list[dict]:
    n = int(p.win_s * sig.fs)
    h = int(p.hop_s * sig.fs)
    out = []
    freqs = np.fft.rfftfreq(n, 1 / sig.fs)
    hann = np.hanning(n)
    for i0 in range(0, len(sig.t) - n + 1, h):
        sl = slice(i0, i0 + n)
        v = sig.valid[sl] & ~np.isnan(sig.a_z_bp[sl])
        frac = float(v.mean())
        tc = int(sig.t[i0 + n // 2])
        sp = speed_at(tc)
        rec = {"t_mono_ns": tc, "valid_fraction": round(frac, 3), "speed_mps": None if sp is None else round(sp, 3)}
        if frac < p.min_valid:
            out.append(rec | {"rms_z": None})
            continue
        x = np.where(v, sig.a_z_bp[sl], 0.0)
        rms = float(np.sqrt(np.mean(x[v] ** 2)))
        pk = float(np.max(np.abs(x)))
        X = np.abs(np.fft.rfft((x - x.mean()) * hann)) ** 2
        tot = X[(freqs >= 0.5) & (freqs <= 25)].sum() + 1e-12
        rec |= {
            "rms_z": round(rms, 5),
            "peak_abs_z": round(pk, 4),
            "crest": round(pk / max(rms, 1e-6), 3),
            "kurtosis": round(_kurt(x[v]), 3),
            "dominant_hz": round(float(freqs[1:][np.argmax(X[1:])]), 2),
            "rms_hf": round(
                float(np.sqrt(np.nanmean(sig.a_z_hf[sl][v] ** 2))) if np.isfinite(sig.a_z_hf[sl][v]).any() else 0.0, 5
            ),
        }
        for k, (lo, hi) in BANDS.items():
            rec[k] = round(float(X[(freqs >= lo) & (freqs < hi)].sum() / tot), 4)
        if sp is not None and sp >= p.moving_speed_mps:
            rec["spatial_freq_cpm"] = round(rec["dominant_hz"] / sp, 4)
            rec["rms_per_speed"] = round(rms / sp, 5)
        if sig.pitch_rate is not None:
            pr = sig.pitch_rate[sl]
            rec["pitch_rate_rms"] = round(float(np.sqrt(np.nanmean(pr**2))), 5) if np.isfinite(pr).any() else None
        out.append(rec)
    return out


def speed_model(win: list[dict], p: WindowParams = WindowParams()) -> dict | None:
    """Robust log-log fit rms_z = a v^b over moving windows (b clipped to [0, 2])."""
    pts = [
        (w["speed_mps"], w["rms_z"])
        for w in win
        if w.get("rms_z") and w.get("speed_mps") and w["speed_mps"] >= p.moving_speed_mps
    ]
    if len(pts) < 30:
        return None
    v, r = np.log(np.array(pts)).T
    keep = np.ones(len(v), bool)
    for _ in range(5):
        if np.ptp(v[keep]) < 0.2:  # one speed only: no exponent identifiable
            b, la = 0.0, float(np.median(r[keep]))
        else:
            b, la = np.polyfit(v[keep], r[keep], 1)
        b = float(np.clip(b, 0.0, 2.0))
        res = r - (la + b * v)
        s = 1.4826 * np.median(np.abs(res[keep])) + 1e-6
        keep = res < 3 * s  # upper outliers are the disturbances we look for: exclude them from the baseline
    return {"a": float(np.exp(la)), "b": b, "log_sigma": float(s), "windows": int(keep.sum())}


def apply_speed_model(win: list[dict], model: dict | None) -> None:
    for w in win:
        if model and w.get("rms_z") and w.get("speed_mps") and w["speed_mps"] >= 2.0:
            base = model["a"] * w["speed_mps"] ** model["b"]
            w["vib_index"] = round(w["rms_z"] / base, 4)
            w["vib_z"] = round(float(np.log(w["rms_z"] / base) / model["log_sigma"]), 3)
        else:
            w["vib_index"] = w["vib_z"] = None


@dataclass(frozen=True)
class PeakParams:
    abs_floor_mps2: float = 2.0
    k_robust: float = 6.0
    local_s: float = 10.0
    min_sep_s: float = 0.4
    env_s: float = 0.08


def peaks(sig: MotionSignals, p: PeakParams = PeakParams()) -> list[dict]:
    """Vibration peaks: local maxima of the short-time RMS envelope of the band-passed vertical acceleration above
    max(floor, k x local robust sigma). Each gets bounds (envelope > 30 % of the peak), signed extremes and
    timing. A peak is a feature, not a defect."""
    x = sig.a_z_bp
    ok = ~np.isnan(x)
    env_n = max(1, int(p.env_s * sig.fs))
    sq = np.where(ok, x * x, 0.0)
    env = np.sqrt(np.convolve(sq, np.ones(env_n) / env_n, mode="same"))
    L = int(p.local_s * sig.fs)
    # local robust sigma on a decimated grid
    step = max(1, int(sig.fs))
    loc = np.full(len(x), np.nan)
    for c in range(0, len(x), step):
        seg = x[max(0, c - L // 2) : c + L // 2]
        seg = seg[np.isfinite(seg)]
        if len(seg) > sig.fs:
            loc[c : c + step] = 1.4826 * np.median(np.abs(seg - np.median(seg)))
    thr = np.maximum(p.abs_floor_mps2 / 2, p.k_robust * np.nan_to_num(loc, nan=np.inf) / 2)
    cand = np.where((env > thr) & ok)[0]
    out = []
    sep = int(p.min_sep_s * sig.fs)
    i = 0
    while i < len(cand):
        j = i
        while j + 1 < len(cand) and cand[j + 1] - cand[j] <= sep:
            j += 1
        seg = np.arange(cand[i], cand[j] + 1)
        k = seg[np.argmax(np.abs(np.nan_to_num(x[seg])))]
        pkv = abs(float(x[k]))
        if pkv >= p.abs_floor_mps2 and pkv >= p.k_robust * float(np.nan_to_num(loc[k], nan=0.0)):
            a = k
            while a > 0 and env[a] > 0.3 * env[k]:
                a -= 1
            b = k
            while b < len(x) - 1 and env[b] > 0.3 * env[k]:
                b += 1
            w = slice(a, b + 1)
            out.append(
                {
                    "i_peak": int(k),
                    "i_start": int(a),
                    "i_end": int(b),
                    "t_peak": int(sig.t[k]),
                    "t_start": int(sig.t[a]),
                    "t_end": int(sig.t[b]),
                    "peak_z": round(float(x[k]), 4),
                    "max_z": round(float(np.nanmax(x[w])), 4),
                    "min_z": round(float(np.nanmin(x[w])), 4),
                    "local_sigma": round(float(np.nan_to_num(loc[k], nan=0.0)), 4),
                    "duration_s": round(max((b - a) / sig.fs, 1 / sig.fs), 3),
                }
            )
        i = j + 1
    return out


def mount_quality(sig: MotionSignals, stationary_mask: np.ndarray | None, win: list[dict]) -> dict:
    """Mount / data quality grade with reasons (explainable thresholds, provisional)."""
    reasons, grade = [], "good"
    order = ["good", "acceptable", "poor"]

    def lower(to, why):
        nonlocal grade
        grade = to if order.index(to) > order.index(grade) else grade
        reasons.append(why)

    ta = sig.timing.get("accelerometer", {})
    rate = ta.get("rate_hz")
    if rate is None or rate < 50:
        lower("poor", f"accelerometer rate {rate} Hz < 50 Hz")
    elif rate < 90:
        lower("acceptable", f"accelerometer rate {rate:.0f} Hz < 90 Hz")
    if (ta.get("jitter_ms") or 0) > 3:
        lower("acceptable", f"sampling jitter {ta['jitter_ms']:.1f} ms")
    gap_frac = float(1 - sig.valid.mean())
    if gap_frac > 0.05:
        lower("acceptable" if gap_frac < 0.2 else "poor", f"{gap_frac:.0%} of the time in sensor gaps")
    if sig.orientation_source != "accel_gyro_filter":
        lower("acceptable", "no gyroscope: gravity from accelerometer low-pass")
    st = {}
    if stationary_mask is not None and stationary_mask.any():
        m = stationary_mask & sig.valid & np.isfinite(sig.a_z_bp)
        if m.sum() > sig.fs * 3:
            st["stationary_rms_z"] = round(float(np.sqrt(np.mean(sig.a_z_bp[m] ** 2))), 4)
            st["stationary_rms_hf"] = round(float(np.sqrt(np.nanmean(sig.a_z_hf[m] ** 2))), 4)
            if st["stationary_rms_z"] > 0.5:
                lower(
                    "poor",
                    f"stationary vertical vibration {st['stationary_rms_z']:.2f} m/s2 (loose mount or engine buzz)",
                )
            elif st["stationary_rms_z"] > 0.2:
                lower("acceptable", f"stationary vertical vibration {st['stationary_rms_z']:.2f} m/s2")
    # orientation stability: angle of the up vector relative to its median (mount slipping / being touched)
    u = sig.up[sig.valid]
    if len(u):
        med = np.median(u, axis=0)
        med /= np.linalg.norm(med)
        ang = np.degrees(np.arccos(np.clip(u @ med, -1, 1)))
        st["up_angle_p95_deg"] = round(float(np.percentile(ang, 95)), 2)
        if st["up_angle_p95_deg"] > 10:
            lower("acceptable", f"mount orientation changed (p95 {st['up_angle_p95_deg']:.0f} deg from median)")
    # clipping: many samples at the extreme magnitude
    mag = np.linalg.norm(sig.acc[sig.valid], axis=1) if sig.valid.any() else np.array([0.0])
    top = mag.max()
    if top > 3 * 9.80665 and np.mean(mag >= 0.999 * top) > 0.001:
        lower("acceptable", f"possible accelerometer clipping at {top:.1f} m/s2")
    # resonance: dominant frequency nearly constant across moving windows of different speeds
    mv = [w for w in win if w.get("rms_z") and (w.get("speed_mps") or 0) >= 2]
    if len(mv) > 30:
        dom = np.array([w["dominant_hz"] for w in mv])
        sp = np.array([w["speed_mps"] for w in mv])
        st["dominant_hz_median"] = round(float(np.median(dom)), 2)
        if np.std(sp) > 2 and np.mean(np.abs(dom - np.median(dom)) < 0.5) > 0.8 and np.median(dom) > 12:
            lower("acceptable", f"speed-independent dominant vibration at {np.median(dom):.1f} Hz (mount resonance?)")
    return {"grade": grade, "reasons": reasons, "metrics": st}
