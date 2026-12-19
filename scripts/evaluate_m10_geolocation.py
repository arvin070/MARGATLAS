#!/usr/bin/env python3
"""SYNTHETIC evaluation of M10 offset-corrected geolocation vs phone-position tagging (simulation only).

cd processing && uv run python ../scripts/evaluate_m10_geolocation.py --seeds 10 --out ../docs/benchmarks/m10_geolocation_sim.json
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np

from margatlas.positioning.simulate import GeoSimConfig, run

SCENARIOS = {
    "baseline_gnss_1.5m": {},
    "gnss_3m": {"gnss_sigma_m": 3.0},
    "gnss_0.8m_open_sky": {"gnss_sigma_m": 0.8, "gnss_floor_m": 0.5},
    "stops_20s_with_gyro": {"stop_s": 20.0},
    "stops_20s_no_gyro": {"stop_s": 20.0, "gyro": False},
    "no_gyro": {"gyro": False},
    "mount_pitch_error_0.5deg": {"cal_pitch_sd_deg": 0.5},
    "sampling_1fps": {"frame_dt_s": 1.0},
}
METHODS = ["phone_tag", "phone_tag_mean", "offset_single", "offset_ivw_floor", "m10_gls"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = {
        "what": "M10 geolocation on SYNTHETIC geometry (known truth); NOT field accuracy",
        "seeds": a.seeds,
        "base_config": asdict(GeoSimConfig()),
        "scenarios": {},
    }
    for name, kw in SCENARIOS.items():
        rs = [run(replace(GeoSimConfig(seed=s), **kw)) for s in range(a.seeds)]
        out = {"overrides": kw, "resolved_fraction": round(float(np.mean([r["resolved_fraction"] for r in rs])), 4)}
        for m in METHODS:
            out[m] = {
                "median_m": round(
                    float(
                        np.median([r["methods"][m]["median_m"] for r in rs if r["methods"][m]["median_m"] is not None])
                    ),
                    3,
                ),
                "p95_m": round(
                    float(np.median([r["methods"][m]["p95_m"] for r in rs if r["methods"][m]["p95_m"] is not None])), 3
                ),
                "objects": int(sum(r["methods"][m]["n"] for r in rs)),
            }
        out["m10_r95_coverage"] = round(float(np.mean([r["m10_r95_coverage"] for r in rs])), 4)
        out["ivw_floor_r95_coverage"] = round(float(np.mean([r["ivw_floor_r95_coverage"] for r in rs])), 4)
        dup: dict = {"true_duplicates": {}, "distinct_neighbours": {}}
        for r in rs:
            for k in dup:
                for d, c in r["duplicates"][k].items():
                    dup[k][d] = dup[k].get(d, 0) + c
        out["duplicates"] = dup
        out["heading_calibration_status"] = sorted({r["heading_calibration"].get("status", "?") for r in rs})
        res["scenarios"][name] = out
        print(
            name,
            out["resolved_fraction"],
            {m: (out[m]["median_m"], out[m]["p95_m"]) for m in ("phone_tag", "m10_gls")},
            out["m10_r95_coverage"],
            out["ivw_floor_r95_coverage"],
            dup,
            flush=True,
        )
    Path(a.out).write_text(json.dumps(res, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
