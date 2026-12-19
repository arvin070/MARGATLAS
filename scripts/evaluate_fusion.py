#!/usr/bin/env python3
"""SYNTHETIC evaluation of the fusion prototype geolocation + fusion (simulation only - not field accuracy).

cd processing && uv run python ../scripts/evaluate_fusion.py --seeds 10 --out ../docs/benchmarks/fusion_eval.json
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

import numpy as np

from margatlas.fusion.simulate import SimConfig, run

SCENARIOS = {
    "baseline_gnss1m_heading1deg_1s": {},
    "gnss_3m": {"gnss_sigma_m": 3.0},
    "heading_3deg": {"heading_sigma_deg": 3.0},
    "frames_0p5s": {"frame_dt_s": 0.5},
    "pixel_noise_6px": {"pixel_sigma": 6.0},
    "miss_rate_40pct": {"p_detect": 0.6},
    "false_positives_0p5_per_frame": {"fp_per_frame": 0.5},
}
KEYS = (
    "recall_seen",
    "recall_located",
    "false_cluster_fraction",
    "duplicate_rate",
    "median_geoloc_error_m",
    "p90_geoloc_error_m",
    "median_stated_sigma_m",
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--out")
    a = ap.parse_args()
    res = {}
    for name, kw in SCENARIOS.items():
        r = [run(SimConfig(seed=s, **kw)) for s in range(a.seeds)]
        res[name] = {
            "config": asdict(SimConfig(**kw)),
            **{k: round(float(np.mean([x[k] for x in r])), 4) for k in KEYS},
        }
        print(f"{name:32s} " + " ".join(f"{k}={res[name][k]}" for k in KEYS))
    doc = {
        "what": "fusion prototype geolocation + fusion on synthetic scenes (known truth); not field accuracy",
        "seeds": a.seeds,
        "targets_provisional": {"median_geoloc_error_m": "<= 5", "duplicate_rate": "<= 0.05"},
        "results": res,
    }
    if a.out:
        with open(a.out, "w") as f:
            json.dump(doc, f, indent=2)
            f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
