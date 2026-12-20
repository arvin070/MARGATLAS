"""Read one survey's stored records from the database into a plain snapshot used by every M16 output.

Nothing is estimated here: values the database does not hold stay ``None``. Each located record is normalised to an
:class:`Item` with the metadata the exports need (category, chainage, confidence, uncertainty, model version,
timestamps, evidence references, verification status, data status).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..backend.models import (
    AssessmentRow,
    EvidenceFile,
    HazardRow,
    MotionObservation,
    ProcessingJob,
    ProcessingRun,
    RecommendationRow,
    ReviewDecision,
    RoadAlignment,
    RoadDefect,
    RoadSegmentRow,
    RoadsideAsset,
    Survey,
    User,
    WidthMeasurement,
)

R95 = 2.4477  # 95 % radius / 1-sigma for a circular bivariate normal
VERIFIED = {"confirmed", "corrected"}


def verification_of(status: str | None) -> str:
    if status in VERIFIED:
        return "engineer_verified"
    if status == "rejected":
        return "rejected_by_engineer"
    if status == "needs_more_evidence":
        return "more_evidence_requested"
    return "unverified"


def model_version(prov: dict | None) -> str | None:
    """Human-readable producer / algorithm / model version from a contract Provenance."""
    if not prov:
        return None
    parts = [f"{prov.get('producer_module')} {prov.get('producer_version')}"]
    if prov.get("algorithm"):
        parts.append(f"{prov['algorithm']} {prov.get('algorithm_version') or ''}".strip())
    m = prov.get("model")
    if m:
        parts.append(f"model {m.get('name')} {m.get('version')}")
    return "; ".join(parts)


@dataclass
class EvidenceRef:
    id: str
    kind: str
    package_path: str | None
    frame_index: int | None
    t_start_ns: int | None
    t_end_ns: int | None
    file_sha256: str | None
    bbox_px: list[float] | None = None


@dataclass
class Item:
    """One located record (defect, asset, hazard, width sample) with the metadata every export carries."""

    layer: str  # defects | assets | hazards | width | motion
    id: str
    category: str
    lon: float | None
    lat: float | None
    chainage_m: float | None
    detection_confidence: float | None
    position_sigma_m: float | None
    radius_95_m: float | None
    uncertainty_method: str | None
    review_status: str
    verification: str
    data_status: str | None
    model_version: str | None
    created_utc: str | None
    run_id: str
    evidence: list[EvidenceRef] = field(default_factory=list)
    severity: str | None = None
    inspection_priority: str | None = None
    inspection_priority_score: float | None = None
    measurement_confidence: float | None = None
    status: str | None = None  # resolved / unresolved (located objects)
    width_m: float | None = None
    width_sigma_m: float | None = None
    rejection_code: str | None = None
    source_record_ids: list[str] = field(default_factory=list)
    quality_flags: list[str] = field(default_factory=list)
    record: dict = field(default_factory=dict)


@dataclass
class SurveyData:
    survey_id: str
    data_status: str
    status: str
    package_sha256: str
    uploaded_at: str
    uploaded_by: str | None
    capture_started_utc: str | None
    capture_ended_utc: str | None
    device: str | None
    capture_app_version: str | None
    generated_utc: str
    alignment: dict | None  # {run_id, length_m, epsg, lines: [[lon, lat], ...] list, summary}
    segments: list[dict]
    segment_conditions: list[dict]
    defects: list[Item]
    assets: list[Item]
    hazards: list[Item]
    width: list[Item]
    motion: list[Item]
    assessments: list[dict]
    recommendations: list[dict]
    reviews: list[dict]
    jobs: list[dict]
    bbox: list[float] | None

    def counts(self) -> dict[str, int]:
        return {
            "segments": len(self.segments),
            "width_samples": len(self.width),
            "width_samples_accepted": sum(1 for w in self.width if w.width_m is not None),
            "defects": len(self.defects),
            "assets": len(self.assets),
            "hazards": len(self.hazards),
            "motion_events": len(self.motion),
            "assessments": len(self.assessments),
            "recommendations": len(self.recommendations),
            "review_decisions": len(self.reviews),
        }

    def fingerprint(self) -> str:
        """SHA-256 over every exported record id with its review / approval status: two outputs with the same
        fingerprint describe the same database state."""
        rows = sorted(
            [(i.layer, i.id, i.review_status) for i in (*self.defects, *self.assets, *self.hazards, *self.width)]
            + [("segments", s["id"], "") for s in self.segments]
            + [("assessments", a["hazard_assessment_id"], "") for a in self.assessments]
            + [("recommendations", r["recommendation_id"], r["approval_status"]) for r in self.recommendations]
        )
        return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()

    def to_json(self) -> dict:
        return asdict(self)


def _evidence(s: Session, record_id: str, rec: dict) -> list[EvidenceRef]:
    rows = {e.id: e for e in s.scalars(select(EvidenceFile).where(EvidenceFile.record_id == record_id))}
    out = []
    for e in rows.values():
        out.append(
            EvidenceRef(
                e.id,
                e.kind,
                e.package_path,
                e.frame_index,
                e.t_start_ns,
                e.t_end_ns,
                (e.reference or {}).get("file_sha256"),
                (e.reference or {}).get("bbox_px"),
            )
        )
    # references only kept in the record (not imported as files) are still listed
    for ev in rec.get("evidence") or []:
        if ev.get("evidence_id") and ev["evidence_id"] not in rows:
            out.append(
                EvidenceRef(
                    ev["evidence_id"],
                    ev.get("kind", "record"),
                    ev.get("path"),
                    ev.get("frame_index"),
                    ev.get("t_mono_start_ns"),
                    ev.get("t_mono_end_ns"),
                    ev.get("file_sha256"),
                    ev.get("bbox_px"),
                )
            )
    return sorted(out, key=lambda x: x.id)


def _item(s: Session, layer: str, r, category: str, rec: dict, **extra) -> Item:
    prov = rec.get("provenance") or {}
    unc = rec.get("position_uncertainty") or rec.get("vehicle_position_uncertainty") or {}
    sigma = r.position_sigma_m
    rs = getattr(r, "review_status", None) or "unreviewed"
    return Item(
        layer=layer,
        id=r.id,
        category=category,
        lon=r.lon,
        lat=r.lat,
        chainage_m=extra.pop("chainage_m", getattr(r, "chainage_m", None)),
        detection_confidence=extra.pop("detection_confidence", None),
        position_sigma_m=sigma,
        radius_95_m=extra.pop("radius_95_m", None) or (round(sigma * R95, 3) if sigma is not None else None),
        uncertainty_method=unc.get("method"),
        review_status=rs,
        verification=verification_of(rs),
        data_status=prov.get("data_status"),
        model_version=model_version(prov),
        created_utc=prov.get("created_utc"),
        run_id=r.run_id,
        evidence=_evidence(s, r.id, rec),
        source_record_ids=list(rec.get("source_record_ids") or []),
        quality_flags=list(rec.get("quality_flags") or []),
        record=rec,
        **extra,
    )


def collect(s: Session, survey_id: str) -> SurveyData:
    sv = s.get(Survey, survey_id)
    if sv is None:
        raise KeyError(survey_id)
    man = sv.manifest or {}
    cap = man.get("capture") or {}
    dev = man.get("device") or {}
    names = dict(s.execute(select(User.id, User.username)).all())

    al = s.scalars(
        select(RoadAlignment).where(RoadAlignment.survey_id == survey_id).order_by(RoadAlignment.id.desc())
    ).first()
    segments = [
        {
            "id": r.id,
            "run_id": r.run_id,
            "chainage_start_m": r.chainage_start_m,
            "chainage_end_m": r.chainage_end_m,
            "coordinates": (r.geojson or {}).get("coordinates", []),
        }
        for r in s.scalars(
            select(RoadSegmentRow)
            .where(RoadSegmentRow.survey_id == survey_id)
            .order_by(RoadSegmentRow.chainage_start_m)
        )
    ]

    alignment = None
    if al is not None:
        # the alignment as continuous LineString part(s): consecutive segments joined end to start; a new part
        # starts only where the stored segments do not touch (a real gap, never bridged)
        lines: list[list] = []
        for sg in segments:
            c = sg["coordinates"]
            if len(c) < 2:
                continue
            if lines and abs(lines[-1][-1][0] - c[0][0]) < 1e-9 and abs(lines[-1][-1][1] - c[0][1]) < 1e-9:
                lines[-1].extend(c[1:])
            else:
                lines.append(list(c))
        if not lines:  # no segments stored: fall back to the stored alignment GeoJSON
            for f in (al.geojson or {}).get("features", []):
                g = f.get("geometry") or {}
                if g.get("type") == "LineString":
                    lines.append(g["coordinates"])
                elif g.get("type") == "MultiLineString":
                    lines.extend(g["coordinates"])
        alignment = {
            "run_id": al.run_id,
            "length_m": al.length_m,
            "epsg": al.epsg,
            "lines": lines,
            "summary": al.summary,
        }

    assessments = [
        r.record
        for r in s.scalars(select(AssessmentRow).where(AssessmentRow.survey_id == survey_id).order_by(AssessmentRow.id))
    ]
    by_subject = {a["subject_id"]: a for a in assessments}

    def assessed(rid: str) -> dict:
        a = by_subject.get(rid)
        if not a:
            return {}
        return {
            "severity": a.get("severity_level"),
            "inspection_priority": a.get("inspection_priority_level"),
            "inspection_priority_score": a.get("inspection_priority_score"),
            "measurement_confidence": a.get("measurement_confidence"),
        }

    defects = [
        _item(
            s,
            "defects",
            r,
            r.defect_class,
            r.record or {},
            status=r.status,
            detection_confidence=r.detection_score,
            radius_95_m=(r.record or {}).get("radius_95_m"),
            **assessed(r.id),
        )
        for r in s.scalars(select(RoadDefect).where(RoadDefect.survey_id == survey_id).order_by(RoadDefect.id))
    ]
    assets = [
        _item(
            s,
            "assets",
            r,
            r.asset_class,
            r.record or {},
            status=r.status,
            radius_95_m=(r.record or {}).get("radius_95_m"),
        )
        for r in s.scalars(select(RoadsideAsset).where(RoadsideAsset.survey_id == survey_id).order_by(RoadsideAsset.id))
    ]
    hazards = [
        _item(
            s,
            "hazards",
            r,
            r.hazard_type,
            r.record or {},
            detection_confidence=r.detection_confidence,
            **assessed(r.id),
        )
        for r in s.scalars(select(HazardRow).where(HazardRow.survey_id == survey_id).order_by(HazardRow.id))
    ]
    width = [
        _item(
            s,
            "width",
            r,
            r.kind,
            r.record or {},
            width_m=r.width_m,
            width_sigma_m=r.width_sigma_m,
            rejection_code=r.rejection_code,
            chainage_m=r.chainage_m,
        )
        for r in s.scalars(
            select(WidthMeasurement)
            .where(WidthMeasurement.survey_id == survey_id)
            .order_by(WidthMeasurement.chainage_m)
        )
    ]
    motion = [
        _item(s, "motion", r, r.candidate_type, r.record or {})
        for r in s.scalars(
            select(MotionObservation).where(MotionObservation.survey_id == survey_id).order_by(MotionObservation.id)
        )
    ]
    recommendations = [
        r.record | {"approval_status": r.approval_status}
        for r in s.scalars(
            select(RecommendationRow).where(RecommendationRow.survey_id == survey_id).order_by(RecommendationRow.id)
        )
    ]

    conditions: list[dict] = []
    for run in s.scalars(
        select(ProcessingRun).where(ProcessingRun.survey_id == survey_id).order_by(ProcessingRun.created_at.desc())
    ):
        f = Path(run.run_dir) / "segment_conditions.jsonl"
        if f.is_file():
            conditions = [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
            break

    ids = {i.id: i.layer for i in (*defects, *assets, *hazards, *width)} | {
        r["recommendation_id"]: "recommendations" for r in recommendations
    }
    reviews = []
    if ids:
        for d in s.scalars(
            select(ReviewDecision).where(ReviewDecision.target_id.in_(list(ids))).order_by(ReviewDecision.created_at)
        ):
            reviews.append(
                {
                    "id": d.id,
                    "target_id": d.target_id,
                    "layer": ids[d.target_id],
                    "action": d.action,
                    "previous_status": d.previous_status,
                    "new_status": d.new_status,
                    "reviewer": names.get(d.reviewer_id),
                    "reviewer_role": d.reviewer_role,
                    "comment": d.comment,
                    "at": d.created_at.astimezone(UTC).isoformat(),
                }
            )
    jobs = [
        {
            "job_id": j.id,
            "status": j.status,
            "created_at": j.created_at.astimezone(UTC).isoformat(),
            "stages": [
                {k: v for k, v in st.items() if k in ("stage", "status", "reason", "run_id")} for st in (j.stages or [])
            ],
        }
        for j in s.scalars(
            select(ProcessingJob).where(ProcessingJob.survey_id == survey_id).order_by(ProcessingJob.created_at.desc())
        )
    ]
    return SurveyData(
        survey_id=sv.survey_id,
        data_status=sv.data_status,
        status=sv.status,
        package_sha256=sv.package_sha256,
        uploaded_at=sv.uploaded_at.astimezone(UTC).isoformat(),
        uploaded_by=names.get(sv.uploaded_by),
        capture_started_utc=cap.get("started_utc"),
        capture_ended_utc=cap.get("ended_utc"),
        device=f"{dev.get('manufacturer', '')} {dev.get('model', '')}".strip() or None,
        capture_app_version=dev.get("capture_app_version"),
        generated_utc=datetime.now(UTC).isoformat(timespec="seconds"),
        alignment=alignment,
        segments=segments,
        segment_conditions=conditions,
        defects=defects,
        assets=assets,
        hazards=hazards,
        width=width,
        motion=motion,
        assessments=assessments,
        recommendations=recommendations,
        reviews=reviews,
        jobs=jobs,
        bbox=[sv.min_lon, sv.min_lat, sv.max_lon, sv.max_lat] if sv.min_lon is not None else None,
    )
