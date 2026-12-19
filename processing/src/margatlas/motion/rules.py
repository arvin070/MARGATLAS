"""M11 explainable candidate rules (deterministic, provisional thresholds chosen on development seeds of the
synthetic generator only - not validated on field data).

Per vibration peak (vehicle moving >= 2 m/s; slower peaks are not road events: stationary/idle vibration):
  features: |peak|, peak / local robust sigma, duration, dominant frequency (+-0.5 s), low-band (0.5-3 Hz) energy
  share (+-1.5 s), pitch-rate peak, approach deceleration (speed drop over the preceding 1-6 s), axle-pair ratio
  (a second response at the wheelbase delay L/v, front then rear wheel), vibration index of the window.

  pothole_like_impact     short (<= 0.35 s) .20 | high-frequency (dominant >= 6 Hz) .25 | strong (>= 4 m/s2 or
                          >= 8 sigma) .20 | no approach deceleration (< 15 %) .15 | axle pair .20
  speed_breaker_like      low-frequency heave (low-band share >= 0.4 or dominant <= 4 Hz) .30 | approach
                          deceleration (>= 20 % or v <= 6 m/s) .25 | pitch motion (>= 0.15 rad/s) .20 | duration
                          >= 0.3 s .10 | axle pair .15
  candidate type = highest score if >= 0.6, else isolated_shock_unclassified.

Rough surface segments (from windows): >= 3 s of consecutive moving windows with vib_index >= 2 (twice the speed-
normalised baseline) and crest < 5 (no single dominant shock).

Every output is a CANDIDATE: a vibration peak alone is never a confirmed pothole; absence of a peak says nothing
about a defect the wheels did not hit.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .signal import MotionSignals


@dataclass(frozen=True)
class RuleParams:
    min_speed_mps: float = 2.0
    wheelbase_m: float = 2.5
    pothole_max_duration_s: float = 0.35
    pothole_min_dominant_hz: float = 6.0
    strong_peak_mps2: float = 4.0
    strong_peak_sigma: float = 8.0
    no_decel_max: float = 0.15
    breaker_low_band: float = 0.4
    breaker_max_dominant_hz: float = 4.0
    breaker_decel_min: float = 0.2
    breaker_slow_mps: float = 6.0
    breaker_pitch_rate: float = 0.15
    breaker_min_duration_s: float = 0.3
    axle_ratio_min: float = 0.4
    classify_min_score: float = 0.6
    rough_vib_index: float = 2.0
    rough_max_crest: float = 5.0
    rough_min_s: float = 3.0


def peak_features(sig: MotionSignals, pk: dict, speed_at, p: RuleParams) -> dict:
    fs, x, i = sig.fs, sig.a_z_bp, pk["i_peak"]
    v = speed_at(pk["t_peak"])
    f = {
        "peak_z_mps2": pk["peak_z"],
        "max_z_mps2": pk["max_z"],
        "min_z_mps2": pk["min_z"],
        "peak_to_sigma": round(abs(pk["peak_z"]) / max(pk["local_sigma"], 1e-3), 2),
        "duration_s": pk["duration_s"],
        "speed_mps": None if v is None else round(v, 3),
    }

    def spec(half_s):
        a, b = max(0, i - int(half_s * fs)), min(len(x), i + int(half_s * fs))
        seg = np.nan_to_num(x[a:b])
        if len(seg) < 8:
            return None, None
        F = np.fft.rfftfreq(len(seg), 1 / fs)
        X = np.abs(np.fft.rfft((seg - seg.mean()) * np.hanning(len(seg)))) ** 2
        tot = X[(F >= 0.5) & (F <= 25)].sum() + 1e-12
        return float(F[1:][np.argmax(X[1:])]), float(X[(F >= 0.5) & (F < 3)].sum() / tot)

    f["dominant_hz"], _ = spec(0.5)
    _, f["low_band_share"] = spec(1.5)
    if sig.pitch_rate is not None:
        a, b = max(0, i - int(0.5 * fs)), min(len(x), i + int(0.5 * fs))
        pr = sig.pitch_rate[a:b]
        f["pitch_rate_peak_rads"] = round(float(np.nanmax(np.abs(pr))), 4) if np.isfinite(pr).any() else None
    else:
        f["pitch_rate_peak_rads"] = None
    if v is not None and v >= p.min_speed_mps:
        prev = [speed_at(pk["t_peak"] - int(s * 1e9)) for s in (1, 2, 3, 4, 5, 6)]
        prev = [s for s in prev if s is not None]
        f["approach_speed_drop"] = round(max(0.0, 1 - v / max(prev)), 3) if prev else None
        delay = p.wheelbase_m / v
        a, b = i + int(0.7 * delay * fs), i + int(1.3 * delay * fs) + 1
        a2, b2 = i - int(1.3 * delay * fs), i - int(0.7 * delay * fs) + 1

        def mx(seg):
            seg = seg[np.isfinite(seg)]
            return float(np.max(np.abs(seg))) if len(seg) else 0.0

        after = mx(x[a:b]) if 0 <= a < b <= len(x) else 0.0
        before = mx(x[max(0, a2) : max(0, b2)]) if b2 > 0 else 0.0
        f["axle_pair_ratio"] = round(float(max(after, before)) / max(abs(pk["peak_z"]), 1e-6), 3)
        f["axle_delay_s"] = round(delay, 3)
    else:
        f["approach_speed_drop"] = f["axle_pair_ratio"] = f["axle_delay_s"] = None
    return f


def classify(f: dict, p: RuleParams) -> tuple[str, dict[str, float], list[str]]:
    expl = []

    def crit(name, ok, w, text):
        expl.append(f"{name}: {'met' if ok else 'not met'} ({text})")
        return w if ok else 0.0

    dom, low = f.get("dominant_hz"), f.get("low_band_share")
    axle = (f.get("axle_pair_ratio") or 0) >= p.axle_ratio_min
    drop = f.get("approach_speed_drop")
    pot = sum(
        [
            crit(
                "pothole.short",
                f["duration_s"] <= p.pothole_max_duration_s,
                0.20,
                f"duration {f['duration_s']} s <= {p.pothole_max_duration_s}",
            ),
            crit(
                "pothole.high_frequency",
                dom is not None and dom >= p.pothole_min_dominant_hz,
                0.25,
                f"dominant {dom} Hz >= {p.pothole_min_dominant_hz}",
            ),
            crit(
                "pothole.strong",
                abs(f["peak_z_mps2"]) >= p.strong_peak_mps2 or f["peak_to_sigma"] >= p.strong_peak_sigma,
                0.20,
                f"|peak| {abs(f['peak_z_mps2'])} m/s2, {f['peak_to_sigma']} sigma",
            ),
            crit(
                "pothole.no_approach_deceleration",
                drop is not None and drop < p.no_decel_max,
                0.15,
                f"speed drop {drop}",
            ),
            crit(
                "pothole.axle_pair",
                axle,
                0.20,
                f"second response ratio {f.get('axle_pair_ratio')} at {f.get('axle_delay_s')} s",
            ),
        ]
    )
    sb = sum(
        [
            crit(
                "breaker.low_frequency_heave",
                (low is not None and low >= p.breaker_low_band)
                or (dom is not None and dom <= p.breaker_max_dominant_hz),
                0.30,
                f"low-band share {low}, dominant {dom} Hz",
            ),
            crit(
                "breaker.approach_deceleration",
                (drop is not None and drop >= p.breaker_decel_min) or (f["speed_mps"] or 99) <= p.breaker_slow_mps,
                0.25,
                f"speed drop {drop}, speed {f['speed_mps']} m/s",
            ),
            crit(
                "breaker.pitch_motion",
                (f.get("pitch_rate_peak_rads") or 0) >= p.breaker_pitch_rate,
                0.20,
                f"pitch rate {f.get('pitch_rate_peak_rads')} rad/s",
            ),
            crit(
                "breaker.duration", f["duration_s"] >= p.breaker_min_duration_s, 0.10, f"duration {f['duration_s']} s"
            ),
            crit("breaker.axle_pair", axle, 0.15, "front/rear response pair"),
        ]
    )
    scores = {"pothole_like_impact": round(pot, 3), "speed_breaker_like": round(sb, 3)}
    best = max(scores, key=scores.get)
    if scores[best] < p.classify_min_score:
        best = "isolated_shock_unclassified"
        expl.append(f"no rule set reached {p.classify_min_score}: unclassified shock")
    return best, scores, expl


def rough_segments(win: list[dict], p: RuleParams) -> list[dict]:
    out, cur = [], []
    hop = None
    for w in win + [{}]:
        ok = (w.get("vib_index") or 0) >= p.rough_vib_index and (w.get("crest") or 99) < p.rough_max_crest
        if ok:
            cur.append(w)
            continue
        if cur:
            if hop is None and len(win) > 1:
                hop = (win[1]["t_mono_ns"] - win[0]["t_mono_ns"]) / 1e9
            dur = (cur[-1]["t_mono_ns"] - cur[0]["t_mono_ns"]) / 1e9 + (hop or 0.5)
            if dur >= p.rough_min_s:
                out.append(
                    {
                        "t_start": cur[0]["t_mono_ns"] - int(0.5e9),
                        "t_end": cur[-1]["t_mono_ns"] + int(0.5e9),
                        "t_peak": max(cur, key=lambda w: w["rms_z"])["t_mono_ns"],
                        "duration_s": round(dur, 2),
                        "mean_vib_index": round(float(np.mean([w["vib_index"] for w in cur])), 3),
                        "mean_rms_z": round(float(np.mean([w["rms_z"] for w in cur])), 4),
                        "mean_speed_mps": round(float(np.mean([w["speed_mps"] for w in cur])), 3),
                        "windows": len(cur),
                    }
                )
            cur = []
    return out
