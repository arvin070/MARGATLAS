"""SYNTHETIC evaluation of M10 object geolocation with known geometry (simulation only - not field accuracy).

Two passes over the same 600 m straight + 90 deg arc road (10 m/s, optional stop), sampled frames at 2 Hz. Truth:
vehicle pose, camera dynamics (pitch/roll), static objects (roadside assets, potholes incl. neighbour pairs).
Sensors: 1 Hz GNSS with correlated (Gauss-Markov, tau 30 s) + white error and a reported accuracy; GNSS course
from successive fixes (invalid below 1 m/s); 50 Hz gyro yaw rate with bias and noise (right-handed sign); IMU
attitude deviation with noise; mount calibration errors. Detections: boxes from the TRUE camera with pixel noise,
misses, truncation at the image border. Association is perfect (M09's job); M10 geolocates each object per pass.

Methods (per object and pass): phone_tag, phone_tag_mean, offset_single, offset_ivw_floor (fusion prototype),
m10_gls. Metrics: median / p95 horizontal error to the true ground-contact point, resolved fraction, coverage of
the reported 95 % radius. Duplicate removal: pass-1 vs pass-2 tracks of the same object (true duplicates) and
neighbouring objects (distinct): merged / undecided / kept separate.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ..fusion.simulate import _path
from .geometry import FramePose, GeoLimits, Mount, camera_pose, geolocate
from .heading import fuse_heading
from .multiframe import DupParams, Obj, assess_pair, baselines, ellipse, gls
from .poses import quality_sigma

NS = 1_000_000_000
K = np.array([[1000.0, 0, 640], [0, 1000.0, 360], [0, 0, 1]])
DIST = np.array([-0.08, 0.02, 0.0, 0.0, 0.0])
W, H = 1280, 720


@dataclass(frozen=True)
class GeoSimConfig:
    speed_mps: float = 10.0
    frame_dt_s: float = 0.5
    gnss_sigma_m: float = 1.5
    gnss_white_m: float = 0.3
    gnss_floor_m: float = 1.0
    gyro: bool = True
    gyro_bias_dps: float = 0.3
    gyro_noise_dps: float = 0.2
    stop_s: float = 0.0  # stop duration in each pass (s), mid route
    mount: tuple = (1.2, -12.0)
    cal_pitch_sd_deg: float = 0.2
    dyn_pitch_sd_deg: float = 0.6
    dyn_roll_sd_deg: float = 0.5
    imu_sd_deg: float = 0.2
    p_detect: float = 0.85
    pixel_sigma: float = 1.5
    n_assets: int = 30
    n_potholes: int = 30
    neighbour_pairs: int = 10
    seed: int = 0


def _state(path, s):
    L = path.length
    p = np.array(path.interpolate(min(max(s, 0), L)).coords[0])
    q = np.array(path.interpolate(min(L, s + 1)).coords[0]) - np.array(path.interpolate(max(0, s - 1)).coords[0])
    return p, float(np.degrees(np.arctan2(q[0], q[1])) % 360)


def _pass(cfg: GeoSimConfig, rng, path, objs, t_off: float, mount_true, mount_cal):
    L = path.length
    dur = L / cfg.speed_mps + cfg.stop_s
    s_stop = L / 2

    def s_of(t):
        s = t * cfg.speed_mps
        if cfg.stop_s and s > s_stop:
            s = max(s_stop, s - cfg.stop_s * cfg.speed_mps)
        return min(L, s)

    def speed(t):
        return (
            0.0 if cfg.stop_s and s_stop <= t * cfg.speed_mps <= s_stop + cfg.stop_s * cfg.speed_mps else cfg.speed_mps
        )

    # GNSS 1 Hz
    tg = np.arange(0, dur, 1.0)
    phi = np.exp(-1 / 30.0)
    gm = rng.normal(0, cfg.gnss_sigma_m, 2)
    fixes, hacc = [], []
    for t in tg:
        gm = phi * gm + rng.normal(0, cfg.gnss_sigma_m * np.sqrt(1 - phi**2), 2)
        p, _ = _state(path, s_of(t))
        fixes.append(p + gm + rng.normal(0, cfg.gnss_white_m, 2))
        hacc.append(1.51 * cfg.gnss_sigma_m * rng.uniform(0.8, 1.25))  # Android: 68 % horizontal radius
    fixes = np.array(fixes)
    # "M04": light smoothing; course from successive smoothed fixes
    sm = np.array([fixes[max(0, i - 1) : i + 2].mean(axis=0) for i in range(len(fixes))])
    v = np.gradient(sm, axis=0)
    spd = np.hypot(v[:, 0], v[:, 1])
    course = np.where(spd > 1.0, np.degrees(np.arctan2(v[:, 0], v[:, 1])) % 360, np.nan)
    csig = np.where(
        spd > 1.0, np.degrees(np.arctan2(np.sqrt(2) * cfg.gnss_white_m * 1.5, np.maximum(spd, 1e-3))), np.nan
    )
    tgn = ((tg + t_off) * NS).astype(np.int64)
    # gyro 50 Hz: right-handed about up -> omega_up = -d(heading)/dt
    tw = np.arange(0, dur, 0.02)
    hd = np.array([_state(path, s_of(t))[1] for t in tw])
    rate = np.gradient(np.radians(np.unwrap(np.radians(hd)) * 180 / np.pi), tw)
    w_up = (
        -rate
        + np.radians(cfg.gyro_bias_dps)
        + np.radians(cfg.gyro_noise_dps) * rng.standard_normal(len(tw)) / np.sqrt(0.02)
    )
    hs = fuse_heading(
        tgn, course, csig, ((tw + t_off) * NS).astype(np.int64) if cfg.gyro else None, w_up if cfg.gyro else None
    )
    mt_h, mt_p = mount_true
    mc_h, mc_p = mount_cal
    frames = np.arange(0.5, dur - 0.5, cfg.frame_dt_s)
    per_obj: dict[int, list] = {}
    frames_of: dict[int, set] = {}
    for fi, t in enumerate(frames):
        p, h = _state(path, s_of(t))
        dp, dr = rng.normal(0, cfg.dyn_pitch_sd_deg), rng.normal(0, cfg.dyn_roll_sd_deg)
        R, C = camera_pose(p[0], p[1], h, mt_p + dp, dr, Mount(mt_h))
        tn = int((t + t_off) * NS)
        hh = hs.at(tn)
        k = np.searchsorted(tg, t)
        i0, i1 = max(0, k - 1), min(len(tg) - 1, k)
        w = 0.0 if i1 == i0 else (t - tg[i0]) / (tg[i1] - tg[i0])
        pe = sm[i0] + w * (sm[i1] - sm[i0])
        raw = fixes[i0] + w * (fixes[i1] - fixes[i0])
        sig = quality_sigma(None, hacc[i0], cfg.gnss_floor_m)
        pose = None
        if hh is not None:
            pose = FramePose(
                tn,
                pe[0],
                pe[1],
                sig,
                hh[0],
                max(hh[1], 0.3),
                speed(t),
                hh[2],
                mc_p + dp + rng.normal(0, cfg.imu_sd_deg),
                dr + rng.normal(0, cfg.imu_sd_deg),
                np.hypot(cfg.cal_pitch_sd_deg, cfg.imu_sd_deg),
                np.hypot(0.2, cfg.imu_sd_deg),
                raw[0],
                raw[1],
            )
        for oi, (lab, q, kind, size) in enumerate(objs):
            d = np.array([q[0] - C[0], q[1] - C[1]])
            if np.hypot(*d) > 30:
                continue
            pts = (
                [np.array([q[0], q[1], 0.0]), np.array([q[0], q[1], 2.2])]
                if kind == "upright"
                else [
                    np.array([q[0] + sx, q[1] + sy, 0.0])
                    for sx in (-size / 2, size / 2)
                    for sy in (-size / 2, size / 2)
                ]
            )
            Xc = np.array([R.T @ (X - C) for X in pts])
            if (Xc[:, 2] <= 0.5).any():
                continue
            px, _ = cv2.projectPoints(Xc.reshape(-1, 1, 3), np.zeros(3), np.zeros(3), K, DIST)
            px = px.reshape(-1, 2)
            if kind == "upright":
                u0, v0 = px[0]
                v1 = px[1][1]
                hw = 0.15 * 1000 / Xc[0, 2]
                box = [u0 - hw, v1, u0 + hw, v0]
            else:
                box = [px[:, 0].min(), px[:, 1].min(), px[:, 0].max(), px[:, 1].max()]
            if box[2] < 0 or box[0] >= W or box[3] < 0 or box[1] >= H:
                continue
            box = [max(0.0, box[0]), max(0.0, box[1]), min(W - 1.0, box[2]), min(H - 1.0, box[3])]
            if box[2] - box[0] < 3 or box[3] - box[1] < 3:
                continue
            frames_of.setdefault(oi, set()).add(fi)
            if rng.random() > cfg.p_detect:
                continue
            box = tuple(float(b) for b in np.array(box) + rng.normal(0, cfg.pixel_sigma, 4))
            o = geolocate(
                f"d{oi}_{fi}", lab, box, (W, H), pose, Mount(mc_h, 0.0, 0.0, 0.02, 0.5), K, DIST, 0.005, GeoLimits()
            )
            per_obj.setdefault(oi, []).append(o)
    return per_obj, frames_of, hs


def run(cfg: GeoSimConfig) -> dict:
    rng = np.random.default_rng(cfg.seed)
    path = _path()
    L = path.length
    objs = []
    for k in range(cfg.n_assets):
        p, h = _state(path, rng.uniform(40, L - 40))
        psi = np.radians(h)
        lft = np.array([-np.cos(psi), np.sin(psi)])
        objs.append(
            (
                "signboard" if k % 2 else "streetlight",
                p + rng.choice([-1, 1]) * rng.uniform(3.5, 7.0) * lft,
                "upright",
                0.3,
            )
        )
    for _ in range(cfg.n_potholes):
        p, h = _state(path, rng.uniform(40, L - 40))
        psi = np.radians(h)
        lft = np.array([-np.cos(psi), np.sin(psi)])
        objs.append(("pothole", p + rng.uniform(-1.8, 1.8) * lft, "flat", rng.uniform(0.3, 0.7)))
    pairs = []
    for _ in range(cfg.neighbour_pairs):
        p, h = _state(path, rng.uniform(40, L - 40))
        psi = np.radians(h)
        f, lft = np.array([np.sin(psi), np.cos(psi)]), np.array([-np.cos(psi), np.sin(psi)])
        c = p + rng.uniform(-1.5, 1.5) * lft
        sep = rng.uniform(0.6, 1.5)
        dv = sep / 2 * f
        pairs.append((len(objs), len(objs) + 1))
        objs += [("pothole", c - dv, "flat", 0.35), ("pothole", c + dv, "flat", 0.35)]
    mt = cfg.mount
    mc = (mt[0] + rng.normal(0, 0.02), mt[1] + rng.normal(0, cfg.cal_pitch_sd_deg))
    passes = [_pass(cfg, rng, path, objs, off, mt, mc) for off in (0.0, 600.0)]
    methods = ["phone_tag", "phone_tag_mean", "offset_single", "offset_ivw_floor", "m10_gls"]
    err = {m: [] for m in methods}
    r95_cover, r95_ivw, seen, resolved = [], [], 0, 0
    objects: list[Obj] = []
    for pi, (per, fr, _) in enumerate(passes):
        for oi, obs in per.items():
            seen += 1
            truth = objs[oi][1]
            fu = gls(obs)
            b = baselines(obs)
            for m in methods[:4]:
                if b[m] is not None:
                    err[m].append(float(np.hypot(*(b[m] - truth))))
            if fu is not None:
                resolved += 1
                e = float(np.hypot(*(fu.x - truth)))
                err["m10_gls"].append(e)
                r95_cover.append(e <= ellipse(fu.P)[3])
                res = [o for o in obs if o.status == "resolved"]
                Pi = np.linalg.inv(sum(np.linalg.inv(o.cov_total()) for o in res))
                w_, V_ = np.linalg.eigh(Pi)
                Pi = V_ @ np.diag(np.maximum(w_, min(o.sigma_pos for o in res) ** 2)) @ V_.T  # prototype floor
                r95_ivw.append(float(np.hypot(*(b["offset_ivw_floor"] - truth))) <= ellipse(Pi)[3])
            lab = objs[oi][0]
            ts = [o.t_ns for o in obs]
            objects.append(
                Obj(
                    f"{pi}:{oi}",
                    "pothole" if lab == "pothole" else lab,
                    lab,
                    {(pi, f) for f in fr.get(oi, set())},
                    min(ts),
                    max(ts),
                    fu,
                    obs,
                )
            )
    # duplicates: same object across passes; distinct neighbours within each pass
    byk = {o.key: o for o in objects}
    dup_stats = {"true_duplicates": {}, "distinct_neighbours": {}}
    loc = [o for o in objects if o.fused is not None]
    for oi in range(len(objs)):
        a, b = byk.get(f"0:{oi}"), byk.get(f"1:{oi}")
        if a and b:
            dec, _, _ = assess_pair(a, b, loc, DupParams())
            dup_stats["true_duplicates"][dec] = dup_stats["true_duplicates"].get(dec, 0) + 1
    for i, j in pairs:
        for pi in (0, 1):
            for qi in (0, 1):
                a, b = byk.get(f"{pi}:{i}"), byk.get(f"{qi}:{j}")
                if a and b:
                    dec, _, _ = assess_pair(a, b, loc, DupParams())
                    dup_stats["distinct_neighbours"][dec] = dup_stats["distinct_neighbours"].get(dec, 0) + 1

    def st(v):
        v = np.array(v)
        return {
            "n": int(len(v)),
            "median_m": round(float(np.median(v)), 3) if len(v) else None,
            "p95_m": round(float(np.percentile(v, 95)), 3) if len(v) else None,
        }

    return {
        "objects_passes_seen": seen,
        "resolved_fraction": round(resolved / max(1, seen), 4),
        "methods": {m: st(err[m]) for m in methods},
        "m10_r95_coverage": round(float(np.mean(r95_cover)), 4) if r95_cover else None,
        "ivw_floor_r95_coverage": round(float(np.mean(r95_ivw)), 4) if r95_ivw else None,
        "heading_calibration": passes[0][2].calibration,
        "duplicates": dup_stats,
    }
