"""Multi-frame object position (GLS with correlated GNSS / heading errors), baselines, and spatial duplicates (M10).

GLS: observations z_i (per-frame offset-corrected ground points of one object) with
    cov(z_i, z_j) = delta_ij C_i  +  rho_p(dt) s_pi s_pj I  +  rho_h(dt) J_hi J_hj^T s_hi s_hj
rho(dt) = exp(-|dt| / tau): GNSS position and heading errors drift slowly, so repeated views of an object do NOT
average them away; the posterior covariance (H^T S^-1 H)^-1 reflects that. Outliers (standardised residual
chi-square(2) > 13.8) are removed one at a time while >= 2 observations remain.

Baselines for evaluation: ``phone_tag`` (phone GNSS position at the first detection - what basic tagging does),
``phone_tag_mean``, ``offset_single`` (best single offset observation), ``offset_ivw_floor`` (the fusion
prototype: independent inverse-variance weighting floored at the pose variance).

Spatial duplicates: two objects are MERGED only when they were never observed in the same frame, have the same
class, are statistically compatible (relative covariance: shared GNSS error cancels for nearby times, adds up
between passes) and no other object of the class lies within max(1.5 m, 2 sigma) of either; clearly separated pairs are KEPT SEPARATE; the rest are
UNDECIDED (flagged for engineer review, never silently merged).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .geometry import GeoObs

CHI2_2_999 = 13.8155


@dataclass(frozen=True)
class FuseParams:
    tau_pos_s: float = 30.0
    tau_heading_s: float = 30.0
    outlier_d2: float = CHI2_2_999


@dataclass
class Fused:
    x: np.ndarray
    P: np.ndarray
    used: list[GeoObs]
    rejected: list[tuple[GeoObs, str]] = field(default_factory=list)


def _sigma(obs: list[GeoObs], p: FuseParams) -> np.ndarray:
    n = len(obs)
    S = np.zeros((2 * n, 2 * n))
    t = np.array([o.t_ns for o in obs]) / 1e9
    for i, a in enumerate(obs):
        for j, b in enumerate(obs):
            dt = abs(t[i] - t[j])
            blk = np.exp(-dt / p.tau_pos_s) * a.sigma_pos * b.sigma_pos * np.eye(2)
            blk = (
                blk
                + np.exp(-dt / p.tau_heading_s) * np.outer(a.j_heading, b.j_heading) * a.sigma_heading * b.sigma_heading
            )
            if i == j:
                blk = blk + a.cov_indep
            S[2 * i : 2 * i + 2, 2 * j : 2 * j + 2] = blk
    return S


def gls(obs: list[GeoObs], p: FuseParams = FuseParams()) -> Fused | None:
    obs = [o for o in obs if o.status == "resolved"]
    if not obs:
        return None
    used = list(obs)
    rejected: list[tuple[GeoObs, str]] = []
    while True:
        n = len(used)
        z = np.concatenate([[o.e, o.n] for o in used])
        S = _sigma(used, p) + np.eye(2 * n) * 1e-9
        H = np.tile(np.eye(2), (n, 1))
        Si = np.linalg.inv(S)
        P = np.linalg.inv(H.T @ Si @ H)
        x = P @ H.T @ Si @ z
        if n <= 2:
            break
        d2 = []
        for i, o in enumerate(used):
            r = np.array([o.e, o.n]) - x
            Ci = S[2 * i : 2 * i + 2, 2 * i : 2 * i + 2] - P
            w, V = np.linalg.eigh(Ci)
            Ci = V @ np.diag(np.maximum(w, 1e-6)) @ V.T
            d2.append(float(r @ np.linalg.solve(Ci, r)))
        k = int(np.argmax(d2))
        if d2[k] <= p.outlier_d2:
            break
        rejected.append((used.pop(k), f"outlier: standardised residual chi2 {d2[k]:.1f} > {p.outlier_d2:.1f}"))
    return Fused(x, P, used, rejected)


def baselines(obs: list[GeoObs]) -> dict[str, np.ndarray | None]:
    res = [o for o in obs if o.status == "resolved"]
    phone = [o for o in sorted(obs, key=lambda o: o.t_ns) if o.phone_e is not None]
    out: dict[str, np.ndarray | None] = {
        "phone_tag": np.array([phone[0].phone_e, phone[0].phone_n]) if phone else None,
        "phone_tag_mean": np.mean([[o.phone_e, o.phone_n] for o in phone], axis=0) if phone else None,
        "offset_single": None,
        "offset_ivw_floor": None,
    }
    if res:
        best = min(res, key=lambda o: np.trace(o.cov_total()))
        out["offset_single"] = np.array([best.e, best.n])
        W = sum(np.linalg.inv(o.cov_total()) for o in res)
        out["offset_ivw_floor"] = np.linalg.solve(
            W, sum(np.linalg.inv(o.cov_total()) @ np.array([o.e, o.n]) for o in res)
        )
    return out


def ellipse(P: np.ndarray) -> tuple[float, float, float, float]:
    """(semi-major 1-sigma, semi-minor, orientation deg from north, 95 % radius)."""
    w, V = np.linalg.eigh(P)
    a, b = float(np.sqrt(max(w[1], 0))), float(np.sqrt(max(w[0], 0)))
    ve, vn = V[:, 1]
    ang = float(np.degrees(np.arctan2(ve, vn)) % 180)
    # radius containing 95 % of a 2-D Gaussian: numerical on the eigenvalues
    rng = np.random.default_rng(0)
    s = rng.standard_normal((20000, 2)) * np.array([b, a])
    r95 = float(np.percentile(np.hypot(s[:, 0], s[:, 1]), 95))
    return a, b, ang, r95


@dataclass(frozen=True)
class DupParams:
    merge_d2: float = 4.0
    separate_d2: float = CHI2_2_999
    separate_dist_m: float = 5.0
    isolation_m: float = 1.5
    scan_radius_m: float = 3.0
    tau_pos_s: float = 30.0


@dataclass
class Obj:
    key: str  # M09 object_track_id
    group: str
    label: str
    frames: set
    t0: int
    t1: int
    fused: Fused | None
    obs: list[GeoObs]

    @property
    def sigma_pos(self) -> float:
        return float(np.mean([o.sigma_pos for o in self.fused.used])) if self.fused else 0.0


def assess_pair(a: Obj, b: Obj, others: list[Obj], p: DupParams) -> tuple[str, dict, list[str]]:
    info: dict = {"co_observed": bool(a.frames & b.frames)}
    if info["co_observed"]:
        return "kept_separate", info, ["both tracks detected in the same frame: two distinct objects"]
    if a.group != b.group:
        return "kept_separate", info, [f"different class groups ({a.label}, {b.label})"]
    if a.fused is None or b.fused is None:
        return "undecided", info, ["at least one track has no resolved position"]
    gap = max(0.0, (max(a.t0, b.t0) - min(a.t1, b.t1)) / 1e9)
    rho = np.exp(-gap / p.tau_pos_s)
    S = a.fused.P + b.fused.P - 2 * rho * a.sigma_pos * b.sigma_pos * np.eye(2)
    w, V = np.linalg.eigh(S)
    S = V @ np.diag(np.maximum(w, 0.01)) @ V.T
    r = b.fused.x - a.fused.x
    d2 = float(r @ np.linalg.solve(S, r))
    dist = float(np.hypot(*r))
    info |= {"mahalanobis_d2": round(d2, 3), "distance_m": round(dist, 3), "time_gap_s": round(gap, 2)}
    smax = float(np.sqrt(np.linalg.eigvalsh(S).max()))
    if d2 >= p.separate_d2 or dist > max(p.separate_dist_m, 4.0 * smax):
        return (
            "kept_separate",
            info,
            [f"positions differ: d2 {d2:.1f}, {dist:.2f} m (relative covariance, gap {gap:.0f} s)"],
        )
    iso = max(p.isolation_m, 2.0 * smax)
    near = [
        o for o in others
        if o.key not in (a.key, b.key) and o.group == a.group and o.fused is not None
        and min(np.hypot(*(o.fused.x - a.fused.x)), np.hypot(*(o.fused.x - b.fused.x))) <= iso
    ]  # fmt: skip
    if a.label == b.label and d2 <= p.merge_d2 and not near:
        return (
            "merged",
            info,
            [
                f"same class, never co-observed, d2 {d2:.2f} <= {p.merge_d2} ({dist:.2f} m), "
                f"no other {a.group} within {iso:.1f} m"
            ],
        )
    why = []
    if a.label != b.label:
        why.append(f"class differs ({a.label} vs {b.label})")
    if near:
        why.append(f"{len(near)} other {a.group} object(s) within {iso:.1f} m: ambiguous")
    if d2 > p.merge_d2:
        why.append(f"not close enough to merge (d2 {d2:.1f}, {dist:.2f} m) nor clearly separate")
    return "undecided", info, why or ["inconclusive"]
