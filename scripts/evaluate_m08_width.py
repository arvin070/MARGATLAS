#!/usr/bin/env python3
"""SYNTHETIC evaluation of M08 carriageway width under varying camera orientation (simulation only - not field
accuracy). Writes per-case MAE / RMSE / bias / coverage / uncertainty calibration / rejection reasons.

    cd processing && uv run python ../scripts/evaluate_m08_width.py --frames 24 --seeds 2 \
        --out ../docs/benchmarks/m08_width_sim.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from margatlas.width.simulate import default_cases, run_case


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=24)
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = {
        "what": "M08 width on SYNTHETIC rendered roads (known truth); NOT field accuracy",
        "frames_per_case_and_seed": a.frames,
        "seeds": a.seeds,
        "camera": "1280x720, f=1000 px, k1=-0.10, k2=0.03; stations 5-15 m ahead",
        "cases": {},
    }
    for c in default_cases(a.frames):
        runs = [run_case(c, seed=s) for s in range(a.seeds)]
        errs_n = sum(r["cross_section"]["n"] for r in runs)
        att = sum(r["attempted_sections"] for r in runs)

        def pooled(key, runs=runs):
            vals = [(r["cross_section"][key], r["cross_section"]["n"]) for r in runs if r["cross_section"]["n"]]
            if not vals:
                return None
            if key == "rmse_m":
                return round(float(np.sqrt(sum(v * v * n for v, n in vals) / sum(n for _, n in vals))), 4)
            return round(float(sum(v * n for v, n in vals) / sum(n for _, n in vals)), 4)

        out["cases"][c.name] = {
            "valid_sections": errs_n,
            "attempted_sections": att,
            "coverage": round(errs_n / att, 4) if att else 0.0,
            "mae_m": pooled("mae_m"),
            "rmse_m": pooled("rmse_m"),
            "bias_m": pooled("bias_m"),
            "p95_abs_m_max_over_seeds": max((r["cross_section"]["p95_abs_m"] or 0) for r in runs) if errs_n else None,
            "accepted_abs_error_gt_0_5m": int(
                sum((r["accepted_abs_error_gt_0_5m_fraction"] or 0) * r["cross_section"]["n"] for r in runs)
            ),
            "within_1sigma": [r["uncertainty_calibration"]["fraction_within_1sigma"] for r in runs],
            "survey_pitch_bias_deg": [r["survey_pitch_bias_deg"] for r in runs],
            "true_calibration_pitch_error_deg": [r["true_calibration_pitch_error_deg"] for r in runs],
            "rejections": {
                k: sum(r["rejections"].get(k, 0) for r in runs) for k in {k for r in runs for k in r["rejections"]}
            },
            "config": runs[0]["config"],
        }
        print(c.name, out["cases"][c.name]["mae_m"], out["cases"][c.name]["coverage"], flush=True)
    Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
