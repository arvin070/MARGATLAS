"""M13 pipeline: hazard assessment, segment condition indicators and evidence-linked intervention recommendations.

Inputs: an M12 hazards run (it references the M04 alignment, M10 positioning, M11 motion and M08 width runs it
used); optional device calibration (focal length for pothole size); optional ReviewEvent JSONL (engineer
decisions: rejected hazards are excluded, confirmed ones are marked verified - nothing else is assumed verified).

Outputs: hazard_assessments.jsonl, segment_conditions.jsonl, recommendations.jsonl, assessment_summary.json,
rules.json (the exact rule table used), run.json.
"""

from __future__ import annotations

import csv
import json
import shutil
import tempfile
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .. import __version__
from ..calibration.workflow import load_device_calibration
from ..contracts.assessment import HazardAssessment, InterventionRecommendation, SegmentCondition
from ..contracts.capture import SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import HazardRecord, ReviewEvent, RoadSegment, VisualDetection, WidthSample
from ..contracts.motion import MotionEvent
from ..contracts.positioning import ObjectLocation
from ..contracts.tracking import ObjectTrack
from ..contracts.width import NarrowRoadSection
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .engine import Asset, EdgeBin, Segment, assess
from .rules import RULES, HazardIn

MODULE = "processing.assessment"
ASSET_CLASSES = {
    "streetlight",
    "bus_stop",
    "culvert",
    "drain",
    "signboard",
    "milestone",
    "guardrail",
    "pedestrian_crossing",
    "footpath",
    "road_shoulder",
}


def _jsonl(p: Path, m):
    return [m.model_validate_json(x) for x in p.read_text().splitlines() if x.strip()] if p.is_file() else []


