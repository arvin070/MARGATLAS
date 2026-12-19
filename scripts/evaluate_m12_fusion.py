#!/usr/bin/env python3
"""SYNTHETIC ablation of M12 hazard fusion on a common labelled reference (simulation only - not field accuracy).

cd processing && uv run python ../scripts/evaluate_m12_fusion.py --seeds 10 --out ../docs/benchmarks/m12_fusion_sim.json
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from margatlas.hazards.simulate import METHODS, JointConfig, run
from margatlas.motion.simulate import VibSimConfig

SCENARIOS = {
    "baseline": {},
    "night_camera_recall_0.4": {"camera_recall": 0.4},
    "loose_mount": {"vib": VibSimConfig(loose_mount=True)},
    "many_avoided_potholes": {"vib": VibSimConfig(n_avoided=8, route_m=2000.0)},
    "camera_false_positives_3_per_km": {"camera_fp_per_km": 3.0},
}
TYPES = ["pothole_hit", "pothole_avoided", "speed_breaker", "rough"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = {
        "what": "M12 ablation on a SYNTHETIC common reference (held-out seeds 100+); NOT field accuracy",
        "scenarios": {},
    }
    for name, kw in SCENARIOS.items():
        rs = [run(replace(JointConfig(seed=100 + s), **kw)) for s in range(a.seeds)]
        km = sum(r["length_km"] for r in rs)
        o = {"mount_grades": sorted({r["mount_grade"] for r in rs})}
        for m in METHODS:
            d = {"reported": sum(r[m]["reported"] for r in rs), "false_hazards": sum(r[m]["false_hazards"] for r in rs)}
            for t in TYPES:
                tr = sum(r[m][t]["truth"] for r in rs)
                d[f"recall_{t}"] = round(sum(r[m][t]["found"] for r in rs) / max(tr, 1), 3)
            d["precision"] = round((d["reported"] - d["false_hazards"]) / max(d["reported"], 1), 3)
            d["false_per_km"] = round(d["false_hazards"] / km, 3)
            d["example_failures"] = [f for r in rs for f in r[m]["failures"]][:6]
            o[m] = d
        res["scenarios"][name] = o
        print(
            name,
            {
                m: (
                    o[m]["recall_pothole_hit"],
                    o[m]["recall_pothole_avoided"],
                    o[m]["recall_speed_breaker"],
                    o[m]["recall_rough"],
                    o[m]["precision"],
                )
                for m in METHODS
            },
            flush=True,
        )
    Path(a.out).write_text(json.dumps(res, indent=1, default=str) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
