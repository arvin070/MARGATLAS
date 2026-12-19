"""SYNTHETIC common reference for M12 ablations (simulation only - not field accuracy).

One labelled ground truth per seed, shared by every method: potholes the wheels HIT, potholes the vehicle AVOIDED
(between or outside the wheel tracks), speed humps, rough stretches (from the M11 half-car generator). The IMU
side is the real M11 analysis of the simulated signals; the camera side is simulated from the truth (detection
probability, aggregated score, frames, chainage and lateral errors, false positives). Methods: camera-only,
IMU-only, multimodal fusion, and ablations (absence of vibration invalidates; no traversal model; no adaptive
weights). A hazard is reported when confidence >= 0.5.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from ..motion.analyse import analyse
from ..motion.simulate import VibSimConfig, simulate
from .fusion import CamObj, FusionParams, ImuEvt, Passage, fuse

FAMILY = {
    "pothole": "pothole",
    "pothole_candidate_imu": "pothole",
    "speed_breaker_candidate": "speed_breaker",
    "rough_surface": "rough",
    "surface_shock_unclassified": "any",
}


@dataclass(frozen=True)
class JointConfig:
    vib: VibSimConfig = VibSimConfig()
    camera_recall: float = 0.85
    camera_fp_per_km: float = 1.0
    chainage_sigma_m: float = 1.5
    lateral_sigma_m: float = 0.3
    imu_chainage_sigma_m: float = 1.5
    seed: int = 0


def build(cfg: JointConfig):
    d = simulate(replace(cfg.vib, seed=cfg.seed))
    rng = np.random.default_rng(cfg.seed + 777)
    tr = d["track"]
    t_ns = ((tr["t"] - 1000.0) * 1e9).astype(np.int64) + 10**12  # same monotonic clock as the simulated IMU
    s = tr["s"]

    def t_at_s(x):
        i = int(np.searchsorted(s, x))
        return int(t_ns[min(i, len(t_ns) - 1)])

    truth = []
    for e in d["truth"]:
        typ = {
            "pothole_like_impact": "pothole_hit",
            "speed_breaker_like": "speed_breaker",
            "rough_surface_segment": "rough",
        }[e["type"]]
        s1 = e["s"] + (np.interp(e["t1"], tr["t"], s) - np.interp(e["t0"], tr["t"], s)) if typ == "rough" else e["s"]
        truth.append({"type": typ, "s0": e["s"], "s1": s1})
    for a in d["avoided"]:
        truth.append({"type": "pothole_avoided", "s0": a["s"], "s1": a["s"]})
    cams = []
    for k, tt in enumerate(truth):
        if not tt["type"].startswith("pothole") or rng.random() > cfg.camera_recall:
            continue
        if tt["type"] == "pothole_hit":
            lat = rng.choice([-0.75, 0.75]) + rng.normal(0, 0.1)
        else:
            lat = rng.choice([rng.uniform(-0.2, 0.2), rng.choice([-1, 1]) * rng.uniform(1.45, 2.0)])
        frames = int(rng.integers(1, 6))
        cams.append(
            CamObj(
                f"cam{k}",
                "pothole",
                float(rng.uniform(0.55, 0.95)),
                frames,
                tt["s0"] + rng.normal(0, cfg.chainage_sigma_m),
                cfg.chainage_sigma_m,
                lat + rng.normal(0, cfg.lateral_sigma_m),
                cfg.lateral_sigma_m,
                t_at_s(tt["s0"] - 15),
                0.8,
                extra={"truth": k},
            )
        )
    L = d["length_m"]
    for j in range(rng.poisson(cfg.camera_fp_per_km * L / 1000)):
        x = rng.uniform(50, L - 50)
        cams.append(
            CamObj(
                f"fp{j}",
                "pothole",
                float(rng.uniform(0.4, 0.8)),
                int(rng.integers(1, 3)),
                x,
                cfg.chainage_sigma_m,
                rng.uniform(-2, 2),
                cfg.lateral_sigma_m,
                t_at_s(x - 15),
                0.8,
                extra={"truth": None},
            )
        )
    an = analyse(d["t_acc"], d["acc"], d["t_gyr"], d["gyr"], d["t_speed"], d["speed"])
    imus = []
    for k, e in enumerate(an.events):
        sx = float(np.interp(e["t_peak"], t_ns, s))
        ex = {}
        if e["candidate_type"] == "rough_surface_segment":
            ex = {
                "chainage_start": float(np.interp(e["t_start"], t_ns, s)),
                "chainage_end": float(np.interp(e["t_end"], t_ns, s)),
            }
        sc = max(e["rule_scores"].values()) if e["rule_scores"] else 0.5
        imus.append(
            ImuEvt(
                f"imu{k}",
                e["candidate_type"],
                float(sc),
                e["t_peak"],
                sx + rng.normal(0, 1.0),
                cfg.imu_chainage_sigma_m,
                e["features"].get("speed_mps"),
                an.mount["grade"],
                ex,
            )
        )
    passage = Passage(
        t_ns, s.astype(float), tr["v"].astype(float), (int(d["t_acc"][0]), int(d["t_acc"][-1])), an.mount["grade"]
    )
    return {
        "truth": truth,
        "cams": cams,
        "imus": imus,
        "passage": passage,
        "length_km": L / 1000,
        "mount": an.mount["grade"],
    }


METHODS = {
    "camera_only": FusionParams(use_imu=False),
    "imu_only": FusionParams(use_camera=False),
    "multimodal": FusionParams(),
    "ablation_absence_invalidates": FusionParams(absence_lr_override=0.1),
    "ablation_no_traversal_model": FusionParams(traversal_model=False),
    "ablation_no_adaptive_weights": FusionParams(adaptive_weights=False),
}


def score(world, hazards, thr=0.5) -> dict:
    truth = world["truth"]
    rep = [h for h in hazards if h["confidence"] >= thr and h["chainage"] is not None]
    hit_t = set()
    tp = fp = 0
    fails = []
    for h in rep:
        fam = FAMILY.get(h["hazard_type"], "other")
        best = None
        for k, t in enumerate(truth):
            tfam = "pothole" if t["type"].startswith("pothole") else t["type"]
            if fam not in ("any", tfam):
                continue
            if t["type"] == "rough":
                ok = t["s0"] - 4 <= h["chainage"] <= t["s1"] + 4
            else:
                ok = abs(h["chainage"] - t["s0"]) <= 5
            if ok:
                best = k
                break
        if best is None:
            fp += 1
            fails.append(
                {
                    "false_hazard": h["hazard_type"],
                    "chainage": round(h["chainage"], 1),
                    "confidence": h["confidence"],
                    "status": h["status"],
                }
            )
        else:
            tp += 1
            hit_t.add(best)
    out = {
        "reported": len(rep),
        "true_positive_hazards": tp,
        "false_hazards": fp,
        "false_per_km": round(fp / world["length_km"], 3),
    }
    for typ in ("pothole_hit", "pothole_avoided", "speed_breaker", "rough"):
        idx = [k for k, t in enumerate(truth) if t["type"] == typ]
        found = [k for k in idx if k in hit_t]
        out[typ] = {"truth": len(idx), "found": len(found)}
        for k in idx:
            if k not in hit_t:
                fails.append({"missed": typ, "chainage": round(truth[k]["s0"], 1)})
    out["failures"] = fails
    return out


def run(cfg: JointConfig) -> dict:
    w = build(cfg)
    return {m: score(w, fuse(w["cams"], w["imus"], w["passage"], p)) for m, p in METHODS.items()} | {
        "mount_grade": w["mount"],
        "length_km": w["length_km"],
    }
