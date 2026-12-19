"""Continuous carriageway width profile along chainage and narrow-section identification.

Aggregation per chainage bin (default 10 m):
* cross-sections of the SAME frame share one pose and are correlated: each frame first contributes its median
  width (and median random sigma);
* frames are combined with a median; random sigma = max(median frame sigma, 1.4826 MAD of frame values) / sqrt(n)
  (n = frames); the static (mount calibration) component is correlated over the survey and does NOT shrink;
* bins traversed without any valid cross-section are kept with null width and the dominant rejection code.

Narrow sections (candidates for engineer review):
* ``below_threshold``: width + z sigma < threshold (default 5.5 m, IRC intermediate-lane carriageway; configurable);
* ``local_constriction``: width + z sigma < median of the surrounding bins (+-window/2, >= 4 bins) - drop_m.
Consecutive qualifying bins (allowing one bin without data, never a valid non-qualifying bin) form one section.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class ProfileParams:
    bin_m: float = 10.0
    narrow_threshold_m: float = 5.5
    z: float = 1.645
    constriction_drop_m: float = 1.0
    constriction_window_m: float = 100.0
    min_neighbours: int = 4


def aggregate(sections: list[dict], p: ProfileParams = ProfileParams()) -> list[dict]:
    """sections: dicts with chainage_m, status, code, width_m, sigma_random_m, sigma_static_m, frame_key, t_mono_ns,
    road_segment_id, id. Returns one dict per traversed bin (ordered by chainage)."""
    bins: dict[int, list[dict]] = defaultdict(list)
    for s in sections:
        if s.get("chainage_m") is None:
            continue
        bins[int(math.floor(s["chainage_m"] / p.bin_m))].append(s)
    out = []
    for b in sorted(bins):
        rows = bins[b]
        ok = [r for r in rows if r["status"] == "ok"]
        rec = {
            "bin": b,
            "chainage_start_m": round(b * p.bin_m, 3),
            "chainage_end_m": round((b + 1) * p.bin_m, 3),
            "chainage_m": round((b + 0.5) * p.bin_m, 3),
            "attempted": len(rows),
            "valid": len(ok),
            "road_segment_id": Counter(r["road_segment_id"] for r in rows if r.get("road_segment_id")).most_common(1)[
                0
            ][0]
            if any(r.get("road_segment_id") for r in rows)
            else None,
            "t_mono_ns": int(np.median([r["t_mono_ns"] for r in rows])),
            "member_ids": [r["id"] for r in ok],
            "attempt_ids": [r["id"] for r in rows],
        }
        if not ok:
            codes = Counter(r["code"] for r in rows if r.get("code"))
            rec |= {
                "width_m": None,
                "sigma_m": None,
                "frames": 0,
                "code": codes.most_common(1)[0][0] if codes else "no_measurement",
                "reason": "no valid cross-section in bin; rejections: "
                + ", ".join(f"{k} x{v}" for k, v in codes.most_common(4)),
            }
            out.append(rec)
            continue
        per_frame = defaultdict(list)
        for r in ok:
            per_frame[r["frame_key"]].append(r)
        fv = np.array([np.median([r["width_m"] for r in v]) for v in per_frame.values()])
        fs = np.array([np.median([r["sigma_random_m"] for r in v]) for v in per_frame.values()])
        n = len(fv)
        w = float(np.median(fv))
        spread = 1.4826 * float(np.median(np.abs(fv - w))) if n >= 3 else 0.0
        s_rand = max(float(np.median(fs)), spread) / math.sqrt(n)
        s_stat = float(np.median([r["sigma_static_m"] for r in ok]))
        sw = [r["surface_width_m"] for r in ok if r.get("surface_width_m") is not None]
        rec |= {
            "width_m": round(w, 4),
            "sigma_m": round(math.hypot(s_rand, s_stat), 4),
            "sigma_random_m": round(s_rand, 4),
            "sigma_static_m": round(s_stat, 4),
            "frame_spread_m": round(spread, 4),
            "frames": n,
            "surface_width_m": round(max(float(np.median(sw)), w), 4) if sw else None,
            "confidence": round(float(np.median([r["confidence"] for r in ok])), 3),
            "code": None,
            "reason": None,
        }
        out.append(rec)
    return out


def _runs(flags: list[bool], valid: list[bool], max_gap: int = 1) -> list[tuple[int, int]]:
    runs, start, gap = [], None, 0
    for i, (f, v) in enumerate(zip(flags, valid, strict=True)):
        if f:
            if start is None:
                start = i
            last, gap = i, 0
        elif start is not None:
            if v or gap >= max_gap:
                runs.append((start, last))
                start, gap = None, 0
            else:
                gap += 1
    if start is not None:
        runs.append((start, last))
    return runs


def narrow_sections(bins: list[dict], p: ProfileParams = ProfileParams()) -> list[dict]:
    valid = [b["width_m"] is not None for b in bins]
    up = [b["width_m"] + p.z * b["sigma_m"] if b["width_m"] is not None else None for b in bins]
    below = [u is not None and u < p.narrow_threshold_m for u in up]
    ref = []
    half = p.constriction_window_m / 2
    for b in bins:
        nb = [
            o["width_m"]
            for o in bins
            if o is not b and o["width_m"] is not None and abs(o["chainage_m"] - b["chainage_m"]) <= half
        ]
        ref.append(float(np.median(nb)) if len(nb) >= p.min_neighbours else None)
    constr = [u is not None and r is not None and u < r - p.constriction_drop_m for u, r in zip(up, ref, strict=True)]
    out = []
    for kind, flags in (("below_threshold", below), ("local_constriction", constr)):
        for a, z in _runs(flags, valid):
            members = [bins[i] for i in range(a, z + 1) if flags[i]]
            mn = min(members, key=lambda b: b["width_m"])
            refw = (
                p.narrow_threshold_m
                if kind == "below_threshold"
                else float(np.median([ref[i] for i in range(a, z + 1) if flags[i]]))
            )
            out.append(
                {
                    "kind": kind,
                    "chainage_start_m": bins[a]["chainage_start_m"],
                    "chainage_end_m": bins[z]["chainage_end_m"],
                    "min_width_m": mn["width_m"],
                    "min_width_sigma_m": mn["sigma_m"],
                    "reference_width_m": round(refw, 4),
                    "bins": [b["bin"] for b in members],
                    "road_segment_ids": sorted({b["road_segment_id"] for b in members if b["road_segment_id"]}),
                }
            )
    return out
