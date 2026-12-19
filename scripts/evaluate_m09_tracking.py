#!/usr/bin/env python3
"""SYNTHETIC evaluation of M09 tracking vs baselines (simulation only - not field accuracy).

cd processing && uv run python ../scripts/evaluate_m09_tracking.py --seeds 10 --out ../docs/benchmarks/m09_tracking_sim.json
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np

from margatlas.tracking.simulate import METHODS, TrackSimConfig, run_method, simulate_detections

SCENARIOS = {
    "baseline_2fps": {},
    "sampling_1fps": {"frame_dt_s": 1.0},
    "gnss_sigma_2m": {"gnss_sigma_m": 2.0},
    "detector_recall_0.6": {"p_detect": 0.6},
    "heavy_duplicates_0.3": {"p_duplicate": 0.3},
    "many_occlusions": {"occlusion_events": 80},
    "no_stop": {"stop": None},
}
SUM = [
    "objects_detected",
    "single_view_objects",
    "tracks",
    "incorrect_merges",
    "neighbour_pairs",
    "neighbour_pairs_merged",
    "missed_by_tracker",
    "false_tracks_confirmed",
    "pending_candidates",
]
MEAN = [
    "continuity",
    "mean_tracks_per_object",
    "duplicate_rate",
    "incorrect_merge_rate",
    "missed_by_tracker_rate",
    "duplicate_boxes_flagged",
    "pending_candidate_precision",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = {
        "what": "M09 tracking on SYNTHETIC static-object scenes (known truth); NOT field accuracy",
        "seeds": a.seeds,
        "base_config": asdict(TrackSimConfig()),
        "scenarios": {},
    }
    for name, kw in SCENARIOS.items():
        per = {m: [] for m in METHODS}
        for s in range(a.seeds):
            sim = simulate_detections(replace(TrackSimConfig(seed=s), **kw))
            for m in METHODS:
                per[m].append(run_method(sim, m))
        out = {}
        for m, rs in per.items():
            o = {k: int(sum(r[k] for r in rs if k in r)) for k in SUM if k in rs[0]}
            for k in MEAN:
                vals = [r[k] for r in rs if r.get(k) is not None]
                if vals:
                    o[k] = round(float(np.mean(vals)), 4)
            out[m] = o
        res["scenarios"][name] = {"overrides": kw, "methods": out}
        print(
            name,
            {m: (out[m]["continuity"], out[m]["duplicate_rate"], out[m]["incorrect_merges"]) for m in out},
            flush=True,
        )
    Path(a.out).write_text(json.dumps(res, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
