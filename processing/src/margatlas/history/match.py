"""Conservative cross-survey matching of located records (defects, roadside assets, hazards).

For a pair (reference record a, later record b) of a compatible category:

    separation d  = geodesic-equivalent distance in the reference's local metric CRS
    sigma_c       = sqrt(sigma_a^2 + sigma_b^2 + registration_sigma^2)   (1-sigma per axis; missing sigma -> 5 m)
    z             = d / sigma_c          (2-D: z <= 2.4477 holds 95 % of true matches; gate z <= 3.5 ~ 99.8 %)

Pairs are assigned one-to-one (Hungarian, cost z) among gated candidates; engineer-rejected pairs are excluded.
Classification (every rule must hold; anything weaker drops a level):

* **confirmed**: an engineer confirmed the match, OR same class, z <= 2.4477, unambiguous, both records verified by
  an engineer and both have supporting evidence;
* **probable**: same class family, z <= 2.4477, unambiguous;
* **uncertain**: inside the gate but ambiguous (another candidate within 1.0 in z), 2.4477 < z <= 3.5, a different
  class of the same family beyond 95 %, or located by chainage only (no position).

Ambiguous means a competing candidate for either record with z less than ``AMBIGUITY_DZ`` worse than the chosen one.
Engineer-rejected records (false detections) are not matched.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from ..exports.collect import Item
from .align import RefLine, SurveyAlignment

Z95 = 2.4477
GATE_Z = 3.5
AMBIGUITY_DZ = 1.0
DEFAULT_SIGMA_M = 5.0
CHAINAGE_ONLY_SIGMA_M = 10.0


def family(layer: str, category: str) -> str:
    c = category.lower()
    if layer == "defects":
        return "crack" if "crack" in c else c
    if layer == "hazards":
        for k in (
            "pothole",
            "rough",
            "speed_breaker",
            "speed_bump",
            "narrow",
            "constriction",
            "edge",
            "water",
            "shoulder",
        ):
            if k in c:
                return {"speed_bump": "speed_breaker", "constriction": "narrow"}.get(k, k)
        return c
    return c  # assets: exact class only


@dataclass
class Match:
    layer: str
    reference_id: str
    record_id: str
    reference_category: str
    category: str
    match_class: str  # confirmed | probable | uncertain
    separation_m: float | None
    combined_sigma_m: float
    z: float
    reference_chainage_m: float | None
    chainage_difference_m: float | None
    reasons: list[str] = field(default_factory=list)
    engineer_decision: str | None = None

    def to_json(self) -> dict:
        return asdict(self)


def _sigma(it: Item) -> tuple[float, bool]:
    return (it.position_sigma_m, True) if it.position_sigma_m else (DEFAULT_SIGMA_M, False)


def match_layer(
    layer: str,
    ref: list[Item],
    new: list[Item],
    line: RefLine,
    al: SurveyAlignment,
    decisions: dict[tuple[str, str | None], str] | None = None,
    gated: set[str] | None = None,
) -> list[Match]:
    """decisions: {(reference_record_id, record_id): 'match_confirm' | 'match_reject'} (latest engineer decision).
    gated: if given, receives the ids of every record that had at least one candidate inside the gate (records left
    without a match despite a candidate are ambiguous, not new / missing)."""
    decisions = decisions or {}
    if al.status == "not_comparable":
        return []
    reg = al.registration_sigma_m or 0.0
    A = [a for a in ref if a.review_status != "rejected"]
    B = [b for b in new if b.review_status != "rejected"]
    if not A or not B:
        return []
    axy = [line.xy(a.lon, a.lat) if a.lon is not None else None for a in A]
    bxy = [line.xy(b.lon, b.lat) if b.lon is not None else None for b in B]
    a_ch = [line.project_xy(*p)[0] if p else a.chainage_m for a, p in zip(A, axy, strict=True)]
    b_ch = [line.project_xy(*p)[0] if p else al.to_reference(b.chainage_m) for b, p in zip(B, bxy, strict=True)]
    Z = np.full((len(A), len(B)), np.inf)
    info: dict[tuple[int, int], tuple[float | None, float, bool]] = {}
    zr: dict[tuple[int, int], float] = {}  # measured z of every candidate pair
    for i, a in enumerate(A):
        fa = family(layer, a.category)
        sa, ka = _sigma(a)
        for j, b in enumerate(B):
            if family(layer, b.category) != fa:
                continue
            if decisions.get((a.id, b.id)) == "match_reject":
                continue
            sb, kb = _sigma(b)
            if axy[i] is not None and bxy[j] is not None:
                d = math.dist(axy[i], bxy[j])
                sc = math.sqrt(sa**2 + sb**2 + reg**2)
                info[(i, j)] = (d, sc, ka and kb)
            elif a_ch[i] is not None and b_ch[j] is not None:
                d = abs(a_ch[i] - b_ch[j])
                sc = math.sqrt(2 * CHAINAGE_ONLY_SIGMA_M**2 + (al.chainage_map_rms_m or 0) ** 2)
                info[(i, j)] = (None, sc, False)
            else:
                continue
            z = d / sc
            zr[(i, j)] = z
            if decisions.get((a.id, b.id)) == "match_confirm":
                Z[i, j] = 0.0  # an engineer-confirmed pair takes priority in the assignment
            elif z <= GATE_Z:
                Z[i, j] = z
    finite = np.isfinite(Z)
    if gated is not None:
        gated.update(A[i].id for i in range(len(A)) if finite[i].any())
        gated.update(B[j].id for j in range(len(B)) if finite[:, j].any())
    if not finite.any():
        return []
    C = np.where(finite, Z, 1e6)
    rows, cols = linear_sum_assignment(C)
    out = []
    for i, j in zip(rows, cols, strict=True):
        if not finite[i, j]:
            continue
        a, b = A[i], B[j]
        z = float(zr[(i, j)])
        d, sc, both_sigma = info[(i, j)]
        dec = decisions.get((a.id, b.id))
        others = [Z[i, k] for k in range(len(B)) if k != j and finite[i, k]] + [
            Z[k, j] for k in range(len(A)) if k != i and finite[k, j]
        ]
        ambiguous = any(o - float(Z[i, j]) < AMBIGUITY_DZ for o in others)
        same_class = a.category == b.category
        verified = a.verification == "engineer_verified" and b.verification == "engineer_verified"
        evidence = bool(a.evidence) and bool(b.evidence)
        reasons = [
            f"separation {d:.2f} m" if d is not None else "located by chainage only (no position)",
            f"combined 1-sigma {sc:.2f} m (z = {z:.2f})",
        ]
        if dec == "match_confirm":
            cls = "confirmed"
            reasons.append("match confirmed by an engineer")
        elif d is None:
            cls = "uncertain"
        elif z <= Z95 and not ambiguous and same_class and verified and evidence:
            cls = "confirmed"
            reasons.append("same class, within the 95 % region, unambiguous, both engineer-verified with evidence")
        elif z <= Z95 and not ambiguous:
            cls = "probable"
            if not same_class:
                reasons.append(f"class differs within the family ({a.category} / {b.category})")
            if not verified:
                reasons.append("not both records verified by an engineer")
            if not evidence:
                reasons.append("supporting evidence missing for one record")
        else:
            cls = "uncertain"
            if ambiguous:
                reasons.append("another candidate is almost as close")
            if z > Z95:
                reasons.append("outside the 95 % region")
        if not both_sigma and d is not None:
            reasons.append(f"a position uncertainty was missing; {DEFAULT_SIGMA_M} m assumed")
        out.append(
            Match(
                layer=layer,
                reference_id=a.id,
                record_id=b.id,
                reference_category=a.category,
                category=b.category,
                match_class=cls,
                separation_m=round(d, 3) if d is not None else None,
                combined_sigma_m=round(sc, 3),
                z=round(z, 3),
                reference_chainage_m=round(a_ch[i], 2) if a_ch[i] is not None else None,
                chainage_difference_m=round(b_ch[j] - a_ch[i], 2)
                if a_ch[i] is not None and b_ch[j] is not None
                else None,
                reasons=reasons,
                engineer_decision=dec,
            )
        )
    return out
