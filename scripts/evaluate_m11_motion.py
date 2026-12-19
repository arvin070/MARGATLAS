#!/usr/bin/env python3
"""SYNTHETIC evaluation of M11 motion candidates (simulation only - not field accuracy).
Rule thresholds were set during development on seeds 0-4; this script evaluates held-out seeds 100+.

    cd processing && uv run python ../scripts/evaluate_m11_motion.py --seeds 10 --out ../docs/benchmarks/m11_motion_sim.json
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, replace
from pathlib import Path

from margatlas.motion.simulate import VibSimConfig, evaluate

SCENARIOS = {
    "baseline_11mps": {},
    "slow_6mps": {"cruise_mps": 6.0},
    "fast_16mps": {"cruise_mps": 16.0},
    "no_gyroscope": {"gyro": False},
    "imu_clock_offset_0.5s": {"imu_clock_offset_s": 0.5},
    "mount_reoriented_25deg": {"orientation_change_deg": 25.0},
    "rougher_base_road": {"roughness_m": 0.008},
    "sampling_gaps_jitter": {"gaps": 30, "jitter_ms": 3.0},
}
TYPES = ["pothole_like_impact", "speed_breaker_like", "rough_surface_segment"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = {
        "what": "M11 on SYNTHETIC half-car vibration (known truth); NOT field accuracy; held-out seeds 100+",
        "base_config": asdict(VibSimConfig()),
        "scenarios": {},
    }
    for name, kw in SCENARIOS.items():
        rs = [evaluate(replace(VibSimConfig(seed=100 + s), **kw)) for s in range(a.seeds)]
        o = {"overrides": kw, "km": round(sum(r["length_km"] for r in rs), 2)}
        for t in TYPES:
            tr = sum(r[t]["truth"] for r in rs)
            any_ = sum(r[t]["detected_any"] for r in rs)
            cor = sum(r[t]["detected_correct_type"] for r in rs)
            pred = sum(r[t]["predicted"] for r in rs)
            pc = sum(r[t]["predicted_correct"] for r in rs)
            o[t] = {
                "truth": tr,
                "recall_any_candidate": round(any_ / max(tr, 1), 3),
                "recall_correct_type": round(cor / max(tr, 1), 3),
                "precision": round(pc / max(pred, 1), 3),
                "predicted": pred,
            }
        o["unmatched_candidates"] = sum(r["unmatched_candidates"] for r in rs)
        o["false_candidates_per_km"] = round(o["unmatched_candidates"] / o["km"], 3)
        conf = {}
        for r in rs:
            for k, v in r["confusion"].items():
                conf[k] = conf.get(k, 0) + v
        o["confusion"] = dict(sorted(conf.items(), key=lambda kv: -kv[1]))
        o["mount_grades"] = sorted({r["mount_grade"] for r in rs})
        o["lag_applied_s"] = [r["lag_applied_s"] for r in rs]
        res["scenarios"][name] = o
        print(
            name,
            {t: (o[t]["recall_correct_type"], o[t]["precision"]) for t in TYPES},
            o["false_candidates_per_km"],
            flush=True,
        )
    Path(a.out).write_text(json.dumps(res, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
