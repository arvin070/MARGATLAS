"""M25: load the safety-engine inputs from the backend database (records the user may read) and run the engine."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .engine import Inputs, PriorityConfig, assess


def previous_survey(s: Session, user, survey_id: str) -> str | None:
    """The latest visible earlier survey of the same road (M17 order: capture time, else upload time)."""
    from ..backend.models import Survey
    from ..backend.queries import history_candidates, is_visible

    me = is_visible(s, user, survey_id)
    if me is None:
        return None

    def cap(sv):
        return (sv.manifest or {}).get("capture", {}).get("started_utc")

    def earlier(sv) -> bool:
        a, b = cap(sv), cap(me)
        return a < b if a and b and a != b else sv.uploaded_at < me.uploaded_at

    best = None
    for c in history_candidates(s, user, me):
        if c["alignment_status"] not in ("aligned", "partial"):
            continue
        sv = s.get(Survey, c["survey_id"])
        if earlier(sv) and (best is None or (cap(sv) or "", sv.uploaded_at) > (cap(best) or "", best.uploaded_at)):
            best = sv
    return best.survey_id if best else None


def load_inputs(s: Session, user, survey_id: str) -> Inputs:
    from ..agents.shared import SharedStore
    from ..backend import queries
    from ..backend.models import AssessmentRow, ContextFeature, HazardRow, ReviewDecision, Survey
    from ..contracts.messaging import Namespace
    from ..exports.collect import collect
    from ..history.compare import compare

    sv = queries.is_visible(s, user, survey_id)
    if sv is None:
        raise LookupError(f"survey {survey_id} not visible")
    ass = [
        r.record | {"id": r.id} for r in s.scalars(select(AssessmentRow).where(AssessmentRow.survey_id == survey_id))
    ]
    hz = {h.id: {"lon": h.lon, "lat": h.lat, "position_sigma_m": h.position_sigma_m, "hazard_type": h.hazard_type,
                 "review_status": h.review_status}
          for h in s.scalars(select(HazardRow).where(HazardRow.survey_id == survey_id))}  # fmt: skip
    eng: dict[str, str] = {k: v["review_status"] for k, v in hz.items() if v["review_status"] != "unreviewed"}
    ids = list(hz) + [a["id"] for a in ass]
    if ids:
        for d in s.scalars(
            select(ReviewDecision).where(ReviewDecision.target_id.in_(ids)).order_by(ReviewDecision.created_at)
        ):
            eng[d.target_id] = d.new_status
    ctx = SharedStore(s.get_bind()).context(survey_id, "system")
    ver = {r.record_id: r.content for r in ctx.list(Namespace.verification) if r.record_type == "hazard_verification"}
    feats = [{"id": f.id, "kind": f.kind, "name": f.name, "lon": f.lon, "lat": f.lat, "source": f.source,
              "licence": f.licence, "data_status": f.data_status} for f in s.scalars(select(ContextFeature))]  # fmt: skip
    hist, resolved, avail = {}, [], False
    prev = previous_survey(s, user, survey_id)
    if prev:
        cmp = compare(collect(s, prev), collect(s, survey_id))
        avail = True
        for r in cmp["layers"]["hazards"]["records"]:
            if r["survey"] == "compared":
                hist[r["record_id"]] = {"status": r["status"], "match_class": r.get("match_class"),
                                        "reference_id": r.get("matched_record_id")}  # fmt: skip
            elif r["status"] == "not_recurring":
                resolved.append({"hazard_id": r["record_id"], "survey_id": prev, "category": r["category"],
                                 "reference_chainage_m": r["reference_chainage_m"], "status": "potentially_resolved",
                                 "notes": r["notes"]})  # fmt: skip
    return Inputs(survey_id=survey_id, data_status=s.get(Survey, survey_id).data_status, assessments=ass, hazards=hz,
                  verification=ver, engineer=eng, context=feats, history=hist, history_available=avail,
                  resolved=resolved)  # fmt: skip


def safety_report(s: Session, user, survey_id: str, config: Path | None = None) -> dict:
    x = load_inputs(s, user, survey_id)
    rep = assess(x, PriorityConfig.load(config))
    rep["previous_survey_id"] = previous_survey(s, user, survey_id)
    return rep
