"""M11 analysis entry point shared by the survey pipeline and the synthetic evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .features import PeakParams, WindowParams, apply_speed_model, mount_quality, peaks, speed_model, windows
from .rules import RuleParams, classify, peak_features, rough_segments
from .signal import process_imu


@dataclass(frozen=True)
class MotionParams:
    fs: float = 100.0
    window: WindowParams = field(default_factory=WindowParams)
    peak: PeakParams = field(default_factory=PeakParams)
    rules: RuleParams = field(default_factory=RuleParams)
    max_lag_correction_s: float = 1.0
    min_lag_correlation: float = 0.7
    min_lag_s: float = 0.25


@dataclass
class Analysis:
    signals: object
    windows: list[dict]
    speed_model: dict | None
    events: list[dict]  # candidate events (peaks classified + rough segments)
    skipped_peaks: list[dict]  # peaks below the moving-speed gate (stationary / idle)
    mount: dict
    lag_s: float  # applied IMU->GNSS time correction


def analyse(
    t_acc, acc, t_gyr, gyr, t_speed, speed, *, R_vehicle_from_device=None, params: MotionParams = MotionParams()
) -> Analysis:
    has_speed = t_speed is not None and speed is not None and len(t_speed) >= 2
    sig = process_imu(
        t_acc, acc, t_gyr, gyr, fs=params.fs, R_vehicle_from_device=R_vehicle_from_device,
        t_speed=np.asarray(t_speed) if has_speed else None, speed=np.asarray(speed) if has_speed else None,
    )  # fmt: skip
    lag = 0.0
    tl = sig.timing.get("imu_to_gnss_lag_s")
    if (
        tl is not None
        and abs(tl) <= params.max_lag_correction_s
        and sig.timing.get("lag_correlation", 0) >= params.min_lag_correlation
        and abs(tl) >= params.min_lag_s
    ):
        lag = float(tl)
    if has_speed:
        ts = np.asarray(t_speed, np.int64)
        sp = np.asarray(speed, float)

        def speed_at(t):
            tt = t + int(lag * 1e9)
            if tt < ts[0] - 1e9 or tt > ts[-1] + 1e9:
                return None
            i = int(np.clip(np.searchsorted(ts, tt), 1, len(ts) - 1))
            if (ts[i] - ts[i - 1]) / 1e9 > 5:
                return None
            return float(np.interp(tt, ts, sp))
    else:

        def speed_at(t):
            return None

    win = windows(sig, speed_at, params.window)
    sm = speed_model(win, params.window)
    apply_speed_model(win, sm)
    stat = None
    if has_speed:
        stat = np.array([(s := speed_at(int(t))) is not None and s < 0.3 for t in sig.t[:: int(params.fs // 10) or 1]])
        stat = np.repeat(stat, int(params.fs // 10) or 1)[: len(sig.t)]
    mq = mount_quality(sig, stat, win)
    events, skipped = [], []
    for pk in peaks(sig, params.peak):
        f = peak_features(sig, pk, speed_at, params.rules)
        if f["speed_mps"] is None:
            ctype, scores, expl = (
                "isolated_shock_unclassified",
                {"pothole_like_impact": 0.0, "speed_breaker_like": 0.0},
                ["no GNSS speed: type not assessed"],
            )
        elif f["speed_mps"] < params.rules.min_speed_mps:
            skipped.append(
                pk | {"speed_mps": f["speed_mps"], "reason": "vehicle (nearly) stationary: not a road event"}
            )
            continue
        else:
            ctype, scores, expl = classify(f, params.rules)
        events.append(
            {"kind": "peak", "candidate_type": ctype, "rule_scores": scores, "explanation": expl, "features": f}
            | {k: pk[k] for k in ("t_start", "t_peak", "t_end", "duration_s")}
        )
    for rs in rough_segments(win, params.rules):
        f = {
            "mean_vib_index": rs["mean_vib_index"],
            "mean_rms_z_mps2": rs["mean_rms_z"],
            "speed_mps": rs["mean_speed_mps"],
            "duration_s": rs["duration_s"],
            "length_m": round(rs["duration_s"] * rs["mean_speed_mps"], 1),
            "windows": rs["windows"],
        }
        events.append(
            {
                "kind": "segment",
                "candidate_type": "rough_surface_segment",
                "rule_scores": {"rough_surface_segment": 1.0},
                "explanation": [
                    f"{rs['windows']} consecutive windows with vibration index >= {params.rules.rough_vib_index} and crest < {params.rules.rough_max_crest} over {rs['duration_s']} s"
                ],
                "features": f,
                "t_start": rs["t_start"],
                "t_peak": rs["t_peak"],
                "t_end": rs["t_end"],
                "duration_s": rs["duration_s"],
            }
        )
    for e in events:
        for k in ("t_start", "t_peak", "t_end"):
            e[k] = int(e[k] + lag * 1e9)  # onto the GNSS/clock timeline
    events.sort(key=lambda e: e["t_peak"])
    return Analysis(sig, win, sm, events, skipped, mq, lag)
