"""Cross-track duplicate handling and per-track summaries (M09).

After online tracking, pairs of finished tracks of the same class group that never co-occur in a frame (no
cannot-link) and do not overlap in time may be fragments of one object (long occlusion, detector gap):

* **certain fragment -> merged**: same class, relative-gate d2 <= merge_d2, distance <= merge_dist_m, time gap <=
  merge_max_gap_s, and isolation: no other track of the group within merge_isolation_m of either (so a neighbour
  can never be absorbed);
* **uncertain -> CrossTrackCandidate (pending_m10)**: within candidate_dist_m (or the absolute chi-square gate), or a
  class conflict, or unlocated tracks adjacent in time with overlapping boxes. Not merged.

Summaries: score-weighted class distribution and consistency; multi-frame confidence (top-3 mean x support x hit
ratio); best evidence photograph (score, size, border truncation, frame quality, range); survey-level stable ID.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from .tracker import Track, TrackParams, iou


@dataclass(frozen=True)
class CrossParams:
    merge_d2: float = 4.0
    merge_dist_m: float = 0.6
    merge_max_gap_s: float = 10.0
    merge_isolation_m: float = 2.0
    candidate_dist_m: float = 3.0
    chi2_gate: float = 9.2103
    unlocated_max_gap_frames: int = 2
    unlocated_min_iou: float = 0.1


def _t0(t: Track) -> int:
    return t.first.t_ns or 0


def _t1(t: Track) -> int:
    return t.last.t_ns or 0


def _disjoint(a: Track, b: Track) -> bool:
    return _t1(a) < _t0(b) or _t1(b) < _t0(a)


def _ordered(a: Track, b: Track) -> tuple[Track, Track]:
    return (a, b) if _t0(a) <= _t0(b) else (b, a)


def _rel(a: Track, b: Track, tp: TrackParams) -> tuple[float, float, float]:
    a, b = _ordered(a, b)
    la, fb = a.last_located, b.first_located
    gap = max(0.0, ((fb.t_ns or 0) - (la.t_ns or 0)) / 1e9)
    drift = min(np.sqrt(max(la.pose_var or 0, fb.pose_var or 0)), tp.drift0_m + tp.drift_rate_mps * gap)
    S = la.rel_cov() + fb.rel_cov() + np.eye(2) * drift**2
    r = b.position() - a.position()
    return float(r @ np.linalg.solve(S, r)), float(np.hypot(*r)), gap


def cross_track(tracks: list[Track], tp: TrackParams = TrackParams(), cp: CrossParams = CrossParams()):
    """Merges certain fragments in place; returns (kept tracks, merge log, candidate dicts)."""
    alive = {t.tid: t for t in tracks}
    merges = []
    loc = [t for t in tracks if t.located]
    if loc:
        P = np.array([t.position() for t in loc])
        tree = cKDTree(P)
        pairs = sorted(tree.query_pairs(cp.candidate_dist_m))
        cand_pairs = []
        for i, j in pairs:
            a, b = loc[i], loc[j]
            if a.group != b.group or b.tid in a.cannot or not _disjoint(a, b):
                continue
            d2, dist, gap = _rel(a, b, tp)
            cand_pairs.append((d2, dist, gap, a, b))
        cand_pairs.sort(key=lambda x: x[0])
        for d2, dist, gap, a, b in cand_pairs:
            if a.tid not in alive or b.tid not in alive:
                continue
            same = a.last.label == b.last.label and a.first.label == b.first.label
            if same and d2 <= cp.merge_d2 and dist <= cp.merge_dist_m and gap <= cp.merge_max_gap_s:
                pa, pb = a.position(), b.position()
                near = [
                    t
                    for k in set(tree.query_ball_point(pa, cp.merge_isolation_m))
                    | set(tree.query_ball_point(pb, cp.merge_isolation_m))
                    for t in [loc[k]]
                    if t.tid not in (a.tid, b.tid) and t.group == a.group and t.tid in alive
                ]
                if not near and b.tid not in a.cannot:
                    keep, gone = _ordered(a, b)
                    keep.absorb(gone)
                    for t in alive.values():
                        if gone.tid in t.cannot:
                            t.cannot.add(keep.tid)
                    del alive[gone.tid]
                    merges.append(
                        {
                            "kept": keep.tid,
                            "absorbed": gone.tid,
                            "d2": round(d2, 3),
                            "dist_m": round(dist, 3),
                            "gap_s": round(gap, 2),
                            "reason": "certain fragment: same class, within strict relative gate, no neighbour "
                            f"of the class within {cp.merge_isolation_m} m",
                        }
                    )
    cands = []
    kept = list(alive.values())
    loc = [t for t in kept if t.located]
    if loc:
        tree = cKDTree(np.array([t.position() for t in loc]))
        for i, j in sorted(tree.query_pairs(cp.candidate_dist_m)):
            a, b = loc[i], loc[j]
            if a.group != b.group or b.tid in a.cannot or not _disjoint(a, b):
                continue
            d2, dist, gap = _rel(a, b, tp)
            S_abs = a.fused_cov() + b.fused_cov()
            r = b.position() - a.position()
            d2_abs = float(r @ np.linalg.solve(S_abs, r))
            reasons = [f"distance {dist:.2f} m <= {cp.candidate_dist_m} m", f"no co-occurrence; gap {gap:.1f} s"]
            conflict = a.last.label != b.last.label
            if conflict:
                reasons.append(f"class conflict {a.last.label} vs {b.last.label}")
            if dist <= cp.merge_dist_m and not conflict:
                reasons.append("another track of the class is nearby: not merged automatically")
            cands.append(
                {
                    "a": a.tid,
                    "b": b.tid,
                    "kind": "possible_fragment_class_conflict" if conflict else "possible_fragment",
                    "distance_m": round(dist, 3),
                    "mahalanobis_d2": round(min(d2, d2_abs), 3),
                    "time_gap_s": round(gap, 2),
                    "classes": [a.last.label, b.last.label],
                    "reasons": reasons,
                }
            )
    unl = sorted([t for t in kept if not t.located], key=lambda t: t.first.seq)
    for a in unl:
        for b in kept:
            if b is a or b.group != a.group or b.tid in a.cannot:
                continue
            gap_f = b.first.seq - a.last.seq
            if 0 < gap_f <= cp.unlocated_max_gap_frames and iou(a.last.box, b.first.box) >= cp.unlocated_min_iou:
                cands.append(
                    {
                        "a": a.tid,
                        "b": b.tid,
                        "kind": "possible_fragment_unlocated",
                        "distance_m": None,
                        "mahalanobis_d2": None,
                        "time_gap_s": round(max(0.0, ((b.first.t_ns or 0) - (a.last.t_ns or 0)) / 1e9), 2),
                        "classes": [a.last.label, b.first.label],
                        "reasons": [f"no ground position; boxes overlap across a {gap_f}-frame gap"],
                    }
                )
    return kept, merges, cands


def class_summary(t: Track) -> tuple[str, dict[str, float], float]:
    w: dict[str, float] = {}
    for m in t.members:
        w[m.label] = w.get(m.label, 0.0) + max(m.score, 1e-6)
    tot = sum(w.values())
    dist = {k: round(v / tot, 4) for k, v in sorted(w.items())}
    s = sum(dist.values())
    top = max(dist, key=dist.get)
    dist[top] = round(dist[top] + (1 - s), 4)  # exact sum 1
    return top, dist, dist[top]


def confidence(t: Track) -> dict:
    s = sorted((m.score for m in t.members), reverse=True)
    frames = len({m.seq for m in t.members})
    top3 = float(np.mean(s[:3]))
    support = 1 - 0.5**frames
    hit = frames / (frames + t.misses) if t.located else 1.0
    return {
        "max_score": round(s[0], 4),
        "mean_score": round(float(np.mean(s)), 4),
        "aggregated_score": round(top3 * support * np.sqrt(hit), 4),
        "frames": frames,
    }


def best_evidence(t: Track) -> tuple[str, str]:
    best, bq, why = None, -1.0, ""
    for m in t.members:
        b = m.box
        area = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
        size = min(1.0, np.sqrt(area) / 80.0)
        W, H = m.image_size
        border = 0.5 if W and (b[0] <= 3 or b[1] <= 3 or b[2] >= W - 3 or b[3] >= H - 3) else 1.0
        rng = 0.8 if m.x_fwd is None else (1.0 if 4 <= m.x_fwd <= 15 else 0.7)
        q = m.score * size * border * rng * m.quality
        if q > bq:
            best, bq = m, q
            why = (
                f"score {m.score:.2f} x size {size:.2f} x border {border:.1f} x range {rng:.1f} "
                f"x frame quality {m.quality:.2f} = {q:.3f} (best of {len(t.members)})"
            )
    return best.det_id, why
