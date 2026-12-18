#!/usr/bin/env python3
"""Measure length-estimation error of raw vs filtered vs smoothed GNSS on SYNTHETIC tracks with known length.

    cd processing && uv run python ../scripts/evaluate_m04.py --seeds 20 --out ../docs/benchmarks/m04_length_eval.json

Error model: Gauss-Markov correlated + white noise (see margatlas.alignment.simulate). These are simulation
results only; they do not show the field accuracy of any phone. Signed error = estimate / truth - 1.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

import numpy as np

from margatlas.alignment import simulate as S
from margatlas.alignment.core import AlignParams, align
from margatlas.alignment.geo import Projector
from margatlas.alignment.gnss import RawGnss

P = Projector(32644)
E0, N0 = 410_000.0, 1_437_000.0
SCENARIOS = {
    "straight_1km_open_sky": (lambda: S.straight(1000), {}),
    "straight_1km_urban_noise": (lambda: S.straight(1000), {"sigma_gm_m": 5.0, "sigma_w_m": 3.0}),
    "arc_r200_120deg": (lambda: S.arc(200, 120), {}),
    "s_curve_r60_8mps": (lambda: S.s_curve(60, 90), {"speed_mps": 8.0}),
    "stop_and_go_800m": (lambda: S.straight(800), {"stop_start_s": 60, "stop_end_s": 60, "stops_mid": ((400, 90),)}),
    "outliers_6x80m": (lambda: S.straight(1000), {"outliers": 6, "outlier_m": 80.0}),
    "dropout_30s_2km": (lambda: S.straight(2000), {"dropouts": ((60, 90),)}),
    "dropout_30s_on_arc_r150": (lambda: S.arc(150, 180), {"dropouts": ((15, 45),)}),
}
KEYS = {"raw": "raw_valid_fixes_geodesic_m", "filtered": "filtered_geodesic_m", "smoothed": "smoothed_geodesic_m"}


def one(path, kw, seed):
    s = S.simulate(path, seed=seed, **kw)
    lon, lat = P.to_wgs84(s.e + E0, s.n + N0)
    n = len(s.t_ns)
    g = RawGnss(
        s.t_ns,
        np.arange(n, dtype=np.int64),
        lat,
        lon,
        s.h_acc,
        s.speed,
        np.full(n, 0.3),
        s.bearing,
        np.full(n, 3.0),
        np.zeros(n, bool),
    )
    r = align(g, None, AlignParams(), epsg=32644)
    return {k: r.lengths[v] / s.true_length_m - 1 for k, v in KEYS.items()} | {
        "true_m": s.true_length_m,
        "gaps": len(r.path.gaps),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--out")
    a = ap.parse_args()
    t0 = time.perf_counter()
    results = {}
    for name, (mk, kw) in SCENARIOS.items():
        runs = [one(mk(), kw, seed) for seed in range(a.seeds)]
        row = {"true_length_m": round(runs[0]["true_m"], 2), "seeds": a.seeds}
        for k in KEYS:
            e = np.array([r[k] for r in runs]) * 100
            row[k] = {
                "mean_pct": round(float(e.mean()), 3),
                "mean_abs_pct": round(float(np.abs(e).mean()), 3),
                "p95_abs_pct": round(float(np.percentile(np.abs(e), 95)), 3),
                "max_abs_pct": round(float(np.abs(e).max()), 3),
            }
        row["note"] = "smoothed includes the gap chord (lower bound)" if runs[0]["gaps"] else ""
        results[name] = row
        print(
            f"{name:26s} raw {row['raw']['mean_pct']:+7.2f}% | filtered {row['filtered']['mean_pct']:+7.2f}% | "
            f"smoothed {row['smoothed']['mean_pct']:+6.2f}% (mean |e| {row['smoothed']['mean_abs_pct']:.2f}%, p95 {row['smoothed']['p95_abs_pct']:.2f}%, max {row['smoothed']['max_abs_pct']:.2f}%)"
        )
    doc = {
        "what": "length error vs synthetic ground truth (simulation only, not field accuracy)",
        "error_model": "per-axis Gauss-Markov (sigma 1.5 m, tau 30 s) + white (1.0 m) unless overridden; 1 Hz fixes; Doppler speed/bearing",
        "params": AlignParams().to_dict(),
        "runtime_s": round(time.perf_counter() - t0, 1),
        "results": results,
    }
    if a.out:
        with open(a.out, "w") as f:
            json.dump(doc, f, indent=2)
            f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
