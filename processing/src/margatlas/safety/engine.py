"""M25 road-safety and maintenance intelligence for two-wheeler riders and pedestrians (pure functions, no I/O).

Inputs are the records MARGATLAS already holds: M13 assessments, M12 hazards, M24 verification, M17 history and the
context layer (schools, bus stops, crossings, where data exists). Outputs are **infrastructure hazard indicators**:
explainable screening priorities and inspection recommendations, every one pending engineer approval. They are not an
official road-safety rating (e.g. iRAP star ratings), not a pavement index (PCI, IRI) and not a crash probability.

Rules that cannot be configured away:
* observed evidence only: a category without a validated evidence source is reported **not assessed**, never absent;
* a record rejected by an engineer is excluded; an engineer's confirmation is a separate, named factor;
* history is descriptive: new / persistent / possibly persistent / potentially resolved, with the match class; never a
  deterioration forecast;
* the score is the exact sum of named contributions (explainable), with configurable weights;
* a candidate felt by the IMU but not seen by the camera (M24 ``vibration_only_unconfirmed``, or an unverified
  ``*_imu`` type) keeps only ``unconfirmed_vibration_weight`` of its category and severity weight, as a named negative
  ``unconfirmed_evidence`` factor, until an engineer confirms it (audit finding F4).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from pyproj import Geod

from ..contracts.common import _b32

GEOD = Geod(ellps="WGS84")
DISCLAIMER = (
    "Infrastructure hazard indicators for inspection screening, from survey records with stated uncertainty. Not an "
    "official road-safety rating (e.g. iRAP), not a pavement condition index (PCI / IRI), not a crash probability and "
    "not an approved repair: a qualified engineer decides."
)

# category -> (label, how it is evidenced in MARGATLAS, two-wheeler relevance, pedestrian relevance, recommendation)
CATEGORIES: dict[str, dict] = {
    "potholes_cracks": {"label": "Potholes and cracks", "two_wheeler": True, "pedestrian": False,
                        "recommendation": "surface_repair_inspection",
                        "types": {"pothole", "pothole_candidate_imu", "longitudinal_crack", "transverse_crack",
                                  "alligator_crack"}},
    "edge_failure": {"label": "Edge failures", "two_wheeler": True, "pedestrian": True,
                     "recommendation": "shoulder_restoration_inspection", "types": {"edge_failure_candidate",
                                                                                    "road_edge_failure"}},
    "narrow_carriageway": {"label": "Narrow carriageways", "two_wheeler": True, "pedestrian": True,
                           "recommendation": "carriageway_width_verification",
                           "types": {"narrow_road_section", "local_road_constriction", "width_restriction"}},
    "damaged_shoulder": {"label": "Damaged shoulders", "two_wheeler": True, "pedestrian": True,
                         "recommendation": "shoulder_restoration_inspection",
                         "types": {"shoulder_drop", "shoulder_deficiency"}},
    "poor_surface": {"label": "Poor surface condition", "two_wheeler": True, "pedestrian": False,
                     "recommendation": "surface_repair_inspection", "types": {"rough_surface",
                                                                              "rough_surface_segment"}},
}  # fmt: skip
NOT_ASSESSED = {
    "waterlogging": "no validated waterlogging detector or sensor in MARGATLAS",
    "roadside_drainage": "no validated drainage detector; drainage concerns are not inferred",
    "road_signs": "no validated sign class in M07 (no labelled asset data); missing signs are never inferred from "
    "non-detection",
    "obstructed_pedestrian_infrastructure": "no validated footpath / obstruction class in M07; absence never inferred",
}
RECOMMENDATION_CATEGORIES = (
    "surface_repair_inspection",
    "shoulder_restoration_inspection",
    "drainage_inspection",
    "signage_inspection",
    "pedestrian_infrastructure_review",
    "carriageway_width_verification",
    "speed_management_engineering_review",
)
VRU_CONTEXT = ("school", "bus_stop", "crossing")


class PriorityConfig(BaseModel):
    """Weights of the screening score (JSON file; the defaults are design choices, not calibrated on crash data)."""

    model_config = ConfigDict(extra="forbid")
    version: str = "1.1.0"
    category: dict[str, float] = Field(default_factory=lambda: {"potholes_cracks": 20, "edge_failure": 18,
                                                                "narrow_carriageway": 14, "damaged_shoulder": 16,
                                                                "poor_surface": 10})  # fmt: skip
    severity: dict[str, float] = Field(default_factory=lambda: {"high": 20, "moderate": 12, "low": 4, "unknown": 0})
    reliable_dimensions: float = Field(6, ge=0, description="a dimension is measured with uncertainty")
    concentration_per_neighbour: float = Field(3, ge=0)
    concentration_cap: float = Field(12, ge=0)
    concentration_window_m: float = Field(50, gt=0, description="along-road window for neighbouring hazards")
    vru_context: dict[str, float] = Field(default_factory=lambda: {"school": 14, "bus_stop": 10, "crossing": 12})
    vru_context_radius_m: float = Field(100, gt=0)
    two_wheeler_exposure: float = Field(6, ge=0, description="category relevant to two-wheeler riders")
    pedestrian_exposure: float = Field(4, ge=0, description="category relevant to pedestrians")
    history: dict[str, float] = Field(default_factory=lambda: {"persistent": 8, "possibly_persistent": 3, "new": 4,
                                                               "first_observed": 0, "not_compared": 0})  # fmt: skip
    measurement_reliability: dict[str, float] = Field(default_factory=lambda: {
        "supported": 8, "insufficient": 2, "conflicting": 2, "vibration_only_unconfirmed": 1, "not_verified": 0})  # fmt: skip
    engineer_confirmed: float = Field(10, ge=0)
    unconfirmed_vibration_weight: float = Field(0.5, ge=0, le=1, description="share of the category and severity "
                                                "weight kept by a vibration-only candidate until an engineer "
                                                "confirms it (1 = no discount)")  # fmt: skip
    levels: dict[str, float] = Field(default_factory=lambda: {"P1": 70, "P2": 50, "P3": 30},
                                     description="minimum score per level; below P3 is P4")  # fmt: skip
    speed_review_min_hazards: int = Field(3, ge=2, description="hazards near one VRU place to suggest a speed review")

    @classmethod
    def load(cls, path: Path | None) -> PriorityConfig:
        return cls() if path is None else cls.model_validate_json(Path(path).read_text())

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:16]


@dataclass
class Inputs:
    survey_id: str
    data_status: str
    assessments: list[dict]  # M13 HazardAssessment records (with the DB row id as "id" when from the database)
    hazards: dict[str, dict] = field(default_factory=dict)  # hazard id -> HazardRecord-like dict (lon/lat, sigma)
    verification: dict[str, dict] = field(default_factory=dict)  # hazard id -> M24 VerificationRecord
    engineer: dict[str, str] = field(default_factory=dict)  # record id -> latest engineer status
    context: list[dict] = field(default_factory=list)  # {id, kind, name, lon, lat, source, licence, data_status}
    history: dict[str, dict] = field(default_factory=dict)  # hazard id -> {"status", "match_class", "reference_id"}
    history_available: bool = False
    resolved: list[dict] = field(default_factory=list)  # earlier-survey hazards not recurring (potentially resolved)


def category_of(hazard_type: str | None, category: str | None) -> str | None:
    for k, c in CATEGORIES.items():
        if hazard_type in c["types"] or category in c["types"] or category == k:
            return k
    if category in ("shoulder_deficiency",):
        return "damaged_shoulder"
    if category in ("road_edge_failure",):
        return "edge_failure"
    return None


HIST = {"recurring": "persistent", "possibly_recurring": "possibly_persistent", "new_location": "new",
        "first_observed_no_prior_coverage": "first_observed", "ambiguous_no_unique_match": "possibly_persistent"}  # fmt: skip


def _pos(a: dict, h: dict | None):
    if h and h.get("lon") is not None:
        return h["lon"], h["lat"], h.get("position_sigma_m")
    p = (a.get("position") or {}).get("coordinates")
    return (p[0], p[1], None) if p else None


def assess(x: Inputs, cfg: PriorityConfig) -> dict:
    items: list[dict] = []
    excluded: list[dict] = []
    for a in x.assessments:
        aid = a.get("id") or a["hazard_assessment_id"]
        hz = x.hazards.get(a.get("subject_id"))
        cat = category_of(a.get("hazard_type"), a.get("category"))
        eng = x.engineer.get(a.get("subject_id")) or x.engineer.get(aid) or "unreviewed"
        if eng == "rejected":
            excluded.append(
                {"assessment_id": aid, "hazard_id": a.get("subject_id"), "reason": "rejected by an engineer"}
            )
            continue
        if cat is None:
            excluded.append({"assessment_id": aid, "hazard_id": a.get("subject_id"),
                             "reason": f"hazard type {a.get('hazard_type')} has no M25 category"})  # fmt: skip
            continue
        c = CATEGORIES[cat]
        label = c["label"] + (" (vibration candidate, not visually confirmed)"
                              if str(a.get("hazard_type", "")).endswith("_imu") else "")  # fmt: skip
        f: list[dict] = []

        def add(name, value, why, ids=(), f=f):
            if value:
                f.append({"factor": name, "contribution": round(float(value), 2), "explanation": why,
                          "evidence_ids": [i for i in ids if i]})  # fmt: skip

        add("defect_category", cfg.category.get(cat, 0), f"category: {c['label']}", [a.get("subject_id")])
        sev = a.get("severity_level") or "unknown"
        add("severity", cfg.severity.get(sev, 0), f"M13 rule-based severity '{sev}' (screening, not verified)", [aid])
        ver = x.verification.get(a.get("subject_id"))
        meas = (ver or {}).get("measurement_uncertainty")
        if meas:
            add("reliable_dimensions", cfg.reliable_dimensions, "a dimension is measured with its uncertainty (M08/M24)",
                [ver.get("verification_id")])  # fmt: skip
        pos = _pos(a, hz)
        near_ctx = []
        if pos:
            for ct in x.context:
                if ct["kind"] not in VRU_CONTEXT:
                    continue
                _, _, d = GEOD.inv(pos[0], pos[1], ct["lon"], ct["lat"])
                if d <= cfg.vru_context_radius_m:
                    near_ctx.append(ct | {"distance_m": round(d, 1)})
        for kind in VRU_CONTEXT:
            near = [n for n in near_ctx if n["kind"] == kind]
            if near:
                n0 = min(near, key=lambda n: n["distance_m"])
                add(f"near_{kind}", cfg.vru_context.get(kind, 0), f"{kind.replace('_', ' ')} '{n0.get('name')}' "
                    f"{n0['distance_m']} m away (source: {n0.get('source')}, {n0.get('data_status')})", [n0.get("id")])  # fmt: skip
        if c["two_wheeler"]:
            add("two_wheeler_exposure", cfg.two_wheeler_exposure, "category relevant to two-wheeler riders (loss of "
                "control, wheel strike)")  # fmt: skip
        if c["pedestrian"]:
            add("pedestrian_exposure", cfg.pedestrian_exposure, "category relevant to pedestrians (walking space, "
                "edge)")  # fmt: skip
        hs = x.history.get(a.get("subject_id"))
        hstat = HIST.get((hs or {}).get("status"), "not_compared") if x.history_available else "not_compared"
        add("history", cfg.history.get(hstat, 0), f"history: {hstat.replace('_', ' ')}"
            + (f" (match {hs.get('match_class')} with {hs.get('reference_id')})" if hs and hs.get("match_class") else "")
            + "; descriptive, no forecast", [(hs or {}).get("reference_id")])  # fmt: skip
        vstat = (ver or {}).get("prediction_status", "not_verified")
        add("measurement_reliability", cfg.measurement_reliability.get(vstat, 0), f"M24 evidence verification: "
            f"{vstat.replace('_', ' ')}", [(ver or {}).get("verification_id")])  # fmt: skip
        engineer_ok = eng in ("confirmed", "corrected")
        if engineer_ok:
            add("engineer_verification", cfg.engineer_confirmed, f"engineer {eng} this record", [a.get("subject_id")])
        imu_only = vstat == "vibration_only_unconfirmed" or (
            ver is None and str(a.get("hazard_type", "")).endswith("_imu")
        )
        if imu_only and not engineer_ok:
            base = cfg.category.get(cat, 0) + cfg.severity.get(sev, 0)
            add("unconfirmed_evidence", -(1 - cfg.unconfirmed_vibration_weight) * base,
                f"vibration candidate, not visually confirmed: only {cfg.unconfirmed_vibration_weight:g} of the "
                "category and severity weight counts until an engineer confirms it",
                [(ver or {}).get("verification_id"), a.get("subject_id")])  # fmt: skip
        items.append({"assessment_id": aid, "hazard_id": a.get("subject_id"), "category": cat, "category_label": label, "hazard_type": a.get("hazard_type"), "chainage_m": a.get("chainage_m"),
                      "road_segment_id": a.get("road_segment_id"), "position": pos and [pos[0], pos[1]],
                      "position_sigma_m": pos and pos[2], "severity": sev, "factors": f,
                      "two_wheeler_relevant": c["two_wheeler"], "pedestrian_relevant": c["pedestrian"] or bool(near_ctx),
                      "near_context": near_ctx, "history": {"status": hstat, **({k: hs.get(k) for k in ("match_class",
                      "reference_id")} if hs else {})}, "verification": vstat, "engineer_status": eng,
                      "m13_priority": a.get("inspection_priority_level")})  # fmt: skip
    # concentration (along the road, same survey)
    for it in items:
        ch = it["chainage_m"]
        n = 0 if ch is None else sum(1 for o in items if o is not it and o["chainage_m"] is not None
                                     and abs(o["chainage_m"] - ch) <= cfg.concentration_window_m)  # fmt: skip
        if n:
            v = min(cfg.concentration_cap, n * cfg.concentration_per_neighbour)
            it["factors"].append({"factor": "concentration", "contribution": round(v, 2), "explanation":
                                  f"{n} other hazard(s) within {cfg.concentration_window_m:g} m along the road",
                                  "evidence_ids": [o["hazard_id"] for o in items if o is not it and o["chainage_m"]
                                                   is not None and abs(o["chainage_m"] - ch) <= cfg.concentration_window_m]})  # fmt: skip
        it["score"] = round(sum(x_["contribution"] for x_ in it["factors"]), 2)
        it["level"] = next(
            (lv for lv, th in sorted(cfg.levels.items(), key=lambda kv: -kv[1]) if it["score"] >= th), "P4"
        )
        it["id"] = "sip_" + _b32(
            hashlib.sha256(f"{x.survey_id}|{it['assessment_id']}|{cfg.digest()}".encode()).digest()
        )
    items.sort(key=lambda i: (-i["score"], i["assessment_id"]))
    recs = recommendations(items, x, cfg)
    return {
        "survey_id": x.survey_id,
        "data_status": x.data_status,
        "config_version": cfg.version,
        "config_digest": cfg.digest(),
        "disclaimer": DISCLAIMER,
        "items": items,
        "recommendations": recs,
        "excluded": excluded,
        "not_assessed": [{"category": k, "reason": v} for k, v in NOT_ASSESSED.items()],
        "history": {
            "available": x.history_available,
            "counts": {
                s: sum(i["history"]["status"] == s for i in items)
                for s in ("new", "persistent", "possibly_persistent", "first_observed", "not_compared")
            },
            "potentially_resolved": x.resolved,
            "note": "descriptive comparison with the previous survey; a missing detection is never proof of "
            "repair (site verification required); no deterioration forecast is made",
        },  # fmt: skip
    }


def recommendations(items: list[dict], x: Inputs, cfg: PriorityConfig) -> list[dict]:
    """Inspection categories with the evidence behind each; never an approval."""
    out: dict[str, dict] = {}

    def add(cat, it, why):
        r = out.setdefault(cat, {"category": cat, "approval_status": "pending_engineer_review", "items": []})
        r["items"].append({"item_id": it["id"], "hazard_id": it["hazard_id"], "assessment_id": it["assessment_id"],
                           "level": it["level"], "chainage_m": it["chainage_m"], "why": why})  # fmt: skip

    by_ctx: dict[str, list[dict]] = {}
    for it in items:
        c = CATEGORIES[it["category"]]
        add(c["recommendation"], it, f"{c['label']}, {it['severity']} severity (M13), score {it['score']}")
        for n in it["near_context"]:
            by_ctx.setdefault(n["id"], []).append(it)
            add("pedestrian_infrastructure_review", it, f"within {n['distance_m']} m of {n['kind'].replace('_', ' ')} "
                f"'{n.get('name')}'")  # fmt: skip
    for cid, its in by_ctx.items():
        if len(its) >= cfg.speed_review_min_hazards:
            ct = next(c for c in x.context if c["id"] == cid)
            for it in its:
                add("speed_management_engineering_review", it, f"{len(its)} hazards within "
                    f"{cfg.vru_context_radius_m:g} m of {ct['kind'].replace('_', ' ')} '{ct.get('name')}': review of "
                    "speed management by an engineer (no speed or crash claim is made)")  # fmt: skip
    res = [out[c] for c in RECOMMENDATION_CATEGORIES if c in out]
    for c in RECOMMENDATION_CATEGORIES:
        if c not in out:
            why = {"drainage_inspection": NOT_ASSESSED["roadside_drainage"], "signage_inspection": NOT_ASSESSED["road_signs"]}.get(
                c, "no supporting evidence in this survey")  # fmt: skip
            res.append({"category": c, "approval_status": "not_generated", "items": [], "reason": why})
    return res


def to_json(report: dict) -> str:
    return json.dumps(report, indent=1, default=str)
