"""SYNTHETIC vehicle-vibration generator and M11 evaluation (simulation only - not field accuracy).

Half-car built from two linear quarter-car models (golden-car parameters per unit sprung mass: ks 63.3, cs 6,
kt 653, mu 0.15 -> body bounce ~1.3 Hz, wheel hop ~10 Hz), front wheel on z_r(s), rear on z_r(s - wheelbase).
Road: smooth base roughness (random-phase profile, ISO 8608-like 1/n^2 spectrum), potholes on one wheel track
(single-wheel response ~ half the heave), IRC-style humps (3.7 m, 0.1 m) with the driver slowing to 4-6 m/s,
rough stretches (roughness x4), a stop with engine idle vibration. Phone: arbitrary mount rotation (optionally a
20 deg re-orientation mid-survey), 100 Hz with jitter, gaps, duplicates; gyroscope optional; GNSS speed at 1 Hz
with noise and an optional IMU-clock offset.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import StateSpace, lsim
from scipy.spatial.transform import Rotation

from .analyse import MotionParams, analyse

G = 9.80665
KS, CS, KT, MU = 63.3, 6.0, 653.0, 0.15


def quarter_car():
    A = np.array([[0, 1, 0, 0], [-KS, -CS, KS, CS], [0, 0, 0, 1], [KS / MU, CS / MU, -(KS + KT) / MU, -CS / MU]])
    B = np.array([[0], [0], [0], [KT / MU]])
    C = np.array([[-KS, -CS, KS, CS], [0, 1, 0, 0]])  # sprung acceleration, sprung velocity
    return StateSpace(A, B, C, np.zeros((2, 1)))


@dataclass(frozen=True)
class VibSimConfig:
    cruise_mps: float = 11.0
    route_m: float = 1500.0
    n_potholes: int = 8
    n_breakers: int = 3
    n_rough: int = 2
    n_avoided: int = 3  # potholes in the lane the wheels miss (truth for camera-only cases)
    stop_s: float = 15.0
    wheelbase_m: float = 2.5
    roughness_m: float = 0.004
    gyro: bool = True
    orientation_change_deg: float = 0.0
    imu_clock_offset_s: float = 0.0
    jitter_ms: float = 1.0
    gaps: int = 4
    loose_mount: bool = False
    seed: int = 0


def _profile(rng, cfg):
    ds = 0.02
    s = np.arange(0, cfg.route_m + 50, ds)
    n = np.geomspace(0.02, 5.0, 150)
    amp = cfg.roughness_m * (n / 0.1) ** -1.0 * np.sqrt(np.gradient(n))
    z = (amp[None, :] * np.cos(2 * np.pi * n[None, :] * s[:, None] + rng.uniform(0, 2 * np.pi, len(n))[None, :])).sum(
        axis=1
    )
    truth = []
    taken = []

    def place(length):
        for _ in range(2000):
            s0 = rng.uniform(100, cfg.route_m - 100)
            if all(abs(s0 - t) > 50 for t in taken):
                taken.append(s0)
                return s0
        raise RuntimeError("route too short for the events")

    for _ in range(cfg.n_rough):
        s0, L = place(100), rng.uniform(60, 150)
        m = (s >= s0) & (s < s0 + L)
        z[m] += 4 * (z[m] - np.convolve(z, np.ones(50) / 50, mode="same")[m])
        truth.append(("rough_surface_segment", s0, s0 + L))
    for _ in range(cfg.n_breakers):
        s0, L, h = place(4), 3.7, 0.10
        x = (s - s0) / L
        m = (x >= 0) & (x <= 1)
        z[m] += h * (1 - (2 * x[m] - 1) ** 2)
        truth.append(("speed_breaker_like", s0, s0 + L))
    pot = []
    for _ in range(cfg.n_potholes):
        s0, L, d = place(1), rng.uniform(0.4, 0.9), rng.uniform(0.03, 0.08)
        x = (s - s0) / L
        m = (x >= 0) & (x <= 1)
        edge = np.clip(np.minimum(x[m], 1 - x[m]) / 0.1, 0, 1)
        z[m] -= 0.5 * d * edge  # one wheel track: about half the heave of a full-width depression
        truth.append(("pothole_like_impact", s0, s0 + L))
        pot.append(s0)
    for _ in range(cfg.n_avoided):
        truth.append(("avoided_pothole", place(1), None))
    return s, z, truth


def simulate(cfg: VibSimConfig):
    rng = np.random.default_rng(cfg.seed)
    s_grid, z, truth = _profile(rng, cfg)
    dt = 0.001
    # speed profile: cruise, slow for humps, one stop mid-route
    breakers = sorted(t[1] for t in truth if t[0] == "speed_breaker_like")
    stop_at = cfg.route_m * 0.45
    t, s, v = [0.0], [0.0], [cfg.cruise_mps]
    stopped_until = None
    while s[-1] < cfg.route_m:
        cur_s, cur_v = s[-1], v[-1]
        target = cfg.cruise_mps
        for b in breakers:
            if -40 < b - cur_s < 30 or -6 < cur_s - b < 0:
                target = min(target, 5.0)
        if stopped_until is None and cfg.stop_s and abs(cur_s - stop_at) < 1.0:
            stopped_until = t[-1] + cfg.stop_s
        if stopped_until is not None and t[-1] < stopped_until:
            target = 0.0
            nv = 0.0
        else:
            a = np.clip((target - cur_v) * 0.8, -2.0, 1.5)
            nv = max(0.0, cur_v + a * dt)
        t.append(t[-1] + dt)
        v.append(nv)
        s.append(cur_s + nv * dt)
        if stopped_until is not None and t[-1] >= stopped_until:
            stopped_until = -1
    t, s, v = np.array(t), np.array(s), np.array(v)
    zf = np.interp(s, s_grid, z)
    zr = np.interp(s - cfg.wheelbase_m, s_grid, z)
    qc = quarter_car()
    _, yf, _ = lsim(qc, zf, t)
    _, yr, _ = lsim(qc, zr, t)
    a_vert = (yf[:, 0] + yr[:, 0]) / 2
    pitch_rate = (yr[:, 1] - yf[:, 1]) / cfg.wheelbase_m  # nose-up positive about +y (left)
    a_long = np.gradient(v, dt)
    engine = (0.08 + 0.1 * (v < 0.1)) * np.sin(2 * np.pi * 28.0 * t + rng.uniform(0, 6.28))
    if cfg.loose_mount:  # mount resonance + random taps (poor mount)
        engine = engine + 0.8 * np.sin(2 * np.pi * 17.0 * t) * (1 + 0.3 * rng.standard_normal(len(t)))
        taps = rng.choice(len(t), int(t[-1] / 8), replace=False)
        for k in taps:
            engine[k : k + 30] += rng.uniform(4, 9) * np.exp(-np.arange(min(30, len(t) - k)) / 6)
    a_veh = np.column_stack([a_long, np.zeros_like(t), a_vert + engine + G])
    w_veh = np.column_stack([np.zeros_like(t), pitch_rate, np.zeros_like(t)])
    R0 = Rotation.from_euler("xyz", rng.uniform(-180, 180, 3), degrees=True)
    t_change = t[-1] * 0.7
    Rc = Rotation.from_euler("z", cfg.orientation_change_deg, degrees=True)
    # sample times (100 Hz with jitter, gaps)
    ts = (
        np.arange(0, t[-1], 0.01)
        + rng.normal(0, cfg.jitter_ms / 1000, int(np.ceil(t[-1] / 0.01)))[: len(np.arange(0, t[-1], 0.01))]
    )
    ts = np.sort(np.clip(ts, 0, t[-1]))
    keep = np.ones(len(ts), bool)
    for _ in range(cfg.gaps):
        g0 = rng.uniform(5, t[-1] - 5)
        keep &= ~((ts > g0) & (ts < g0 + rng.uniform(0.1, 0.4)))
    ts = ts[keep]
    dup = rng.choice(len(ts), 5, replace=False)
    ts = np.sort(np.concatenate([ts, ts[dup]]))
    idx = np.clip(np.round(ts / dt).astype(int), 0, len(t) - 1)
    R_dv = (
        np.array([(R0 if tt < t_change else Rc * R0).inv().as_matrix() for tt in ts])
        if cfg.orientation_change_deg
        else np.repeat(R0.inv().as_matrix()[None], len(ts), axis=0)
    )
    acc = np.einsum("nij,nj->ni", R_dv, a_veh[idx]) + rng.normal(0, 0.05, (len(ts), 3))
    gyr = np.einsum("nij,nj->ni", R_dv, w_veh[idx]) + rng.normal(0, 0.005, (len(ts), 3)) + 0.002
    off = cfg.imu_clock_offset_s
    t_imu = ((ts + off) * 1e9).astype(np.int64) + 10**12
    tg = np.arange(0, t[-1], 1.0)
    sp = np.interp(tg, t, v) + rng.normal(0, 0.15, len(tg))
    sp = np.clip(sp, 0, None)
    t_gnss = (tg * 1e9).astype(np.int64) + 10**12
    # truth -> times (front axle reaches the start of the feature)
    tt = []
    avoided = []
    for typ, s0, s1 in truth:
        if typ == "avoided_pothole":
            i0 = int(np.searchsorted(s, s0))
            avoided.append({"type": typ, "t0": float(t[min(i0, len(t) - 1)]) + 1000.0, "s": s0})
            continue
        i0 = int(np.searchsorted(s, s0))
        i1 = int(np.searchsorted(s, s1 + cfg.wheelbase_m)) if s1 else i0
        tt.append(
            {
                "type": typ,
                "t0": float(t[min(i0, len(t) - 1)]) + 1000.0,
                "t1": float(t[min(i1, len(t) - 1)]) + 1000.0,
                "s": s0,
                "speed": float(v[min(i0, len(v) - 1)]),
            }
        )
    stop_t = [float(t[i]) + 1000 for i in np.where(v < 0.05)[0][[0, -1]]] if (v < 0.05).any() else None
    return {
        "t_acc": t_imu, "acc": acc, "t_gyr": t_imu + 250_000 if cfg.gyro else None, "gyr": gyr if cfg.gyro else None,
        "t_speed": t_gnss, "speed": sp, "truth": tt, "stop": stop_t, "length_m": float(s[-1]),
        "R_vehicle_from_device": None,
        "avoided": avoided,
        "track": {"t": t[::100] + 1000.0, "s": s[::100], "v": v[::100]},
    }  # fmt: skip


def evaluate(cfg: VibSimConfig, params: MotionParams = MotionParams()) -> dict:
    d = simulate(cfg)
    an = analyse(d["t_acc"], d["acc"], d["t_gyr"], d["gyr"], d["t_speed"], d["speed"], params=params)
    truth = d["truth"]
    used = set()
    rows = []
    for e in an.events:
        tp = e["t_peak"] / 1e9
        match = None
        for k, tr in enumerate(truth):
            if tr["type"] == "rough_surface_segment":
                ok = (
                    e["candidate_type"] == "rough_surface_segment"
                    and e["t_start"] / 1e9 < tr["t1"]
                    and e["t_end"] / 1e9 > tr["t0"]
                )
                ok = ok or (tr["t0"] - 0.5 <= tp <= tr["t1"] + 0.5 and e["kind"] == "peak")
            else:
                ok = tr["t0"] - 0.6 <= tp <= tr["t1"] + 0.6
            if ok:
                match = k
                break
        rows.append((e["candidate_type"], None if match is None else truth[match]["type"]))
        if match is not None:
            used.add((match, e["candidate_type"]))
    types = ["pothole_like_impact", "speed_breaker_like", "rough_surface_segment"]
    out = {
        "length_km": round(d["length_m"] / 1000, 3),
        "events": len(an.events),
        "skipped_stationary_peaks": len(an.skipped_peaks),
    }
    for ty in types:
        idx = [k for k, tr in enumerate(truth) if tr["type"] == ty]
        any_det = [k for k in idx if any(u[0] == k for u in used)]
        right = [k for k in idx if (k, ty) in used]
        pred = [r for r in rows if r[0] == ty]
        out[ty] = {
            "truth": len(idx),
            "detected_any": len(any_det),
            "detected_correct_type": len(right),
            "predicted": len(pred),
            "predicted_correct": sum(1 for r in pred if r[1] == ty),
        }
    out["unmatched_candidates"] = sum(1 for r in rows if r[1] is None)
    out["false_candidates_per_km"] = round(out["unmatched_candidates"] / max(d["length_m"] / 1000, 1e-6), 3)
    out["confusion"] = {}
    for p_, t_ in rows:
        k = f"{p_}->{t_}"
        out["confusion"][k] = out["confusion"].get(k, 0) + 1
    out["mount_grade"] = an.mount["grade"]
    out["lag_applied_s"] = an.lag_s
    out["forward_source"] = an.signals.forward_source
    out["orientation_source"] = an.signals.orientation_source
    out["speed_model"] = an.speed_model
    return out
