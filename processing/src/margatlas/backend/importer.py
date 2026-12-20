"""Import pipeline outputs (contract JSONL records) into the database. Idempotent: rows are keyed by the
records' deterministic ids and upserted (merge); the full contract record is kept in ``record`` (JSON) next to
the indexed columns. Confidence and uncertainty quantities go to ``quality_measures`` as separate rows."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..contracts.alignment import AlignmentSummary
from ..contracts.assessment import HazardAssessment, InterventionRecommendation
from ..contracts.derived import HazardRecord, RoadSegment, WidthSample
from ..contracts.motion import MotionEvent
from ..contracts.positioning import ObjectLocation
from .models import (
    AssessmentRow,
    EvidenceFile,
    HazardRow,
    MotionObservation,
    ProcessingRun,
    QualityMeasure,
    RecommendationRow,
    RoadAlignment,
    RoadDefect,
    RoadSegmentRow,
    RoadsideAsset,
    WidthMeasurement,
)

DEFECTS = {"pothole", "longitudinal_crack", "transverse_crack", "alligator_crack"}


def _jsonl(p: Path, m):
    return [m.model_validate_json(x) for x in p.read_text().splitlines() if x.strip()] if p.is_file() else []


def _q(s: Session, table: str, rid: str, quantity: str, value, unit=None, method=None):
    if value is None:
        return
    s.execute(
        delete(QualityMeasure).where(
            QualityMeasure.record_table == table, QualityMeasure.record_id == rid, QualityMeasure.quantity == quantity
        )
    )
    s.add(
        QualityMeasure(
            record_table=table, record_id=rid, quantity=quantity, value=float(value), unit=unit, method=method
        )
    )


def _evidence(s: Session, survey_id: str, ev: list, record_id: str):
    for e in ev:
        s.merge(
            EvidenceFile(
                id=e.evidence_id,
                survey_id=survey_id,
                kind=e.kind.value if hasattr(e.kind, "value") else str(e.kind),
                package_path=e.path,
                frame_index=e.frame_index,
                t_start_ns=e.t_mono_start_ns,
                t_end_ns=e.t_mono_end_ns,
                record_id=e.record_id or record_id,
                reference=json.loads(e.model_dump_json()),
            )
        )


def _ll(geom):
    return (geom.coordinates[0], geom.coordinates[1]) if geom is not None else (None, None)


def import_stages(s: Session, survey_id: str, job_id: str | None, stages: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for st in stages:
        if st["status"] not in ("ran", "reused"):
            continue
        d = Path(st["run_dir"])
        rec = json.loads((d / "run.json").read_text())
        s.merge(
            ProcessingRun(
                run_id=rec["run_id"],
                survey_id=survey_id,
                job_id=job_id,
                module=rec["module"],
                status=rec.get("status", "succeeded"),
                run_record=rec,
                run_dir=str(d),
                created_at=datetime.now(UTC),
            )
        )
        s.flush()
        rid = rec["run_id"]
        name = st["stage"]
        if name == "align":
            summ = AlignmentSummary.model_validate_json((d / "alignment_summary.json").read_text())
            geo = json.loads((d / "segments.geojson").read_text()) if (d / "segments.geojson").is_file() else {}
            s.execute(delete(RoadAlignment).where(RoadAlignment.survey_id == survey_id, RoadAlignment.run_id == rid))
            s.add(
                RoadAlignment(
                    survey_id=survey_id,
                    run_id=rid,
                    length_m=summ.lengths_m.get("smoothed_geodesic_m"),
                    epsg=summ.local_crs_epsg,
                    geojson=geo,
                    summary=json.loads(summ.model_dump_json()),
                )
            )
            for seg in _jsonl(d / "road_segments.jsonl", RoadSegment):
                xs = [c[0] for c in seg.geometry.coordinates]
                ys = [c[1] for c in seg.geometry.coordinates]
                s.merge(
                    RoadSegmentRow(
                        id=seg.road_segment_id,
                        survey_id=survey_id,
                        run_id=rid,
                        chainage_start_m=seg.chainage_start_m,
                        chainage_end_m=seg.chainage_end_m,
                        geojson=json.loads(seg.geometry.model_dump_json()),
                        min_lon=min(xs),
                        min_lat=min(ys),
                        max_lon=max(xs),
                        max_lat=max(ys),
                    )
                )
                counts["road_segments"] = counts.get("road_segments", 0) + 1
        elif name == "width":
            for w in _jsonl(d / "width_samples.jsonl", WidthSample) + _jsonl(d / "width_profile.jsonl", WidthSample):
                lon, lat = _ll(w.position)
                s.merge(
                    WidthMeasurement(
                        id=w.width_sample_id,
                        survey_id=survey_id,
                        run_id=rid,
                        kind=w.measurement_kind,
                        chainage_m=w.chainage_m,
                        width_m=w.width_m,
                        width_sigma_m=w.width_uncertainty.value if w.width_uncertainty else None,
                        rejection_code=w.rejection_code,
                        lon=lon,
                        lat=lat,
                        record=json.loads(w.model_dump_json()),
                    )
                )
                _q(
                    s,
                    "width_measurements",
                    w.width_sample_id,
                    "width_sigma_m",
                    w.width_uncertainty.value if w.width_uncertainty else None,
                    "m",
                    w.width_uncertainty.method if w.width_uncertainty else None,
                )
                counts["width_measurements"] = counts.get("width_measurements", 0) + 1
        elif name == "geolocation":
            for o in _jsonl(d / "object_locations.jsonl", ObjectLocation):
                lon, lat = _ll(o.position)
                sig = o.position_uncertainty.value if o.position_uncertainty else None
                if o.class_label in DEFECTS:
                    s.merge(
                        RoadDefect(
                            id=o.object_location_id,
                            survey_id=survey_id,
                            run_id=rid,
                            defect_class=o.class_label,
                            status=o.status,
                            lon=lon,
                            lat=lat,
                            position_sigma_m=sig,
                            record=json.loads(o.model_dump_json()),
                        )
                    )
                    tbl = "road_defects"
                else:
                    s.merge(
                        RoadsideAsset(
                            id=o.object_location_id,
                            survey_id=survey_id,
                            run_id=rid,
                            asset_class=o.class_label,
                            status=o.status,
                            lon=lon,
                            lat=lat,
                            position_sigma_m=sig,
                            record=json.loads(o.model_dump_json()),
                        )
                    )
                    tbl = "roadside_assets"
                _q(s, tbl, o.object_location_id, "position_sigma_m", sig, "m")
                _q(s, tbl, o.object_location_id, "radius_95_m", o.radius_95_m, "m")
                _evidence(s, survey_id, o.evidence, o.object_location_id)
                counts[tbl] = counts.get(tbl, 0) + 1
        elif name == "motion":
            for e in _jsonl(d / "motion_events.jsonl", MotionEvent):
                lon, lat = _ll(e.vehicle_position)
                s.merge(
                    MotionObservation(
                        id=e.motion_event_id,
                        survey_id=survey_id,
                        run_id=rid,
                        candidate_type=e.candidate_type,
                        t_peak_mono_ns=e.t_peak_mono_ns,
                        speed_mps=e.speed_mps,
                        chainage_m=e.chainage_m,
                        lon=lon,
                        lat=lat,
                        position_sigma_m=e.vehicle_position_uncertainty.value
                        if e.vehicle_position_uncertainty
                        else None,
                        record=json.loads(e.model_dump_json()),
                    )
                )
                _evidence(s, survey_id, e.evidence, e.motion_event_id)
                counts["motion_observations"] = counts.get("motion_observations", 0) + 1
        elif name == "hazards":
            for h in _jsonl(d / "hazard_records.jsonl", HazardRecord):
                lon, lat = _ll(h.position)
                sig = h.position_uncertainty.value if h.position_uncertainty else None
                s.merge(
                    HazardRow(
                        id=h.hazard_id,
                        survey_id=survey_id,
                        run_id=rid,
                        hazard_type=h.hazard_type,
                        chainage_m=h.chainage_m,
                        detection_confidence=h.detection_confidence,
                        evidence_status=h.evidence_status,
                        review_priority_level=h.review_priority_level,
                        lon=lon,
                        lat=lat,
                        position_sigma_m=sig,
                        record=json.loads(h.model_dump_json()),
                    )
                )
                _q(
                    s,
                    "hazard_records",
                    h.hazard_id,
                    "detection_confidence",
                    h.detection_confidence,
                    None,
                    "M12 evidence fusion",
                )
                _q(s, "hazard_records", h.hazard_id, "position_sigma_m", sig, "m")
                _evidence(s, survey_id, h.evidence, h.hazard_id)
                counts["hazard_records"] = counts.get("hazard_records", 0) + 1
        elif name == "assessment":
            for a in _jsonl(d / "hazard_assessments.jsonl", HazardAssessment):
                s.merge(
                    AssessmentRow(
                        id=a.hazard_assessment_id,
                        survey_id=survey_id,
                        run_id=rid,
                        subject_id=a.subject_id,
                        severity_level=a.severity_level,
                        inspection_priority_level=a.inspection_priority_level,
                        record=json.loads(a.model_dump_json()),
                    )
                )
                _q(s, "hazard_assessments", a.hazard_assessment_id, "measurement_confidence", a.measurement_confidence)
                counts["hazard_assessments"] = counts.get("hazard_assessments", 0) + 1
            for r in _jsonl(d / "recommendations.jsonl", InterventionRecommendation):
                s.merge(
                    RecommendationRow(
                        id=r.recommendation_id,
                        survey_id=survey_id,
                        run_id=rid,
                        intervention=r.intervention,
                        approval_status=r.approval_status,
                        record=json.loads(r.model_dump_json()),
                    )
                )
                counts["recommendations"] = counts.get("recommendations", 0) + 1
    return counts
