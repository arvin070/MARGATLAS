"""Read-only database queries shared by the API and the M21 agents (moved out of ``api.create_app`` unchanged, so
both use one implementation). Every function filters nothing by itself unless stated: callers check visibility."""

from __future__ import annotations

from datetime import UTC

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import security
from .models import HistoryDecision, MaintenanceIntervention, Survey, User


def visible_ids(s: Session, u: User) -> list[str]:
    """Survey ids the user may read (all for roles with ``read_all_surveys``, else their own uploads)."""
    q = select(Survey.survey_id).order_by(Survey.uploaded_at)
    if not security.allowed(u.role, "read_all_surveys"):
        q = q.where(Survey.uploaded_by == u.id)
    return list(s.scalars(q))


def is_visible(s: Session, u: User, survey_id: str) -> Survey | None:
    sv = s.get(Survey, survey_id)
    if sv is None or (not security.allowed(u.role, "read_all_surveys") and sv.uploaded_by != u.id):
        return None
    return sv


def decisions(s: Session, ids: list[str]) -> list[dict]:
    names = dict(s.execute(select(User.id, User.username)).all())
    rows = s.scalars(
        select(HistoryDecision)
        .where(HistoryDecision.reference_survey_id.in_(ids) | HistoryDecision.survey_id.in_(ids))
        .order_by(HistoryDecision.created_at)
    )
    return [
        {
            "id": d.id,
            "kind": d.kind,
            "layer": d.layer,
            "reference_survey_id": d.reference_survey_id,
            "reference_record_id": d.reference_record_id,
            "survey_id": d.survey_id,
            "record_id": d.record_id,
            "comment": d.comment,
            "decided_by_name": names.get(d.decided_by),
            "decided_role": d.decided_role,
            "created_at": d.created_at.astimezone(UTC).isoformat(),
        }
        for d in rows
    ]


def interventions(s: Session, ids: list[str]) -> list[dict]:
    names = dict(s.execute(select(User.id, User.username)).all())
    return [
        {
            "id": m.id,
            "survey_id": m.survey_id,
            "chainage_start_m": m.chainage_start_m,
            "chainage_end_m": m.chainage_end_m,
            "intervention": m.intervention,
            "performed_on": m.performed_on.isoformat(),
            "recommendation_id": m.recommendation_id,
            "record_ids": m.record_ids,
            "notes": m.notes,
            "recorded_by_name": names.get(m.recorded_by),
            "recorded_at": m.recorded_at.astimezone(UTC).isoformat(),
        }
        for m in s.scalars(
            select(MaintenanceIntervention)
            .where(MaintenanceIntervention.survey_id.in_(ids))
            .order_by(MaintenanceIntervention.performed_on)
        )
    ]


def history_candidates(s: Session, u: User, ref: Survey) -> list[dict]:
    """Other visible surveys that follow the same road (bounding boxes overlap and M17 alignment overlaps)."""
    from ..exports.collect import collect
    from ..history.align import align

    q = select(Survey).where(Survey.survey_id != ref.survey_id)
    if not security.allowed(u.role, "read_all_surveys"):
        q = q.where(Survey.uploaded_by == u.id)
    out: list[dict] = []
    if ref.min_lon is None:
        return out
    pad = 0.001
    rd = collect(s, ref.survey_id)
    for v in s.scalars(q.order_by(Survey.uploaded_at)):
        if v.min_lon is None or v.max_lon < ref.min_lon - pad or v.min_lon > ref.max_lon + pad:
            continue
        if v.max_lat < ref.min_lat - pad or v.min_lat > ref.max_lat + pad:
            continue
        al, _ = align(rd, collect(s, v.survey_id))
        out.append(
            {
                "survey_id": v.survey_id,
                "data_status": v.data_status,
                "capture_started_utc": (v.manifest or {}).get("capture", {}).get("started_utc"),
                "alignment_status": al.status,
                "overlap_fraction": al.overlap_fraction,
                "direction": al.direction,
            }
        )
    return out
