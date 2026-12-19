"""M09 online multi-frame tracker for STATIC road objects seen from a moving camera.

Design (docs/research/M09_TRACKING.md): ByteTrack-style two-stage association (high-score detections first, then
low-score detections only to existing tracks) and BoT-SORT-style camera-motion compensation - but because road
defects and roadside assets do not move, motion is compensated exactly with the survey pose instead of a Kalman
filter on image boxes:

* located detections (ground-projected by M05 + M04 pose) are gated in the ground plane with the RELATIVE
  frame-to-frame uncertainty: the GNSS error is common to nearby frames (it drifts slowly), so the gate uses the
  projection / heading / frame-time covariance plus a small drift term growing with the time gap, not the full
  absolute pose covariance. This keeps physically distinct neighbours (potholes 0.5-1.5 m apart) apart;
* a located track's box is predicted in the next frame by projecting its world point with that frame's pose
  (scale from the range ratio) - used when the detection itself could not be located;
* unlocated tracks/detections (far, near the horizon, or vehicle stationary without heading) use image IoU between
  consecutive sampled frames;
* Hungarian assignment per frame; one detection per track per frame; tracks updated in the same frame are
  cannot-linked forever (two boxes in one frame are two objects);
* lifecycle: tentative -> confirmed (>= 2 frames) -> lost (expected in view but missed) -> finished (exited the
  view behind/below the camera, or lost for > max_lost_s); lost tracks are re-identified if they reappear;
* same-frame duplicate boxes (IoU >= 0.5, near-containment of similar size, or overlapping boxes whose ground
  points are <= 0.3 m apart) are attached to the primary
  detection's track as duplicates (kept, not counted).

Every decision is logged with its cost terms and reason.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

CRACKS = {"longitudinal_crack", "transverse_crack", "alligator_crack"}
UPRIGHT = {"streetlight", "bus_stop", "signboard", "milestone", "guardrail", "culvert"}
BIG = 1e6


def class_group(label: str) -> str:
    return "crack" if label in CRACKS else label


@dataclass(frozen=True)
class TrackParams:
    high_score: float = 0.5
    chi2_gate: float = 9.2103  # chi-square 2 dof, 0.99
    min_cap_m: float = 0.75
    veto_min_dist_m: float = 1.5  # ground matches longer than this must also overlap the pose-predicted box
    drift0_m: float = 0.10
    drift_rate_mps: float = 0.08
    iou_gate_predicted: float = 0.2
    iou_gate_consecutive: float = 0.3
    class_switch_penalty: float = 0.5
    max_lost_s: float = 3.0
    exit_x_m: float = 2.0
    max_view_range_m: float = 25.0
    dup_iou: float = 0.5
    dup_containment: float = 0.9
    dup_area_ratio: float = 0.5
    dup_ground_m: float = 0.3  # same-frame ground points this close (and overlapping boxes) = one object
    use_spatial: bool = True
    use_pose_prediction: bool = True
    relative_gating: bool = True


@dataclass
class TDet:
    det_id: str
    label: str
    score: float
    seq: int  # index of the sampled frame in survey order
    t_ns: int | None
    box: tuple[float, float, float, float]
    e: float | None = None
    n: float | None = None
    cov: np.ndarray | None = None
    pose_var: float | None = None
    x_fwd: float | None = None
    unlocated_reason: str | None = None
    quality: float = 1.0  # frame quality factor for evidence selection
    image_size: tuple[int, int] = (0, 0)
    ce: float | None = None  # coarse, association-only ground point (relaxed projector limits); never output
    cn: float | None = None
    ccov: np.ndarray | None = None

    def g(self):
        """(e, n, cov, coarse) for gating: precise position if any, else the coarse association-only one."""
        if self.e is not None:
            return self.e, self.n, self.cov, False
        if self.ce is not None:
            return self.ce, self.cn, self.ccov, True
        return None

    @property
    def located(self) -> bool:
        return self.e is not None

    @property
    def group(self) -> str:
        return class_group(self.label)

    def rel_cov(self) -> np.ndarray:
        c = self.g()[2] - np.eye(2) * (self.pose_var or 0.0)
        w, V = np.linalg.eigh(c)
        return V @ np.diag(np.maximum(w, 1e-4)) @ V.T


@dataclass
class Track:
    tid: int
    group: str
    members: list[TDet] = field(default_factory=list)
    dups: list[TDet] = field(default_factory=list)
    state: str = "tentative"  # tentative | confirmed | lost | finished
    end: str | None = None
    misses: int = 0
    expected: int = 0
    reids: int = 0
    longest_gap_s: float = 0.0
    cannot: set[int] = field(default_factory=set)
    info: np.ndarray | None = None
    info_vec: np.ndarray | None = None
    min_pose_var: float = np.inf
    merged_fragments: int = 0
    candidates: list[str] = field(default_factory=list)

    @property
    def last(self) -> TDet:
        return self.members[-1]

    @property
    def first(self) -> TDet:
        return self.members[0]

    @property
    def located(self) -> bool:
        return self.info is not None

    @property
    def last_located(self) -> TDet | None:
        return next((m for m in reversed(self.members) if m.located), None)

    @property
    def last_gated(self) -> TDet | None:
        return next((m for m in reversed(self.members) if m.g() is not None), None)

    @property
    def first_located(self) -> TDet | None:
        return next((m for m in self.members if m.located), None)

    def position(self) -> np.ndarray:
        return np.linalg.solve(self.info, self.info_vec)

    def fused_cov(self) -> np.ndarray:
        cov = np.linalg.inv(self.info)
        floor = self.min_pose_var if np.isfinite(self.min_pose_var) else 0.0
        w, V = np.linalg.eigh(cov)
        return V @ np.diag(np.maximum(w, floor)) @ V.T  # correlated GNSS error: no confidence from repetition

    def add(self, d: TDet) -> None:
        if self.members and d.t_ns and self.last.t_ns:
            self.longest_gap_s = max(self.longest_gap_s, (d.t_ns - self.last.t_ns) / 1e9)
        self.members.append(d)
        if d.located:
            W = np.linalg.inv(d.cov)
            x = np.array([d.e, d.n])
            self.info = W if self.info is None else self.info + W
            self.info_vec = W @ x if self.info_vec is None else self.info_vec + W @ x
            self.min_pose_var = min(self.min_pose_var, d.pose_var or np.inf)

    def absorb(self, other: Track) -> None:
        for m in other.members:
            self.add(m)
        self.members.sort(key=lambda m: (m.seq, m.det_id))
        self.dups += other.dups
        self.cannot |= other.cannot
        self.misses += other.misses
        self.expected += other.expected
        self.reids += other.reids + 1
        self.merged_fragments += 1 + other.merged_fragments
        gaps = [
            (b.t_ns - a.t_ns) / 1e9 for a, b in zip(self.members, self.members[1:], strict=False) if a.t_ns and b.t_ns
        ]
        self.longest_gap_s = max(gaps) if gaps else 0.0


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def containment(small, big) -> float:
    ix = max(0.0, min(small[2], big[2]) - max(small[0], big[0]))
    iy = max(0.0, min(small[3], big[3]) - max(small[1], big[1]))
    a = (small[2] - small[0]) * (small[3] - small[1])
    return ix * iy / a if a > 0 else 0.0


def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


class View:
    """Projects a world point (local UTM) into a sampled frame: returns (u, v, x_forward) or None (no pose /
    behind the camera). Implemented by the pipeline (PoseTrack + GroundProjector) and the simulation."""

    size: tuple[int, int] = (0, 0)

    def project(self, e: float, n: float, seq: int):  # pragma: no cover - interface
        raise NotImplementedError


class Tracker:
    def __init__(self, params: TrackParams = TrackParams(), view: View | None = None):
        self.p = params
        self.view = view
        self.tracks: list[Track] = []
        self.log: list[dict] = []
        self._next = 0
        self._stationary: dict[int, bool] = {}

    # ------------------------------------------------------------------ helpers
    def _new(self, d: TDet, decision: str, reason: str) -> Track:
        t = Track(self._next, d.group)
        self._next += 1
        t.add(d)
        t.expected = 1 if d.located else 0
        self.tracks.append(t)
        self._log(d, decision, t, reason=reason)
        return t

    def _log(self, d: TDet, decision: str, t: Track | None, **kw) -> None:
        self.log.append(
            {
                "seq": d.seq,
                "det_id": d.det_id,
                "label": d.label,
                "score": round(d.score, 4),
                "decision": decision,
                "track": None if t is None else t.tid,
            }
            | kw
        )

    def _predict_box(self, t: Track, seq: int):
        """Box of a static track predicted in frame seq from its ground position and that frame's pose."""
        if not (self.p.use_pose_prediction and self.view is not None):
            return None
        ref = t.last_located if t.located else t.last_gated
        if ref is None:
            return None
        mu = t.position() if t.located else np.array(ref.g()[:2])
        pr = self.view.project(float(mu[0]), float(mu[1]), seq)
        pr0 = self.view.project(float(mu[0]), float(mu[1]), ref.seq)
        if pr is None or pr0 is None or pr[2] <= 0.5 or pr0[2] <= 0.5:
            return None
        u, v, x = pr
        s = pr0[2] / x
        b = ref.box
        w, h = (b[2] - b[0]) * s, (b[3] - b[1]) * s
        if ref.label in UPRIGHT:
            return (u - w / 2, v - h, u + w / 2, v)
        return (u - w / 2, v - h / 2, u + w / 2, v + h / 2)

    def _pair_cost(self, t: Track, d: TDet, seq: int) -> tuple[float, dict]:
        p = self.p
        if t.group != d.group:
            return BIG, {}
        pen = 0.0 if t.last.label == d.label else p.class_switch_penalty
        info = {"class_penalty": pen}
        last = t.last_gated
        dg = d.g()
        if p.use_spatial and last is not None and dg is not None:
            lg = last.g()
            coarse = dg[3] or lg[3]
            dt = abs((d.t_ns or 0) - (last.t_ns or 0)) / 1e9
            if p.relative_gating or coarse or not t.located:
                drift = min(np.sqrt(max(last.pose_var or 0.0, d.pose_var or 0.0)), p.drift0_m + p.drift_rate_mps * dt)
                S = d.rel_cov() + last.rel_cov() + np.eye(2) * drift**2
                r = np.array([dg[0] - lg[0], dg[1] - lg[1]])
            else:
                S = dg[2] + t.fused_cov()
                r = np.array([dg[0], dg[1]]) - t.position()
            d2 = float(r @ np.linalg.solve(S, r))
            cap = max(p.min_cap_m, 3.0 * float(np.sqrt(np.linalg.eigvalsh(S).max())))
            dist = float(np.hypot(*r))
            info |= {"d2": round(d2, 3), "dist_m": round(dist, 3)}
            if d2 > p.chi2_gate or dist > cap:
                return BIG, info
            pb = self._predict_box(t, seq) if dist > p.veto_min_dist_m else None
            if pb is not None:  # weak (long) ground match: require image consistency as well
                w, h = pb[2] - pb[0], pb[3] - pb[1]
                grown = (pb[0] - w / 2, pb[1] - h / 2, pb[2] + w / 2, pb[3] + h / 2)
                o = iou(grown, d.box)
                info |= {"iou_predicted_grown": round(o, 3)}
                if o <= 0.0:
                    return BIG, info | {"veto": "pose-predicted box (grown 50 %) does not overlap the detection"}
            basis = "ground_coarse" if coarse else ("ground_relative" if p.relative_gating else "ground_absolute")
            return d2 / p.chi2_gate + pen + (0.1 if coarse else 0.0), info | {"basis": basis}
        pb = self._predict_box(t, seq)
        if pb is not None:
            o = iou(pb, d.box)
            info |= {"iou_predicted": round(o, 3)}
            if o >= p.iou_gate_predicted:
                return (1 - o) + 0.2 + pen, info | {"basis": "pose_predicted_box"}
            return BIG, info
        if seq - t.last.seq == 1:
            o = iou(t.last.box, d.box)
            info |= {"iou_consecutive": round(o, 3)}
            if o >= p.iou_gate_consecutive:
                return (1 - o) + 0.3 + pen, info | {"basis": "consecutive_frame_iou"}
        elif self._static_since(t.last.seq, seq):
            o = iou(t.last.box, d.box)
            info |= {"iou_static_camera": round(o, 3)}
            if o >= p.iou_gate_consecutive:
                return (1 - o) + 0.3 + pen, info | {"basis": "static_camera_iou"}
        return BIG, info

    def _static_since(self, a: int, b: int) -> bool:
        """True if the camera did not move between sampled frames a and b (all frames in (a, b] stationary)."""
        return b - a >= 1 and all(self._stationary.get(k, False) for k in range(a + 1, b + 1))

    def _suppress(self, dets: list[TDet]) -> tuple[list[TDet], list[tuple[TDet, TDet]]]:
        """Same-frame duplicate boxes (same class group): keep the higher score as primary."""
        order = sorted(dets, key=lambda d: -d.score)
        prim, dups = [], []
        for d in order:
            hit = None
            for q in prim:
                if q.group != d.group:
                    continue
                ratio = _area(d.box) / max(_area(q.box), 1e-9)
                close = (
                    d.located
                    and q.located
                    and np.hypot(d.e - q.e, d.n - q.n) <= self.p.dup_ground_m
                    and iou(d.box, q.box) >= 0.2
                )
                if (
                    iou(d.box, q.box) >= self.p.dup_iou
                    or (containment(d.box, q.box) >= self.p.dup_containment and ratio >= self.p.dup_area_ratio)
                    or close
                ):
                    hit = q
                    break
            if hit is None:
                prim.append(d)
            else:
                dups.append((d, hit))
        return prim, dups

    # ------------------------------------------------------------------ main step
    def step(self, seq: int, t_ns: int | None, dets: list[TDet], stationary: bool = False) -> None:
        """Process one sampled frame (in survey order). ``stationary``: the vehicle did not move since the
        previous sampled frame (M04 speed ~0): image boxes of static objects stay put."""
        self._stationary[seq] = stationary
        prim, dups = self._suppress(dets)
        active = [t for t in self.tracks if t.state != "finished"]
        matched: dict[int, Track] = {}
        used: set[int] = set()
        high = [d for d in prim if d.score >= self.p.high_score]
        low = [d for d in prim if d.score < self.p.high_score]
        for stage, ds, pool in (
            ("high", high, active),
            ("low", low, active),
        ):
            pool = [t for t in pool if t.tid not in used]
            if not ds or not pool:
                continue
            C = np.full((len(pool), len(ds)), BIG)
            infos = {}
            for i, t in enumerate(pool):
                for j, d in enumerate(ds):
                    C[i, j], infos[(i, j)] = self._pair_cost(t, d, seq)
            rows, cols = linear_sum_assignment(C)
            for i, j in zip(rows, cols, strict=True):
                if C[i, j] >= BIG:
                    continue
                t, d = pool[i], ds[j]
                alts = sorted(c for c in C[:, j] if c < BIG)
                second = alts[1] if len(alts) > 1 else None
                gap = seq - t.last.seq
                was_lost = t.state == "lost"
                t.add(d)
                t.expected += 1 if d.located else 0
                if was_lost:
                    t.reids += 1
                t.state = "confirmed" if len({m.seq for m in t.members}) >= 2 else t.state
                used.add(t.tid)
                matched[id(d)] = t
                dec = "reidentified" if was_lost else ("matched_low_score" if stage == "low" else "matched")
                self._log(
                    d,
                    dec,
                    t,
                    cost=round(float(C[i, j]), 4),
                    second_best_cost=None if second is None else round(float(second), 4),
                    frame_gap=gap,
                    reason=f"{infos[(i, j)].get('basis', '?')} gate passed; Hungarian assignment",
                    **{k: v for k, v in infos[(i, j)].items() if k != "basis"},
                )
        for d in high + low:
            if id(d) not in matched:
                t = self._new(
                    d,
                    "new_track" if d.score >= self.p.high_score else "new_track_low_score",
                    "no compatible track within the gates",
                )
                matched[id(d)] = t
                used.add(t.tid)
        for d, q in dups:
            t = matched[id(q)]
            t.dups.append(d)
            self._log(
                d,
                "duplicate_in_frame",
                t,
                duplicate_of=q.det_id,
                iou=round(iou(d.box, q.box), 3),
                reason="same-frame duplicate box of a member detection",
            )
        upd = [matched[id(d)] for d in prim]
        for a in upd:
            for b in upd:
                if a.tid != b.tid:
                    a.cannot.add(b.tid)
        # lifecycle of tracks not updated in this frame
        for t in active:
            if t.tid in used:
                continue
            if t.located and self.view is not None:
                mu = t.position()
                pr = self.view.project(float(mu[0]), float(mu[1]), seq)
                if pr is not None:
                    u, v, x = pr
                    W, H = self.view.size
                    if x < self.p.exit_x_m or v > H:
                        t.state, t.end = "finished", "exited_view"
                        continue
                    if 0 <= u < W and 0 <= v < H and x <= self.p.max_view_range_m:
                        t.expected += 1
                        t.misses += 1
                        t.state = "lost"
            elif not t.located:
                t.state = "lost" if t.state == "confirmed" else t.state
            if (
                t_ns is not None
                and t.last.t_ns is not None
                and (t_ns - t.last.t_ns) / 1e9 > self.p.max_lost_s
                and not self._static_since(t.last.seq, seq)  # a static camera cannot lose a static object
            ):
                t.state, t.end = "finished", "lost"

    def finish(self) -> list[Track]:
        for t in self.tracks:
            if t.state != "finished":
                t.state, t.end = "finished", "survey_end"
        return self.tracks
