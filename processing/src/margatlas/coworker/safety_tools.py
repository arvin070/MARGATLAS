"""M25 CoWorker tools over the road-safety report (read-only, permission-filtered, cited).

Each tool returns rows from ``safety.service.safety_report`` for one survey the caller may read. Citations point to
the actual hazard, assessment, context and survey records. When the information is not available (no earlier survey,
no context data, a category that is not assessed) the tool says so instead of answering.
"""

from __future__ import annotations

from pydantic import Field

from .tools import _P, ReportParams, Tool, ToolContext, ToolResult, _no_access

DISCLAIMER = (
    "Screening indicators from survey records, not an official road-safety or pavement index and not a crash "
    "probability; every recommendation is pending engineer approval."
)


class SurveyParams(_P):
    survey_id: str


class ExplainPriorityParams(_P):
    survey_id: str
    record_id: str | None = Field(default=None, pattern=r"^(hzd|hza)_[0-9A-HJKMNP-TV-Z]{26}$")


def _report(ctx: ToolContext, res: ToolResult, sid: str):
    if sid not in ctx.visible_survey_ids:
        _no_access(res, sid)
        return None
    from ..safety.service import safety_report

    rep = safety_report(ctx.session, ctx.user, sid)
    res.data_status.add(rep["data_status"])
    res.notes.append(DISCLAIMER)
    return rep


def _cite_item(res: ToolResult, sid: str, it: dict) -> tuple[str, str | None]:
    a = res.cite("assessments", it["assessment_id"], sid, f"{it['category_label']} at chainage {it['chainage_m']}")
    h = res.cite("hazards", it["hazard_id"], sid, "hazard record") if it.get("hazard_id") else None
    return a, h


def _row(res, sid, it) -> dict:
    a, h = _cite_item(res, sid, it)
    return {"citation": a, "hazard_citation": h, "level": it["level"], "score": it["score"], "category": it["category"],
            "category_label": it["category_label"], "chainage_m": it["chainage_m"], "severity": it["severity"],
            "verification": it["verification"], "engineer_status": it["engineer_status"],
            "history": it["history"]["status"], "position_sigma_m": it["position_sigma_m"],
            "near": [{"kind": n["kind"], "name": n.get("name"), "distance_m": n["distance_m"],
                      "citation": res.cite("context", n["id"], sid, f"{n['kind']} ({n.get('source')})")}
                     for n in it["near_context"]]}  # fmt: skip


def two_wheeler_hazards(ctx: ToolContext, p: SurveyParams) -> ToolResult:
    res = ToolResult("two_wheeler_hazards", p.model_dump())
    rep = _report(ctx, res, p.survey_id)
    if rep is None:
        return res
    for it in [i for i in rep["items"] if i["two_wheeler_relevant"]][:20]:
        res.rows.append(_row(res, p.survey_id, it))
    res.facts = {"items": len(res.rows), "total": sum(i["two_wheeler_relevant"] for i in rep["items"])}
    if not res.rows:
        res.empty_reason = f"no assessed hazard relevant to two-wheeler riders in {p.survey_id}"
    res.notes.append("Relevant categories: potholes and cracks, edge failures, narrow carriageways, damaged shoulders, "
                     "poor surface. Waterlogging, drainage and signs are not assessed (no validated evidence source).")  # fmt: skip
    return res


def pedestrian_review_locations(ctx: ToolContext, p: SurveyParams) -> ToolResult:
    res = ToolResult("pedestrian_review_locations", p.model_dump())
    rep = _report(ctx, res, p.survey_id)
    if rep is None:
        return res
    rec = next(r for r in rep["recommendations"] if r["category"] == "pedestrian_infrastructure_review")
    by = {i["id"]: i for i in rep["items"]}
    for x in rec["items"][:20]:
        res.rows.append(_row(res, p.survey_id, by[x["item_id"]]) | {"why": x["why"]})
    res.facts = {"items": len(res.rows)}
    if not res.rows:
        res.empty_reason = (
            "no hazard lies near a school, bus stop or crossing in the location data available; footpath obstructions "
            "are not assessed (no validated detector), so this is not evidence that pedestrian facilities are fine"
        )
    return res


