"""Allow-listed, read-only analytical tools. Each tool:

* takes validated parameters (pydantic) and a :class:`ToolContext` that knows which surveys the caller may read;
* returns a :class:`ToolResult`: rows (each with a citation to a database record), facts, uncertainty notes and,
  when nothing is found, the reason;
* never writes, never estimates a value the database does not hold, and never returns records of surveys the caller
  may not see.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..backend.models import (
    AssessmentRow,
    ContextFeature,
    HazardRow,
    RecommendationRow,
    ReviewDecision,
    RoadsideAsset,
    Survey,
    User,
    WidthMeasurement,
)

R95 = 2.4477
SurveyRef = str | None


@dataclass
class ToolContext:
    session: Session
    user: User
    visible_survey_ids: list[str]  # surveys the caller may read (already filtered by role)
    can_evidence: bool

    def surveys(self, survey_id: str | None) -> list[str]:
        if survey_id is None:
            return list(self.visible_survey_ids)
        return [survey_id] if survey_id in self.visible_survey_ids else []


@dataclass
class Citation:
    id: str
    layer: str
    record_id: str
    survey_id: str
    label: str


@dataclass
class ToolResult:
    tool: str
    params: dict
    rows: list[dict] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    empty_reason: str | None = None
    citations: list[Citation] = field(default_factory=list)
    data_status: set[str] = field(default_factory=set)
    language: str = "en"  # answer language: en | ta (M25)

    def cite(self, layer: str, record_id: str, survey_id: str, label: str) -> str:
        for c in self.citations:
            if c.record_id == record_id:
                return c.id
        cid = f"C{len(self.citations) + 1}"
        self.citations.append(Citation(cid, layer, record_id, survey_id, label))
        return cid


class _P(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UrgentParams(_P):
    survey_id: SurveyRef = None
    levels: list[Literal["P1", "P2", "P3", "P4"]] = Field(default_factory=lambda: ["P1", "P2"], min_length=1)
    limit: int = Field(20, ge=1, le=100)


class NarrowParams(_P):
    survey_id: SurveyRef = None
    max_width_m: float | None = Field(None, gt=0, le=30)


class NearParams(_P):
    kind: Literal["school", "bus_stop", "hospital", "market", "junction", "crossing"]
    radius_m: float = Field(100.0, gt=0, le=1000)
    survey_id: SurveyRef = None


class ShoulderParams(_P):
    survey_id: SurveyRef = None


class NewHazardParams(_P):
    survey_id: str


class ReportParams(_P):
    survey_id: str


class ExplainParams(_P):
    recommendation_id: str = Field(pattern=r"^irec_[0-9A-HJKMNP-TV-Z]{26}$")


class ListParams(_P):
    pass


def _survey_status(ctx: ToolContext, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    return dict(
        ctx.session.execute(select(Survey.survey_id, Survey.data_status).where(Survey.survey_id.in_(ids))).all()
    )


def _no_access(res: ToolResult, survey_id: str | None) -> ToolResult:
    res.empty_reason = (
        f"survey {survey_id} was not found among the surveys you may read"
        if survey_id
        else "you may not read any survey"
    )
    return res


def _unc(sigma) -> str | None:
    return None if sigma is None else f"{sigma:.1f} m (1σ), 95 % within {sigma * R95:.1f} m"


# ---------------------------------------------------------------- tools


def urgent_inspection(ctx: ToolContext, p: UrgentParams) -> ToolResult:
    res = ToolResult("urgent_inspection", p.model_dump())
    ids = ctx.surveys(p.survey_id)
    if not ids:
        return _no_access(res, p.survey_id)
    rows = ctx.session.scalars(
        select(AssessmentRow).where(
            AssessmentRow.survey_id.in_(ids), AssessmentRow.inspection_priority_level.in_(p.levels)
        )
    ).all()
    recs = sorted(rows, key=lambda r: (r.inspection_priority_level, -(r.record.get("inspection_priority_score") or 0)))
    st = _survey_status(ctx, ids)
    segs: dict[tuple[str, str | None], list[dict]] = {}
    for r in recs[: p.limit]:
        a = r.record
        cid = res.cite("assessments", r.id, r.survey_id, f"{a.get('hazard_type')} at chainage {a.get('chainage_m')}")
        hz = (
            res.cite("hazards", a["subject_id"], r.survey_id, "hazard record")
            if a.get("subject_kind") == "hazard_record"
            else None
        )
        row = {
            "citation": cid,
            "hazard_citation": hz,
            "survey_id": r.survey_id,
            "road_segment_id": a.get("road_segment_id"),
            "chainage_m": a.get("chainage_m"),
            "hazard_type": a.get("hazard_type"),
            "category": a.get("category"),
            "priority": a.get("inspection_priority_level"),
            "score": a.get("inspection_priority_score"),
            "severity": a.get("severity_level"),
            "measurement_confidence": a.get("measurement_confidence"),
            "detection_confidence": a.get("detection_confidence"),
            "verification": a.get("verification_status"),
            "lon_lat": (a.get("position") or {}).get("coordinates"),
        }
        res.rows.append(row)
        segs.setdefault((r.survey_id, row["road_segment_id"]), []).append(row)
        res.data_status.add(st.get(r.survey_id, "unknown"))
    res.facts = {"assessments": len(res.rows), "segments": len(segs), "total_matching": len(recs)}
    if not res.rows:
        res.empty_reason = f"no assessment at priority {'/'.join(p.levels)} in the surveys you may read"
    res.notes.append(
        "Inspection priority is a screening order from documented rules (M13), not a crash probability, "
        "a certified score or an approved repair."
    )
    if any(r["verification"] != "engineer_confirmed" for r in res.rows):
        res.notes.append("Records not confirmed by an engineer are machine-derived candidates.")
    return res


def narrow_carriageways(ctx: ToolContext, p: NarrowParams) -> ToolResult:
    res = ToolResult("narrow_carriageways", p.model_dump())
    ids = ctx.surveys(p.survey_id)
    if not ids:
        return _no_access(res, p.survey_id)
    st = _survey_status(ctx, ids)
    hz = ctx.session.scalars(
        select(HazardRow).where(
            HazardRow.survey_id.in_(ids), HazardRow.hazard_type.in_(["narrow_road_section", "local_road_constriction"])
        )
    ).all()
    for h in sorted(hz, key=lambda x: (x.survey_id, x.chainage_m or 0)):
        cid = res.cite("hazards", h.id, h.survey_id, f"{h.hazard_type} at chainage {h.chainage_m}")
        res.rows.append(
            {
                "citation": cid,
                "kind": "narrow section (M08/M12)",
                "survey_id": h.survey_id,
                "chainage_m": h.chainage_m,
                "hazard_type": h.hazard_type,
                "width_m": (h.record or {}).get("road_width_m"),
                "detection_confidence": h.detection_confidence,
                "position": _unc(h.position_sigma_m),
                "review_status": h.review_status,
            }
        )
        res.data_status.add(st.get(h.survey_id, "unknown"))
    n_width = 0
    if p.max_width_m is not None:
        ws = ctx.session.scalars(
            select(WidthMeasurement)
            .where(
                WidthMeasurement.survey_id.in_(ids),
                WidthMeasurement.width_m.is_not(None),
                WidthMeasurement.width_m < p.max_width_m,
            )
            .order_by(WidthMeasurement.chainage_m)
        ).all()
        for w in ws[:50]:
            cid = res.cite("width", w.id, w.survey_id, f"width sample at chainage {w.chainage_m}")
            res.rows.append(
                {
                    "citation": cid,
                    "kind": "width sample",
                    "survey_id": w.survey_id,
                    "chainage_m": w.chainage_m,
                    "width_m": w.width_m,
                    "width_sigma_m": w.width_sigma_m,
                    "review_status": w.review_status,
                }
            )
            res.data_status.add(st.get(w.survey_id, "unknown"))
        n_width = len(ws)
    measured = ctx.session.scalar(
        select(WidthMeasurement.id)
        .where(WidthMeasurement.survey_id.in_(ids), WidthMeasurement.width_m.is_not(None))
        .limit(1)
    )
    res.facts = {"narrow_sections": len(hz), "width_samples_below": n_width}
    if measured is None:
        res.notes.append(
            "No carriageway width has been measured in these surveys (needs video and calibrations), so "
            "narrow sections cannot be identified from width; absence of results is not evidence of wide roads."
        )
    if not res.rows:
        res.empty_reason = "no narrow section or width sample below the threshold in the surveys you may read"
    return res


def hazards_near_context(ctx: ToolContext, p: NearParams) -> ToolResult:
    from pyproj import Geod

    res = ToolResult("hazards_near_context", p.model_dump())
    ids = ctx.surveys(p.survey_id)
    if not ids:
        return _no_access(res, p.survey_id)
    places = [
        {
            "id": c.id,
            "name": c.name,
            "lon": c.lon,
            "lat": c.lat,
            "sigma": c.position_sigma_m,
            "layer": "context",
            "survey_id": "",
            "basis": f"imported {c.kind} ({c.source}; licence {c.licence}; {c.data_status})",
        }
        for c in ctx.session.scalars(select(ContextFeature).where(ContextFeature.kind == p.kind))
    ]
    if p.kind == "bus_stop":
        for a in ctx.session.scalars(
            select(RoadsideAsset).where(RoadsideAsset.survey_id.in_(ids), RoadsideAsset.asset_class == "bus_stop")
        ):
            if a.lon is not None:
                places.append(
                    {
                        "id": a.id,
                        "name": None,
                        "lon": a.lon,
                        "lat": a.lat,
                        "sigma": a.position_sigma_m,
                        "layer": "assets",
                        "survey_id": a.survey_id,
                        "basis": "bus stop detected in survey imagery (M07; asset detection not validated)",
                    }
                )
    if not places:
        res.empty_reason = (
            f"there is no supporting location data for {p.kind.replace('_', ' ')}s: no imported context "
            "layer" + (" and no detected bus-stop assets" if p.kind == "bus_stop" else "")
        )
        res.notes.append("Proximity cannot be assessed without location data; nothing is inferred.")
        return res
    st = _survey_status(ctx, ids)
    g = Geod(ellps="WGS84")
    hz = [h for h in ctx.session.scalars(select(HazardRow).where(HazardRow.survey_id.in_(ids))) if h.lon is not None]
    for pl in places:
        pcid = res.cite(pl["layer"], pl["id"], pl["survey_id"], pl["basis"])
        for h in hz:
            d = g.inv(pl["lon"], pl["lat"], h.lon, h.lat)[2]
            if d <= p.radius_m:
                sig = math.hypot(h.position_sigma_m or 0, pl["sigma"] or 0) or None
                cid = res.cite("hazards", h.id, h.survey_id, f"{h.hazard_type} at chainage {h.chainage_m}")
                res.rows.append(
                    {
                        "citation": cid,
                        "place_citation": pcid,
                        "place": pl["name"] or p.kind.replace("_", " "),
                        "place_basis": pl["basis"],
                        "hazard_type": h.hazard_type,
                        "distance_m": round(d, 1),
                        "distance_uncertainty_m": round(sig * R95, 1) if sig else None,
                        "chainage_m": h.chainage_m,
                        "survey_id": h.survey_id,
                        "detection_confidence": h.detection_confidence,
                        "review_status": h.review_status,
                    }
                )
                res.data_status.add(st.get(h.survey_id, "unknown"))
    res.rows.sort(key=lambda r: r["distance_m"])
    res.facts = {"places": len(places), "hazards_within": len(res.rows)}
    if not res.rows:
        res.empty_reason = f"no hazard record within {p.radius_m:g} m of the {len(places)} known {p.kind.replace('_', ' ')} location(s)"
    res.notes.append("Distances combine the hazard's and the place's position uncertainty (95 % shown).")
    return res


def damaged_shoulders(ctx: ToolContext, p: ShoulderParams) -> ToolResult:
    res = ToolResult("damaged_shoulders", p.model_dump())
    ids = ctx.surveys(p.survey_id)
    if not ids:
        return _no_access(res, p.survey_id)
    st = _survey_status(ctx, ids)
    rows = [
        r
        for r in ctx.session.scalars(select(AssessmentRow).where(AssessmentRow.survey_id.in_(ids)))
        if r.record.get("category") in ("shoulder_deficiency", "road_edge_failure")
    ]
    for r in sorted(rows, key=lambda x: (x.survey_id, x.record.get("chainage_m") or 0)):
        a = r.record
        cid = res.cite("assessments", r.id, r.survey_id, f"{a.get('category')} at chainage {a.get('chainage_m')}")
        res.rows.append(
            {
                "citation": cid,
                "survey_id": r.survey_id,
                "chainage_m": a.get("chainage_m"),
                "category": a.get("category"),
                "hazard_type": a.get("hazard_type"),
                "severity": a.get("severity_level"),
                "measurement_confidence": a.get("measurement_confidence"),
                "priority": a.get("inspection_priority_level"),
                "verification": a.get("verification_status"),
            }
        )
        res.data_status.add(st.get(r.survey_id, "unknown"))
    res.facts = {"sections": len(res.rows)}
    if not res.rows:
        res.empty_reason = (
            "no shoulder or road-edge assessment in the surveys you may read; edge and shoulder findings "
            "need camera detection and width geometry, which these surveys may lack"
        )
    return res


def new_hazards_since_previous(ctx: ToolContext, p: NewHazardParams) -> ToolResult:
    from ..exports.collect import collect
    from ..history.compare import compare

    res = ToolResult("new_hazards_since_previous", p.model_dump())
    if p.survey_id not in ctx.visible_survey_ids:
        return _no_access(res, p.survey_id)
    cur = collect(ctx.session, p.survey_id)
    prev = None
    for sid in ctx.visible_survey_ids:
        if sid == p.survey_id:
            continue
        d = collect(ctx.session, sid)
        if (d.capture_started_utc, d.uploaded_at) < (cur.capture_started_utc, cur.uploaded_at):
            if prev is None or (d.capture_started_utc, d.uploaded_at) > (prev.capture_started_utc, prev.uploaded_at):
                r = compare(d, cur)
                if r["alignment"]["status"] != "not_comparable":
                    prev = d
    if prev is None:
        res.empty_reason = "there is no earlier survey of the same road that you may read"
        return res
    cmp = compare(prev, cur)
    res.facts = {
        "previous_survey_id": prev.survey_id,
        "alignment": cmp["alignment"]["status"],
        "overlap_fraction": cmp["alignment"]["overlap_fraction"],
    }
    for r in cmp["layers"]["hazards"]["records"]:
        if r["survey"] == "compared" and r["status"] in (
            "new_location",
            "first_observed_no_prior_coverage",
            "ambiguous_no_unique_match",
        ):
            cid = res.cite(
                "hazards",
                r["record_id"],
                p.survey_id,
                f"{r['category']} at reference chainage {r['reference_chainage_m']}",
            )
            res.rows.append(
                {
                    "citation": cid,
                    "status": r["status"],
                    "hazard_type": r["category"],
                    "reference_chainage_m": r["reference_chainage_m"],
                    "position": _unc(r["position_sigma_m"]),
                    "notes": r["notes"],
                }
            )
    res.facts["new"] = sum(1 for r in res.rows if r["status"] == "new_location")
    res.data_status |= {cur.data_status, prev.data_status}
    if not res.rows:
        res.empty_reason = f"no hazard location in {p.survey_id} is absent from the earlier survey {prev.survey_id}"
    res.notes.append(
        "'New' means seen only in the later survey where the earlier survey also passed with the hazard stage; "
        "'first observed' means the earlier survey could not have seen it. Matching is conservative (M17)."
    )
    return res


def draft_inspection_report(ctx: ToolContext, p: ReportParams) -> ToolResult:
    res = ToolResult("draft_inspection_report", p.model_dump())
    if p.survey_id not in ctx.visible_survey_ids:
        return _no_access(res, p.survey_id)
    sv = ctx.session.get(Survey, p.survey_id)
    urgent = urgent_inspection(ctx, UrgentParams(survey_id=p.survey_id, levels=["P1", "P2", "P3"], limit=30))
    res.rows = urgent.rows
    res.citations = urgent.citations
    recs = ctx.session.scalars(
        select(RecommendationRow).where(RecommendationRow.survey_id == p.survey_id).order_by(RecommendationRow.id)
    ).all()
    res.facts = {
        "survey_id": p.survey_id,
        "data_status": sv.data_status,
        "assessed_items": len(urgent.rows),
        "recommendations": [],
    }
    for r in recs:
        cid = res.cite("recommendations", r.id, r.survey_id, f"recommendation {r.intervention}")
        res.facts["recommendations"].append(
            {
                "citation": cid,
                "intervention": r.intervention,
                "approval_status": r.approval_status,
                "rule_id": r.record.get("rule_id"),
                "chainage_start_m": r.record.get("chainage_start_m"),
                "chainage_end_m": r.record.get("chainage_end_m"),
            }
        )
    res.data_status.add(sv.data_status)
    res.notes = urgent.notes + [
        "DRAFT for engineer review: nothing here is an approval, and site verification decides."
    ]
    if not res.rows and not recs:
        res.empty_reason = "the survey has no assessed items or recommendations yet (processed?)"
    return res


def explain_recommendation(ctx: ToolContext, p: ExplainParams) -> ToolResult:
    res = ToolResult("explain_recommendation", p.model_dump())
    r = ctx.session.get(RecommendationRow, p.recommendation_id)
    if r is None or r.survey_id not in ctx.visible_survey_ids:
        res.empty_reason = f"recommendation {p.recommendation_id} was not found among the surveys you may read"
        return res
    rec = r.record
    rcid = res.cite("recommendations", r.id, r.survey_id, f"recommendation {r.intervention}")
    res.facts = {
        "citation": rcid,
        "intervention": r.intervention,
        "rule_id": rec.get("rule_id"),
        "rationale": rec.get("rationale"),
        "approval_status": r.approval_status,
        "priority": rec.get("inspection_priority_level"),
        "chainage_start_m": rec.get("chainage_start_m"),
        "chainage_end_m": rec.get("chainage_end_m"),
        "constraints": rec.get("constraints") or [],
    }
    for aid in rec.get("target_ids") or []:
        a = ctx.session.get(AssessmentRow, aid)
        if a is None:
            continue
        ar = a.record
        cid = res.cite("assessments", a.id, a.survey_id, f"assessment {ar.get('hazard_type')}")
        res.rows.append(
            {
                "citation": cid,
                "kind": "assessment",
                "hazard_type": ar.get("hazard_type"),
                "chainage_m": ar.get("chainage_m"),
                "severity": ar.get("severity_level"),
                "measurement_confidence": ar.get("measurement_confidence"),
                "detection_confidence": ar.get("detection_confidence"),
                "rules": ar.get("rules_applied"),
                "verification": ar.get("verification_status"),
            }
        )
    for eid in rec.get("evidence_record_ids") or []:
        h = ctx.session.get(HazardRow, eid)
        if h is not None:
            cid = res.cite("hazards", h.id, h.survey_id, f"hazard {h.hazard_type}")
            res.rows.append(
                {
                    "citation": cid,
                    "kind": "hazard evidence",
                    "hazard_type": h.hazard_type,
                    "chainage_m": h.chainage_m,
                    "detection_confidence": h.detection_confidence,
                    "evidence_status": h.evidence_status,
                    "position": _unc(h.position_sigma_m),
                    "review_status": h.review_status,
                }
            )
    names = dict(ctx.session.execute(select(User.id, User.username)).all())
    res.facts["decisions"] = [
        {
            "action": d.action,
            "new_status": d.new_status,
            "by": names.get(d.reviewer_id),
            "role": d.reviewer_role,
            "at": d.created_at.date().isoformat(),
            "comment": d.comment,
        }
        for d in ctx.session.scalars(
            select(ReviewDecision)
            .where(ReviewDecision.target_table == "recommendations", ReviewDecision.target_id == r.id)
            .order_by(ReviewDecision.created_at)
        )
    ]
    res.data_status.add(_survey_status(ctx, [r.survey_id]).get(r.survey_id, "unknown"))
    return res


def list_surveys(ctx: ToolContext, p: ListParams) -> ToolResult:
    res = ToolResult("list_surveys", {})
    for s in ctx.session.scalars(
        select(Survey).where(Survey.survey_id.in_(ctx.visible_survey_ids)).order_by(Survey.uploaded_at)
    ):
        cid = res.cite("surveys", s.survey_id, s.survey_id, f"survey {s.survey_id}")
        res.rows.append(
            {
                "citation": cid,
                "survey_id": s.survey_id,
                "status": s.status,
                "data_status": s.data_status,
                "capture_started_utc": (s.manifest or {}).get("capture", {}).get("started_utc"),
            }
        )
        res.data_status.add(s.data_status)
    if not res.rows:
        res.empty_reason = "you may not read any survey"
    return res


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[_P]
    fn: Callable[[ToolContext, _P], ToolResult]


TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        Tool(
            "urgent_inspection",
            "Road segments / assessed items needing urgent inspection (inspection priority P1/P2).",
            UrgentParams,
            urgent_inspection,
        ),
        Tool(
            "narrow_carriageways",
            "Narrow road sections and width samples below an optional threshold in metres.",
            NarrowParams,
            narrow_carriageways,
        ),
        Tool(
            "hazards_near_context",
            "Hazards within a radius (m) of schools, bus stops, hospitals, markets or junctions, where location data exists.",
            NearParams,
            hazards_near_context,
        ),
        Tool(
            "damaged_shoulders",
            "Road sections assessed with shoulder deficiencies or road-edge failures.",
            ShoulderParams,
            damaged_shoulders,
        ),
        Tool(
            "new_hazards_since_previous",
            "Hazards in a survey that were not in the previous survey of the same road.",
            NewHazardParams,
            new_hazards_since_previous,
        ),
        Tool(
            "draft_inspection_report",
            "Draft inspection report for one survey (for engineer review).",
            ReportParams,
            draft_inspection_report,
        ),
        Tool(
            "explain_recommendation",
            "The evidence and rule behind one maintenance recommendation (irec_ id).",
            ExplainParams,
            explain_recommendation,
        ),
        Tool("list_surveys", "Surveys the user may read.", ListParams, list_surveys),
    ]
}

# M25 road-safety tools (registered here so every interpreter sees the same allow-list)
from .safety_tools import SAFETY_TOOLS  # noqa: E402

TOOLS.update({t.name: t for t in SAFETY_TOOLS})
