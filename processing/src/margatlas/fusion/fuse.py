"""Cross-frame association and evidence fusion (per class, in the local metric frame).

A detection joins the existing cluster of the same class whose fused position is statistically compatible
(Mahalanobis distance^2 < gate on the sum of covariances) AND within max_dist_m; otherwise it starts a new cluster.
Clusters fuse positions by inverse-variance weighting. Because successive detections share correlated pose errors
(GNSS bias, heading), the fused covariance is floored at the smallest member pose variance (no false confidence from
repetition). Detections without a position are grouped with same-class detections in adjacent frames (temporal
track only, position stays null).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

CHI2_2DOF_99 = 9.2103


@dataclass
class Det:
    det_id: str
    label: str
    t_ns: int | None
    score: float
    e: float | None
    n: float | None
    cov: np.ndarray | None
    pose_var: float | None  # sigma_pos^2 of the pose used
    frame_key: tuple  # (segment_id, frame_index)


@dataclass
class Cluster:
    label: str
    members: list[Det] = field(default_factory=list)
    info: np.ndarray | None = None  # sum of inverse covariances
    info_vec: np.ndarray | None = None
    min_pose_var: float = np.inf

    @property
    def located(self) -> bool:
        return self.info is not None

    def add(self, d: Det) -> None:
        self.members.append(d)
        if d.e is not None:
            W = np.linalg.inv(d.cov)
            x = np.array([d.e, d.n])
            self.info = W if self.info is None else self.info + W
            self.info_vec = W @ x if self.info_vec is None else self.info_vec + W @ x
            self.min_pose_var = min(self.min_pose_var, d.pose_var or np.inf)


def fused_cov(c: Cluster) -> np.ndarray:
    cov = np.linalg.inv(c.info)
    floor = c.min_pose_var if np.isfinite(c.min_pose_var) else 0.0
    w, V = np.linalg.eigh(cov)
    return V @ np.diag(np.maximum(w, floor)) @ V.T


def associate(
    dets: list[Det], *, gate: float = CHI2_2DOF_99, max_dist_m: float = 4.0, max_frame_gap_s: float = 2.5
) -> list[Cluster]:
    located = sorted([d for d in dets if d.e is not None], key=lambda d: d.t_ns or 0)
    clusters: list[Cluster] = []
    for d in located:
        best, best_d2 = None, gate
        x = np.array([d.e, d.n])
        for c in clusters:
            if c.label != d.label or not c.located:
                continue
            if any(m.frame_key == d.frame_key for m in c.members):
                continue  # one physical object is at most one detection per frame
            mu = np.linalg.solve(c.info, c.info_vec)
            S = fused_cov(c) + d.cov
            cap = max(
                max_dist_m, 3.0 * float(np.sqrt(np.linalg.eigvalsh(S).max()))
            )  # adaptive: far detections are less precise
            if np.hypot(*(x - mu)) > cap:
                continue
            r = x - mu
            d2 = float(r @ np.linalg.solve(S, r))
            if d2 < best_d2:
                best, best_d2 = c, d2
        if best is None:
            best = Cluster(d.label)
            clusters.append(best)
        best.add(d)
    # unlocated detections: chain same-class detections in adjacent frames
    loose = sorted([d for d in dets if d.e is None], key=lambda d: (d.label, d.t_ns or 0))
    for d in loose:
        prev = next(
            (
                c
                for c in reversed(clusters)
                if not c.located
                and c.label == d.label
                and c.members[-1].t_ns is not None
                and d.t_ns is not None
                and (d.t_ns - c.members[-1].t_ns) / 1e9 <= max_frame_gap_s
                and all(m.frame_key != d.frame_key for m in c.members)
            ),
            None,
        )
        if prev is None:
            prev = Cluster(d.label)
            clusters.append(prev)
        prev.add(d)
    return clusters
