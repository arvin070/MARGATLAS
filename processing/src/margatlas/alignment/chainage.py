"""Path construction, chainage and fixed-length segmentation of the travelled path.

* The path is the sequence of smoothed positions with stationary runs collapsed to one vertex.
* It is split into *parts* at GNSS gaps longer than max_gap_s: the route between parts is unknown.
  Chainage continues across a gap using the straight-line chord, which is a LOWER BOUND of the true
  distance; every later chainage value is flagged as depending on that lower bound.
* Distances are WGS84 geodesic (Karney); segment geometry is cut in the local UTM frame.
* Chainage uncertainty (1 sigma) = sqrt(sigma_pos(start)^2 + sigma_pos(point)^2): endpoint position
  uncertainty only. Path-shape error (corner cutting, noise between fixes) is not included and is assessed
  separately against synthetic ground truth (docs/ALIGNMENT.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString
from shapely.ops import substring

from .geo import Projector, geodesic_steps

NS = 1_000_000_000


@dataclass
class Part:
    idx: np.ndarray  # indices into the smoothed sample arrays (path vertices)
    chain_start_m: float
    length_m: float


@dataclass
class Path:
    vertex_idx: np.ndarray
    chainage: np.ndarray  # per vertex (m)
    parts: list[Part]
    gaps: list[dict] = field(default_factory=list)


def build_path(
    t: np.ndarray,
    e: np.ndarray,
    n: np.ndarray,
    lon: np.ndarray,
    lat: np.ndarray,
    use: np.ndarray,
    stationary: np.ndarray,
    max_gap_s: float,
    min_step_m: float = 0.05,
) -> Path:
    idx = np.flatnonzero(use)
    keep: list[int] = []
    for i in idx:
        if keep and stationary[i] and stationary[keep[-1]]:
            continue  # collapse stationary run to its first vertex
        if keep and np.hypot(e[i] - e[keep[-1]], n[i] - n[keep[-1]]) < min_step_m:
            continue
        keep.append(int(i))
    v = np.array(keep, dtype=np.int64)
    chain = np.zeros(len(v))
    parts: list[Part] = []
    gaps: list[dict] = []
    if len(v) == 0:
        return Path(v, chain, parts, gaps)
    steps = geodesic_steps(lon[v], lat[v])
    dt = np.diff(t[v]) / NS
    # A gap is an interval between consecutive USED fixes longer than max_gap_s (a collapsed stop is not a gap).
    big_after = idx[:-1][np.diff(t[idx]) > max_gap_s * NS]  # used-fix index at which a long interval starts
    start = 0
    for k in range(1, len(v)):
        chain[k] = chain[k - 1] + steps[k - 1]
        if np.any((big_after >= v[k - 1]) & (big_after < v[k])):
            parts.append(Part(v[start:k], chain[start], chain[k - 1] - chain[start]))
            gaps.append(
                {
                    "from_index": int(v[k - 1]),
                    "to_index": int(v[k]),
                    "duration_s": round(float(dt[k - 1]), 3),
                    "chord_m": round(float(steps[k - 1]), 2),
                    "chainage_from_m": round(float(chain[k - 1]), 2),
                    "note": "route inside the gap unknown; chord is a lower bound",
                }
            )
            start = k
    parts.append(Part(v[start:], chain[start], chain[-1] - chain[start]))
    return Path(v, chain, parts, gaps)


@dataclass
class Segment:
    part: int
    chain_start_m: float
    chain_end_m: float
    lonlat: list[tuple[float, float]]
    length_geodesic_m: float
    length_utm_m: float
    sigma_start_m: float
    sigma_end_m: float
    vertex_from: int
    vertex_to: int
    after_gap: bool


def segment_parts(
    path: Path, e: np.ndarray, n: np.ndarray, sigma: np.ndarray, proj: Projector, seg_len_m: float
) -> list[Segment]:
    out: list[Segment] = []
    for pi, part in enumerate(path.parts):
        if len(part.idx) < 2:
            continue
        line = LineString(np.column_stack([e[part.idx], n[part.idx]]))
        # chainage along the part (geodesic) mapped onto planar distance along the UTM line
        pos = np.searchsorted(path.vertex_idx, part.idx)
        chain_v = path.chainage[pos]
        planar_v = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(e[part.idx]), np.diff(n[part.idx])))])
        c0, c1 = chain_v[0], chain_v[-1]
        # cut points at multiples of seg_len in global chainage
        first = (np.floor(c0 / seg_len_m) + 1) * seg_len_m
        cuts = np.concatenate([[c0], np.arange(first, c1, seg_len_m), [c1]])
        cuts = cuts[np.concatenate([[True], np.diff(cuts) > 0.01])]
        for a, b in zip(cuts[:-1], cuts[1:], strict=True):
            pa, pb = np.interp([a, b], chain_v, planar_v)
            sub = substring(line, pa, pb)
            if sub.geom_type != "LineString" or len(sub.coords) < 2:
                continue
            xy = np.asarray(sub.coords)
            lo, la = proj.to_wgs84(xy[:, 0], xy[:, 1])
            ia = int(np.clip(np.searchsorted(chain_v, a), 0, len(part.idx) - 1))
            ib = int(np.clip(np.searchsorted(chain_v, b), 0, len(part.idx) - 1))
            out.append(
                Segment(
                    part=pi,
                    chain_start_m=float(a),
                    chain_end_m=float(b),
                    lonlat=list(zip(lo.tolist(), la.tolist(), strict=True)),
                    length_geodesic_m=float(geodesic_steps(lo, la).sum()),
                    length_utm_m=float(sub.length),
                    sigma_start_m=float(sigma[part.idx[ia]]),
                    sigma_end_m=float(sigma[part.idx[ib]]),
                    vertex_from=int(part.idx[ia]),
                    vertex_to=int(part.idx[ib]),
                    after_gap=pi > 0,
                )
            )
    return out