def explain_priority(ctx: ToolContext, p: ExplainPriorityParams) -> ToolResult:
    res = ToolResult("explain_priority", p.model_dump())
    rep = _report(ctx, res, p.survey_id)
    if rep is None:
        return res
    items = rep["items"]
    if p.record_id:
        items = [i for i in items if p.record_id in (i["hazard_id"], i["assessment_id"])]
    else:
        items = items[:3]
    for it in items:
        row = _row(res, p.survey_id, it)
        row["factors"] = [{"factor": f["factor"], "contribution": f["contribution"], "explanation": f["explanation"]}
                          for f in it["factors"]]  # fmt: skip
        res.rows.append(row)
    res.facts = {"items": len(res.rows), "config_version": rep["config_version"]}
    if not res.rows:
        res.empty_reason = (f"{p.record_id} is not an assessed hazard of {p.survey_id}" if p.record_id
                            else f"no assessed hazard in {p.survey_id}")  # fmt: skip
    res.notes.append("The score is the exact sum of the named factor contributions (configurable weights).")
    return res


def changes_since_previous(ctx: ToolContext, p: SurveyParams) -> ToolResult:
    res = ToolResult("changes_since_previous", p.model_dump())
    rep = _report(ctx, res, p.survey_id)
    if rep is None:
        return res
    if not rep["history"]["available"]:
        res.empty_reason = "there is no earlier survey of the same road that you may read, so nothing can be compared"
        return res
    prev = rep["previous_survey_id"]
    res.cite("surveys", prev, prev, "previous survey")
    for it in rep["items"]:
        if it["history"]["status"] in ("new", "persistent", "possibly_persistent", "first_observed"):
            res.rows.append(_row(res, p.survey_id, it) | {"match_class": it["history"].get("match_class")})
    for r in rep["history"]["potentially_resolved"]:
        cid = res.cite("hazards", r["hazard_id"], prev, f"earlier hazard {r['category']}")
        res.rows.append({"citation": cid, "history": "potentially_resolved", "category_label": r["category"],
                         "chainage_m": r["reference_chainage_m"], "notes": r["notes"]})  # fmt: skip
    res.facts = {"previous_survey_id": prev} | {k: v for k, v in rep["history"]["counts"].items() if v}
    res.facts["potentially_resolved"] = len(rep["history"]["potentially_resolved"])
    res.notes.append(rep["history"]["note"])
    if not res.rows:
        res.empty_reason = f"no assessed hazard of {p.survey_id} could be compared with {prev}"
    return res


def maintenance_inspection_report(ctx: ToolContext, p: ReportParams) -> ToolResult:
    res = ToolResult("maintenance_inspection_report", p.model_dump())
    rep = _report(ctx, res, p.survey_id)
    if rep is None:
        return res
    by = {i["id"]: i for i in rep["items"]}
    for r in rep["recommendations"]:
        if r["approval_status"] == "not_generated":
            res.rows.append({"category": r["category"], "generated": False, "reason": r["reason"]})
            continue
        rows = [_row(res, p.survey_id, by[x["item_id"]]) | {"why": x["why"]} for x in r["items"][:10]]
        res.rows.append({"category": r["category"], "generated": True, "items": rows, "total": len(r["items"])})
    res.facts = {"items": len(rep["items"]), "excluded": len(rep["excluded"]),
                 "not_assessed": [n["category"] for n in rep["not_assessed"]]}  # fmt: skip
    res.cite("surveys", p.survey_id, p.survey_id, "survey")
    res.notes.append("DRAFT for engineer review: it approves nothing and schedules no work.")
    return res


SAFETY_TOOLS = [
    Tool("two_wheeler_hazards", "Hazards most relevant to two-wheeler riders in one survey, by M25 screening priority.",
         SurveyParams, two_wheeler_hazards),
    Tool("pedestrian_review_locations", "Locations needing pedestrian infrastructure review (hazards near schools, bus "
         "stops or crossings where location data exists).", SurveyParams, pedestrian_review_locations),
    Tool("explain_priority", "Why a hazard (hzd_/hza_ id) or the survey's top items got their inspection priority: "
         "the named factor contributions.", ExplainPriorityParams, explain_priority),
    Tool("changes_since_previous", "What changed since the previous survey of the same road: new, persistent, "
         "possibly persistent and potentially resolved hazards.", SurveyParams, changes_since_previous),
    Tool("maintenance_inspection_report", "Evidence-backed maintenance inspection report (draft) for one survey, by "
         "inspection category.", ReportParams, maintenance_inspection_report),
]  # fmt: skip
