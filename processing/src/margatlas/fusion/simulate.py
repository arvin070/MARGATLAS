"""SYNTHETIC end-to-end evaluation of geolocation + fusion with known ground truth (not field accuracy).

A vehicle drives a path at constant speed; frames are sampled every frame_dt seconds (like M03 extraction). Objects
(upright assets at the roadside, flat potholes on the carriageway) are projected into the image with the TRUE pose
through the M05 projector model; detections get pixel noise, misses and false positives; geolocation then uses a
NOISY pose (correlated GNSS error, heading error). Metrics: median geolocation error, duplicate rate, precision,
recall (objects seen at least once).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from shapely.geometry import LineString

from ..calibration.projection import GroundProjector, MountState
from .fuse import Det, associate, fused_cov
from .geoloc import ground_pixel, locate

NS = 1_000_000_000
K = np.array([[1000.0, 0, 640], [0, 1000.0, 360], [0, 0, 1]])
W, H = 1280, 720


@dataclass(frozen=True)
class SimConfig:
    speed_mps: float = 10.0
    frame_dt_s: float = 1.0
    gnss_sigma_m: float = 1.0  # correlated (Gauss-Markov, tau 30 s) per axis, after smoothing
    heading_sigma_deg: float = 1.0
    pixel_sigma: float = 2.0
    p_detect: float = 0.85
    fp_per_frame: float = 0.1
    n_assets: int = 40
    n_potholes: int = 40
    mount: tuple = (1.1, -15.0, 0.0)  # height, pitch, roll
    seed: int = 0


def _path() -> LineString:
    a = np.radians(np.linspace(0, 90, 300))
    arc = np.column_stack([600 + 200 * np.sin(a), 200 * (1 - np.cos(a))])
    return LineString(np.vstack([[[0, 0]], [[600, 0]], arc[1:]]))


def run(cfg: SimConfig) -> dict:
    rng = np.random.default_rng(cfg.seed)
    path = _path()
    L = path.length
    h, pitch, roll = cfg.mount
    proj = GroundProjector(
        K, np.zeros(5), MountState(h, pitch, roll, sigma_pitch_deg=0.3, sigma_roll_deg=0.3, sigma_height_m=0.02)
    )

    def state(s):
        p = np.array(path.interpolate(s).coords[0])
        q = np.array(path.interpolate(min(L, s + 1)).coords[0]) - np.array(path.interpolate(max(0, s - 1)).coords[0])
        return p, np.arctan2(q[0], q[1])  # heading clockwise from north (+y)

    objs = []
    for k in range(cfg.n_assets + cfg.n_potholes):
        s = rng.uniform(30, L - 30)
        p, psi = state(s)
        lft = np.array([-np.cos(psi), np.sin(psi)])
        if k < cfg.n_assets:
            lab, lat = ("signboard" if k % 2 else "streetlight"), rng.choice([-1, 1]) * rng.uniform(3.5, 7.0)
        else:
            lab, lat = "pothole", rng.uniform(-1.5, 1.5)
        objs.append((lab, p + lat * lft))
    times = np.arange(0, L / cfg.speed_mps, cfg.frame_dt_s)
    phi = np.exp(-cfg.frame_dt_s / 30.0)
    gm = rng.normal(0, cfg.gnss_sigma_m, 2)
    dets, seen, truth = [], set(), {}
    for fi, t in enumerate(times):
        p, psi = state(t * cfg.speed_mps)
        gm = phi * gm + rng.normal(0, cfg.gnss_sigma_m * np.sqrt(1 - phi**2), 2)
        f, lft = np.array([np.sin(psi), np.cos(psi)]), np.array([-np.cos(psi), np.sin(psi)])
        pose = {
            "e": p[0] + gm[0],
            "n": p[1] + gm[1],
            "heading_deg": float(np.degrees(psi + np.radians(rng.normal(0, cfg.heading_sigma_deg))) % 360),
            "sigma_heading_deg": cfg.heading_sigma_deg,
            "sigma_pos": cfg.gnss_sigma_m,
            "speed": cfg.speed_mps,
        }
        cand = []
        for oi, (lab, q) in enumerate(objs):
            d = q - p
            x, y = float(d @ f), float(d @ lft)
            if not 3 <= np.hypot(x, y) <= 25 or x <= 0:
                continue
            px = proj.to_pixel(x, y)
            if px is None or not (0 <= px[0] < W and 0 <= px[1] < H):
                continue
            seen.add(oi)
            if rng.random() > cfg.p_detect:
                continue
            u, v = px[0] + rng.normal(0, cfg.pixel_sigma), px[1] + rng.normal(0, cfg.pixel_sigma)
            box = (u - 10, v - 60, u + 10, v) if lab != "pothole" else (u - 20, v - 10, u + 20, v + 10)
            cand.append((lab, box, oi))
        for _ in range(rng.poisson(cfg.fp_per_frame)):
            u, v = rng.uniform(0, W), rng.uniform(H * 0.55, H)
            cand.append((rng.choice(["pothole", "signboard"]), (u - 15, v - 15, u + 15, v + 15), -1))
        for k, (lab, box, oi) in enumerate(cand):
            box = tuple(max(0.0, c) for c in box)
            gp = proj.project(*ground_pixel(lab, box))
            wp = locate(pose, gp, 0)
            dets.append(Det(f"d{fi}_{k}", lab, int(t * NS), 0.9, wp.e, wp.n, wp.cov, cfg.gnss_sigma_m**2, ("s", fi)))
            truth[f"d{fi}_{k}"] = oi
    clusters = associate(dets)
    located = [c for c in clusters if c.located]
    # truth-based scoring: each located cluster belongs to the object most of its member detections came from
    owner = []
    for c in located:
        ids = [truth[m.det_id] for m in c.members if m.e is not None]
        vals, cnts = np.unique(ids, return_counts=True)
        owner.append(int(vals[np.argmax(cnts)]))
    by_obj: dict[int, list[int]] = {}
    for ci, oi in enumerate(owner):
        if oi >= 0:
            by_obj.setdefault(oi, []).append(ci)
    errors, dup = [], 0
    for oi, cis in by_obj.items():
        main = max(cis, key=lambda ci: len(located[ci].members))
        mu = np.linalg.solve(located[main].info, located[main].info_vec)
        errors.append(float(np.hypot(*(mu - objs[oi][1]))))
        dup += len(cis) - 1
    false_clusters = sum(1 for oi in owner if oi < 0)
    located_objects = {truth[d.det_id] for d in dets if d.e is not None and truth[d.det_id] >= 0}
    n_true_clusters = len(located) - false_clusters
    sig = [float(np.sqrt(np.trace(fused_cov(c)) / 2)) for c in located]
    return {
        "objects": len(objs),
        "objects_seen": len(seen),
        "detections": len(dets),
        "clusters_located": len(located),
        "clusters_unlocated": len(clusters) - len(located),
        "recall_seen": round(len(by_obj) / max(1, len(seen)), 4),
        "recall_located": round(len(by_obj) / max(1, len(located_objects)), 4),
        "false_cluster_fraction": round(false_clusters / max(1, len(located)), 4),
        "duplicate_rate": round(dup / max(1, n_true_clusters), 4),
        "median_geoloc_error_m": round(float(np.median(errors)), 3) if errors else None,
        "p90_geoloc_error_m": round(float(np.percentile(errors, 90)), 3) if errors else None,
        "median_stated_sigma_m": round(float(np.median(sig)), 3) if sig else None,
    }