def assess_survey(
    pkg: Path,
    hazards_run: Path,
    runs_dir: Path,
    *,
    device_cal: Path | None = None,
    review_events: Path | None = None,
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    pkg, runs_dir = Path(pkg), Path(runs_dir)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    hrec = json.loads((hazards_run / "run.json").read_text())
    if hrec.get("module") != "processing.hazards" or hrec["inputs"].get("manifest.json") != msha:
        raise ValueError(f"{hazards_run} is not an M12 hazards run of this package")
    base = hazards_run.parent
    ali = base / hrec["inputs"]["alignment_run"]
    pos = base / hrec["inputs"]["positioning_run"] if "positioning_run" in hrec["inputs"] else None
    mot = base / hrec["inputs"]["motion_run"] if "motion_run" in hrec["inputs"] else None
    wid = base / hrec["inputs"]["width_run"] if "width_run" in hrec["inputs"] else None
    hazards = _jsonl(hazards_run / "hazard_records.jsonl", HazardRecord)
    reviews = _jsonl(Path(review_events), ReviewEvent) if review_events else []
    decided = {}
    for r in sorted(reviews, key=lambda r: r.reviewed_utc):
        if r.target_contract == "margatlas.HazardRecord":
            decided[r.target_id] = r
    locs = {o.object_location_id: o for o in _jsonl(pos / "object_locations.jsonl", ObjectLocation)} if pos else {}
    tracks, dets = {}, {}
    if pos:
        prec = json.loads((pos / "run.json").read_text())
        trk = pos.parent / prec["inputs"]["tracking_run"]
        tracks = {t.object_track_id: t for t in _jsonl(trk / "object_tracks.jsonl", ObjectTrack)}
        trec = json.loads((trk / "run.json").read_text())
        for k, v in trec["inputs"].items():
            if k.startswith("detections_"):
                for name in ("detections.jsonl", "visual_detections.jsonl"):
                    for d in _jsonl(trk.parent / v / name, VisualDetection):
                        dets[d.detection_id] = d
    mevs = {e.motion_event_id: e for e in _jsonl(mot / "motion_events.jsonl", MotionEvent)} if mot else {}
    nrs = {n.narrow_section_id: n for n in _jsonl(wid / "narrow_sections.jsonl", NarrowRoadSection)} if wid else {}
    fx = None
    if device_cal is not None:
        fx = load_device_calibration(device_cal).intrinsics.fx_px
    # ---- hazards -> engine inputs
    hin = []
    excluded = []
    for h in hazards:
        rv = decided.get(h.hazard_id)
        if rv is not None and rv.action == "reject":
            excluded.append(h.hazard_id)
            continue
        hi = HazardIn(
            h.hazard_id,
            h.hazard_type,
            h.chainage_m,
            position=h.position.model_dump() if h.position else None,
            detection_confidence=h.detection_confidence,
            p_hit=h.expected_traversal_probability,
            road_width_m=h.road_width_m,
            verified=rv is not None and rv.action in ("confirm", "correct"),
            source_ids=[h.hazard_id] + list(h.source_record_ids),
            evidence=[e.model_dump() for e in h.evidence],
        )
        hi.model_unvalidated = QualityFlag.MODEL_UNVALIDATED in h.quality_flags
        for sid in h.source_record_ids:
            if sid in locs:
                o = locs[sid]
                hi.lateral = o.lateral_offset_m
                hi.range_m = o.median_range_m
                tr = tracks.get(o.object_track_id)
                if tr and fx and o.median_range_m and tr.best_evidence_detection_id in dets:
                    b = dets[tr.best_evidence_detection_id].bbox_px
                    hi.est_width_m = (b[2] - b[0]) * o.median_range_m / fx
            elif sid in mevs:
                e = mevs[sid]
                pk = e.features.get("peak_z_mps2")
                hi.imu_peak = None if pk is None else abs(pk)
                hi.mount = e.mount_quality
                hi.vib_index = e.features.get("mean_vib_index")
                hi.length_m = e.features.get("length_m")
            elif sid in nrs:
                n = nrs[sid]
                hi.min_width_m, hi.width_sigma_m, hi.narrow_kind, hi.reference_width_m = (
                    n.min_width_m,
                    n.min_width_uncertainty.value,
                    n.kind,
                    n.reference_width_m,
                )
        hin.append(hi)
    assets = []
    for o in locs.values():
        if o.class_label in ASSET_CLASSES and o.chainage_m is not None:
            assets.append(Asset(o.object_location_id, o.class_label, o.chainage_m))
    segs = [
        RoadSegment.model_validate_json(x) for x in (ali / "road_segments.jsonl").read_text().splitlines() if x.strip()
    ]
    segments = [Segment(s.road_segment_id, s.chainage_start_m, s.chainage_end_m) for s in segs]
    edges = []
    if wid:
        prof = [w for w in _jsonl(wid / "width_profile.jsonl", WidthSample)]
        rows = list(csv.DictReader(open(wid / "cross_sections.csv", newline="")))
        for s in segments:
            ws = [w.width_m for w in prof if w.width_m is not None and s.ch0 <= w.chainage_m < s.ch1]
            s.min_width_m = min(ws) if ws else None
            att = [w for w in prof if s.ch0 <= w.chainage_m < s.ch1]
            s.width_coverage = (sum(1 for w in att if w.width_m is not None) / len(att)) if att else 0.0
            s.paved_shoulder_seen = any(
                r.get("shoulder_status") == "paved_shoulder_detected"
                and r["chainage_m"]
                and s.ch0 <= float(r["chainage_m"]) < s.ch1
                for r in rows
            )
        bins = defaultdict(list)
        for r in rows:
            if r["chainage_m"]:
                bins[int(float(r["chainage_m"]) // 20)].append(r)
        for b, rs in sorted(bins.items()):
            irr = sum(1 for r in rs if r["code"] in ("edge_irregular_or_occluded", "boundary_discontinuity"))
            edges.append(EdgeBin(b * 20.0, b * 20.0 + 20.0, len(rs), irr, [r["id"] for r in rs if r["id"]][:20]))
    sp_rows = list(csv.DictReader(open(ali / "aligned_gnss.csv", newline="")))
    sc = np.array([float(r["chainage_m"]) if r["chainage_m"] else np.nan for r in sp_rows])
    sv = np.array([float(r["smoothed_speed_mps"]) if r["smoothed_speed_mps"] else np.nan for r in sp_rows])
    ok = ~np.isnan(sc) & ~np.isnan(sv)

    def speed_at(c):
        if ok.sum() < 2 or c < sc[ok].min() or c > sc[ok].max():
            return None
        return float(np.interp(c, sc[ok], sv[ok]))

    out, recs, segc = assess(
        hin, assets, segments, edges, speed_at, motion_covered=mot is not None, camera_available=pos is not None
    )
    pd = {"rules": [r["id"] for r in RULES], "reviews": len(reviews), "fx_known": fx is not None}
    extra = "|".join([hrec["run_id"]] + ([sha256_file(Path(review_events))] if review_events else []))
    run_id = run_id_for(msha, pd, MODULE, extra=extra)
    final = runs_dir / man.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(final)
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    try:
        synthetic = man.data_status == "synthetic"
        created = started.isoformat().replace("+00:00", "Z")

        def prov(ids):
            return {
                "data_status": "synthetic" if synthetic else "inferred",
                "producer_module": MODULE,
                "producer_version": __version__,
                "algorithm": "documented_rule_table",
                "algorithm_version": "0.1.0",
                "run_id": run_id,
                "input_ids": list(ids)[:50],
                "created_utc": created,
            }

        flags = [QualityFlag.SYNTHETIC_INPUT] if synthetic else []
        aid = {}
        for a in out:
            h = a["hazard"]
            subj = h.id if h.id.startswith("hzd_") else (h.source_ids[0] if h.source_ids else None)
            if subj is None:
                continue
            aid[id(a)] = derived_id("hza", man.survey_id, h.id)
        rec_objs = []
        for r in recs:
            tids = [aid[id(t)] for t in r["targets"] if id(t) in aid]
            if not tids or not r["evidence"]:
                continue
            rid = derived_id("irec", man.survey_id, r["intervention"], r["rule_id"], *tids)
            r["id"] = rid
            rec_objs.append(
                InterventionRecommendation(
                    recommendation_id=rid,
                    survey_id=man.survey_id,
                    intervention=r["intervention"],
                    rule_id=r["rule_id"],
                    rationale=r["rationale"],
                    target_ids=tids,
                    evidence_record_ids=list(dict.fromkeys(r["evidence"]))[:50],
                    chainage_start_m=r["ch0"],
                    chainage_end_m=r["ch1"],
                    inspection_priority_level=r["level"],
                    provenance=prov(tids),
                )
            )
        ass = []
        for a in out:
            if id(a) not in aid:
                continue
            h = a["hazard"]
            subj = h.id if h.id.startswith("hzd_") else h.source_ids[0]
            ev = [e for e in h.evidence][:20] or [
                {
                    "evidence_id": derived_id("evd", run_id, h.id),
                    "kind": "record",
                    "survey_id": man.survey_id,
                    "record_id": subj,
                }
            ]
            ass.append(
                HazardAssessment(
                    hazard_assessment_id=aid[id(a)],
                    survey_id=man.survey_id,
                    subject_id=subj,
                    subject_kind="hazard_record" if h.id.startswith("hzd_") else "edge_failure_candidate",
                    hazard_type=h.type,
                    category=a["category"],
                    position=h.position,
                    chainage_m=None if h.chainage is None else round(max(0.0, h.chainage), 2),
                    road_segment_id=h.segment_id,
                    severity_level=a["severity"],
                    severity_indicators=a["indicators"],
                    measurement_confidence=a["mconf"],
                    measurement_confidence_rationale=a["mwhy"],
                    detection_confidence=h.detection_confidence,
                    verification_status="engineer_confirmed" if h.verified else "pending_verification",
                    vulnerable_road_users=a["vru"],
                    inspection_priority_score=a["score"],
                    inspection_priority_level=a["level"],
                    inspection_priority_factors=a["factors"],
                    recommendation_ids=sorted({r["id"] for r in a["recs"] if "id" in r}),
                    rules_applied=a["rules"],
                    provenance=prov(h.source_ids),
                    quality_flags=flags,
                    evidence=ev,
                )
            )
        ass.sort(key=lambda x: (-x.inspection_priority_score, x.hazard_assessment_id))
        w.write_jsonl("hazard_assessments.jsonl", ass)
        w.write_jsonl("recommendations.jsonl", rec_objs)
        w.write_jsonl(
            "segment_conditions.jsonl",
            [
                SegmentCondition(
                    segment_condition_id=derived_id("sgc", man.survey_id, c["segment"].id),
                    survey_id=man.survey_id,
                    road_segment_id=c["segment"].id,
                    chainage_start_m=c["segment"].ch0,
                    chainage_end_m=c["segment"].ch1,
                    condition_band=c["band"],
                    indicators=c["indicators"],
                    data_coverage=c["coverage"],
                    provenance=prov([c["segment"].id]),
                    quality_flags=flags,
                )
                for c in segc
            ],
        )
        w.write_json("rules.json", RULES)
        w.write_json(
            "assessment_summary.json",
            {
                "survey_id": man.survey_id,
                "run_id": run_id,
                "data_status": "synthetic" if synthetic else "inferred",
                "assessments": len(ass),
                "by_severity": dict(Counter(a.severity_level for a in ass)),
                "by_priority": dict(Counter(a.inspection_priority_level for a in ass)),
                "recommendations": dict(Counter(r.intervention for r in rec_objs)),
                "excluded_rejected_by_engineer": excluded,
                "verified": sum(a.verification_status == "engineer_confirmed" for a in ass),
                "segments": dict(Counter(c["band"] for c in segc)),
                "notes": [
                    "severity, measurement confidence and detection confidence are separate fields",
                    "no crash probabilities, certified safety scores or speed limits are produced",
                    "all recommendations are pending engineer review; nothing is approved automatically",
                    "pothole size needs the device calibration (focal length); without it size is not assessable"
                    if fx is None
                    else "pothole size estimated from box width x range / focal length",
                ],
            },
        )
        w.finish(run_id, pd, {"manifest.json": msha, "hazards_run": hrec["run_id"]}, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
