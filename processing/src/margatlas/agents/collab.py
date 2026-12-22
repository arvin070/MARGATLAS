"""M23 collaboration workflow over the message bus and the shared survey context, on real engine outputs:

  Road Damage Agent        candidate defect (an M09 track of M06 detections, with frame evidence)  topic:defect.candidate
  Geospatial Intelligence  its M10 position (or "unavailable" with the reason)                       topic:defect.position
  Sensor Fusion Agent      M11 motion events near its chainage (supporting motion evidence, or none) topic:defect.motion
  Evidence Verification    consistency of the evidence (frames resolve, labels agree, position, motion) topic:defect.verified
  Uncertainty Assessment   reliability (scores, frames, position uncertainty, caution flags)          topic:defect.reliability
  Maintenance Planning     the M13 recommendation for it, or an inspection request; review request   topic:engineer.review

Every step writes a shared record whose lineage names the previous records, the evidence and the engine runs, so a
recommendation can be traced back to video frames. Nothing here measures: values are copied from engine records.
A missing vibration is never counted against a visual detection (the rider may have avoided the pothole).
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median

from ..contracts.agents import AgentEvidence
from ..contracts.common import DataStatus
from ..contracts.messaging import Lineage, MessageKind, Namespace
from .bus import Defer, MessageBus
from .shared import SharedStore

CAUTION = ("MODEL_UNVALIDATED", "SCALE_UNVERIFIED", "INTRINSICS_NOMINAL", "FRAME_CLOCK_UNVERIFIED", "EXTRAPOLATED")


def _jsonl(p: Path | None) -> list[dict]:
    if p is None or not Path(p).is_file():
        return []
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def _ds(statuses) -> DataStatus:
    s = set(statuses)
    if "synthetic" in s:
        return DataStatus.synthetic
    return DataStatus.inferred


def seed_context(store: SharedStore, survey_id: str, package: Path, plan_id: str, *, device_cal=None, mount_cal=None,
                 config: dict | None = None) -> dict:  # fmt: skip
    """The orchestrator's part: immutable references to raw data and calibrations, and the processing configuration."""
    ctx = store.context(survey_id, "master_survey_orchestrator")
    man = json.loads((package / "manifest.json").read_text())
    ds = DataStatus.synthetic if man.get("data_status") == "synthetic" else DataStatus.recorded
    n = 0
    for f in man.get("files", []):
        ctx.write(Namespace.raw_data, f["path"].replace("/", "__"), "file_reference",
                  {"path": f["path"], "role": f["role"], "sha256": f.get("sha256"), "survey_id": survey_id},
                  data_status=ds, lineage=Lineage(evidence=[AgentEvidence(kind="file", ref=f["path"],
                                                                          sha256=f.get("sha256"))]))  # fmt: skip
        n += 1
    for kind, p in (("device", device_cal), ("mount", mount_cal)):
        if p is not None and Path(p).is_file():
            rec = json.loads(Path(p).read_text())
            from ..package.validate import sha256_file

            ctx.write(Namespace.calibration, rec["calibration_id"], f"{kind}_calibration", rec,
                      data_status=DataStatus.recorded if ds is DataStatus.recorded else DataStatus.synthetic,
                      lineage=Lineage(evidence=[AgentEvidence(kind="file", ref=Path(p).name,
                                                              sha256=sha256_file(Path(p)))]))  # fmt: skip
    ctx.write(Namespace.configuration, plan_id, "processing_configuration", {"plan_id": plan_id, **(config or {})},
              data_status=DataStatus.inferred)  # fmt: skip
    return {"raw_files": n}


def register_workflow(bus: MessageBus, artefacts: dict[str, Path], package: Path) -> None:
    a = artefacts
    locs = _jsonl(a.get("positioning_run") and a["positioning_run"] / "object_locations.jsonl")
    motion = _jsonl(a.get("motion_run") and a["motion_run"] / "motion_events.jsonl")
    hazards = _jsonl(a.get("hazards_run") and a["hazards_run"] / "hazard_records.jsonl")
    assessments = _jsonl(a.get("assessment_run") and a["assessment_run"] / "hazard_assessments.jsonl")
    recs = _jsonl(a.get("assessment_run") and a["assessment_run"] / "recommendations.jsonl")

    def need(h, *keys):
        missing = [k for k in keys if h.ctx.get(k) is None]
        if missing:
            raise Defer(missing, f"waiting for {', '.join(missing)}")
        return [h.ctx.get(k) for k in keys]

    # ---------------------------------------------------------------- Geospatial Intelligence
    def geospatial(m, h):
        cand_key = m.payload["record_key"]
        (cand,) = need(h, cand_key)
        tid = cand.content["object_track_id"]
        loc = next((x for x in locs if x["object_track_id"] == tid or tid in x.get("merged_track_ids", [])), None)
        if loc is None or loc.get("status") != "resolved" or loc.get("position") is None:
            content = {"candidate": cand.record_id, "position": None, "survey_id": h.bus.survey_id,
                       "unavailable_reason": (loc or {}).get("unresolved_reason")
                       or "no M10 object location for this track (geolocation did not run or did not resolve it)"}  # fmt: skip
            runs = []
        else:
            content = {k: loc.get(k) for k in ("object_location_id", "position", "position_uncertainty", "radius_95_m",
                                               "chainage_m", "lateral_offset_m", "observations_used", "median_range_m",
                                               "duplicate_status", "quality_flags")}  # fmt: skip
            content |= {"candidate": cand.record_id, "survey_id": h.bus.survey_id}
            runs = [a["positioning_run"].name]
        rec = h.ctx.write(Namespace.geographic_estimates, f"pos_{cand.record_id}", "object_position", content,
                          data_status=cand.data_status, lineage=Lineage(inputs=[cand.key], engine_runs=runs),
                          source_message_id=m.message_id)  # fmt: skip
        h.publish(MessageKind.evidence_submission, "topic:defect.position",
                  {"record_key": rec.key, "record_type": rec.record_type, "content_sha256": rec.content_sha256,
                   "data_status": rec.data_status.value,
                   "summary": {"resolved": content.get("position") is not None, "radius_95_m": content.get("radius_95_m")}})  # fmt: skip

    # ---------------------------------------------------------------- Sensor Fusion (supporting motion evidence)
    def sensor_fusion(m, h):
        pos_key = m.payload["record_key"]
        (pos,) = need(h, pos_key)
        cand = h.ctx.latest(Namespace.visual_observations, pos.content["candidate"])
        ch = pos.content.get("chainage_m")
        if ch is None:
            ch = cand.content.get("chainage_m")
        win = max(5.0, float(pos.content.get("radius_95_m") or 0.0))
        near = [
            e for e in motion if ch is not None and e.get("chainage_m") is not None and abs(e["chainage_m"] - ch) <= win
        ]
        content = {"candidate": cand.record_id, "survey_id": h.bus.survey_id, "chainage_m": ch, "window_m": win,
                   "motion_event_ids": [e["motion_event_id"] for e in near],
                   "events": [{k: e.get(k) for k in ("motion_event_id", "candidate_type", "chainage_m",
                                                     "chainage_uncertainty_m", "rule_scores")} for e in near],
                   "status": "supporting_event" if near else ("no_event_observed" if ch is not None else "unavailable"),
                   "note": None if near else "absence of vibration does not contradict a visual defect "
                   "(the vehicle may have avoided it)"}  # fmt: skip
        rec = h.ctx.write(Namespace.motion_events, f"motion_{cand.record_id}", "motion_evidence", content,
                          data_status=cand.data_status,
                          lineage=Lineage(inputs=[pos.key, cand.key],
                                          engine_runs=[a["motion_run"].name] if "motion_run" in a else []),
                          source_message_id=m.message_id)  # fmt: skip
        h.publish(MessageKind.evidence_submission, "topic:defect.motion",
                  {"record_key": rec.key, "record_type": rec.record_type, "content_sha256": rec.content_sha256,
                   "data_status": rec.data_status.value, "summary": {"status": content["status"]}})  # fmt: skip

    # ---------------------------------------------------------------- Evidence Verification
    def verification(m, h):
        (mot,) = need(h, m.payload["record_key"])
        cand_key = next(k for k in mot.lineage.inputs if k.startswith("visual_observations/"))
        pos_key = next(k for k in mot.lineage.inputs if k.startswith("geographic_estimates/"))
        cand, pos = need(h, cand_key, pos_key)
        from ..package.validate import sha256_file

        root = Path(package).resolve()
        bad, hashed = [], {}
        for e in cand.content["evidence"]:
            p = (root / e["path"]).resolve()
            if not p.is_relative_to(root) or not p.is_file():
                bad.append(f"{e['path']}: missing")
            elif e.get("file_sha256"):
                hashed.setdefault(p, sha256_file(p))
                if hashed[p] != e["file_sha256"]:
                    bad.append(f"{e['path']}: SHA-256 mismatch")
        labels = sorted(set(cand.content["class_labels"]))
        checks = [
            {"check": "frame_evidence_resolves", "result": "pass" if not bad else "fail", "detail": bad[:5]},
            {"check": "classification_agrees", "result": "pass" if len(labels) == 1 else "conflict", "detail": labels},
            {"check": "position_available", "result": "pass" if pos.content.get("position") else "unavailable",
             "detail": pos.content.get("unavailable_reason") or pos.content.get("radius_95_m")},
            {"check": "motion_correspondence", "result": mot.content["status"], "detail": mot.content.get("note")},
        ]  # fmt: skip
        if bad:
            verdict = "invalid_evidence"
        elif len(labels) > 1:
            verdict = "conflicting"
        elif not pos.content.get("position"):
            verdict = "insufficient_position"
        else:
            verdict = "consistent"
        loc_id = pos.content.get("object_location_id")
        hz_ids = [x["hazard_id"] for x in hazards if loc_id and loc_id in x.get("source_record_ids", [])]
        m24 = [h.ctx.latest(Namespace.verification, i) for i in hz_ids]
        m24 = [{"hazard_id": r.record_id, "prediction_status": r.content["prediction_status"],
                "decision": r.content["decision"], "record_key": r.key} for r in m24 if r is not None]  # fmt: skip
        rec = h.ctx.write(Namespace.verification, f"ver_{cand.record_id}", "evidence_consistency",
                          {"candidate": cand.record_id, "survey_id": h.bus.survey_id, "verdict": verdict,
                           "checks": checks, "model_prediction_only": True, "m24_hazard_verification": m24},
                          data_status=cand.data_status, lineage=Lineage(inputs=[cand.key, pos.key, mot.key]),
                          source_message_id=m.message_id)  # fmt: skip
        if len(labels) > 1:
            h.publish(MessageKind.conflict_report, "topic:defect.conflicts",
                      {"record_keys": [cand.key, rec.key], "conflict_type": "classification",
                       "description": f"frames of one track were classified as {', '.join(labels)}"})  # fmt: skip
        h.publish(MessageKind.evidence_submission, "topic:defect.verified",
                  {"record_key": rec.key, "record_type": rec.record_type, "content_sha256": rec.content_sha256,
                   "data_status": rec.data_status.value, "summary": {"verdict": verdict}})  # fmt: skip

    # ---------------------------------------------------------------- Uncertainty Assessment
    def uncertainty(m, h):
        (ver,) = need(h, m.payload["record_key"])
        cand_key, pos_key = ver.lineage.inputs[0], ver.lineage.inputs[1]
        cand, pos = need(h, cand_key, pos_key)
        sc = cand.content["scores"]
        flags = sorted(set(cand.content.get("quality_flags", [])) | set(pos.content.get("quality_flags") or []))
        content = {
            "candidate": cand.record_id, "survey_id": h.bus.survey_id,
            "detection_confidence": {"min": min(sc), "median": median(sc), "max": max(sc), "frames": len(sc)},
            "location_uncertainty": {"position_uncertainty": pos.content.get("position_uncertainty"),
                                     "radius_95_m": pos.content.get("radius_95_m")},
            "measurement_uncertainty": None, "measurement_unavailable_reason": "no dimension of this defect is measured",
            "caution_flags": [f for f in flags if f in CAUTION],
            "reliability_note": "detection confidence is the model's score, not an accuracy; location uncertainty "
            "is from the M10 covariance",
        }  # fmt: skip
        rec = h.ctx.write(Namespace.uncertainty, f"unc_{cand.record_id}", "reliability", content,
                          data_status=cand.data_status, lineage=Lineage(inputs=[ver.key, cand.key, pos.key]),
                          source_message_id=m.message_id)  # fmt: skip
        h.publish(MessageKind.evidence_submission, "topic:defect.reliability",
                  {"record_key": rec.key, "record_type": rec.record_type, "content_sha256": rec.content_sha256,
                   "data_status": rec.data_status.value, "summary": {"caution_flags": content["caution_flags"]}})  # fmt: skip

    # ---------------------------------------------------------------- Maintenance Planning
    def planning(m, h):
        (unc,) = need(h, m.payload["record_key"])
        ver_key = unc.lineage.inputs[0]
        (ver,) = need(h, ver_key)
        cand_key, pos_key = ver.lineage.inputs[0], ver.lineage.inputs[1]
        cand, pos = need(h, cand_key, pos_key)
        loc_id = pos.content.get("object_location_id")
        hz = [x for x in hazards if loc_id and loc_id in x.get("source_record_ids", [])]
        hza = [x for x in assessments if x.get("subject_id") in {y["hazard_id"] for y in hz}]
        rr = [x for x in recs if set(x.get("target_ids", [])) & {y["hazard_assessment_id"] for y in hza}]
        content = {"candidate": cand.record_id, "survey_id": h.bus.survey_id, "verdict": ver.content["verdict"],
                   "hazard_ids": [x["hazard_id"] for x in hz],
                   "assessment": [{k: x.get(k) for k in ("hazard_assessment_id", "inspection_priority_level",
                                                         "severity_level")} for x in hza],
                   "m13_recommendations": [{k: x.get(k) for k in ("recommendation_id", "intervention", "rule_id",
                                                                  "approval_status")} for x in rr],
                   "inspection_request": None if rr else "surface_repair_inspection",
                   "approval_status": "pending_engineer_review"}  # fmt: skip
        if not rr:
            content["note"] = "no M13 recommendation targets this candidate; an inspection is requested, not a repair"
        rec = h.ctx.write(Namespace.recommendations, f"rec_{cand.record_id}", "inspection_recommendation", content,
                          data_status=cand.data_status, lineage=Lineage(inputs=[unc.key, ver.key, cand.key, pos.key],
                          engine_runs=[a[k].name for k in ("hazards_run", "assessment_run") if k in a]),
                          source_message_id=m.message_id)  # fmt: skip
        reasons = [f"evidence verdict: {ver.content['verdict']}", "agents never approve maintenance"]
        reasons += [f"caution: {f}" for f in unc.content["caution_flags"]]
        h.publish(MessageKind.review_request, "topic:engineer.review", {"record_key": rec.key, "reasons": reasons})

    bus.subscribe("topic:defect.candidate", "geospatial_intelligence", geospatial)
    bus.subscribe("topic:defect.position", "sensor_fusion", sensor_fusion)
    bus.subscribe("topic:defect.motion", "evidence_verification", verification)
    bus.subscribe("topic:defect.verified", "uncertainty_assessment", uncertainty)
    bus.subscribe("topic:defect.reliability", "maintenance_planning", planning)


def publish_candidates(bus: MessageBus, artefacts: dict[str, Path]) -> list[str]:
    """The Road Damage Agent's part: one candidate per confirmed M09 track of its detections."""
    a = artefacts
    if "damage_detection_run" not in a or "tracking_run" not in a:
        return []
    dets = {d["detection_id"]: d for d in _jsonl(a["damage_detection_run"] / "detections.jsonl")}
    ctx = bus.context.as_principal("road_damage")
    keys = []
    for t in _jsonl(a["tracking_run"] / "object_tracks.jsonl"):
        if t.get("category") != "defect" or t.get("track_state") != "confirmed":
            continue
        ds = [dets[i] for i in t.get("detection_ids", []) if i in dets]
        if not ds:
            continue
        content = {
            "object_track_id": t["object_track_id"], "survey_id": bus.survey_id,
            "detection_ids": [d["detection_id"] for d in ds], "class_labels": [d["class_label"] for d in ds],
            "scores": [d["score"] for d in ds], "frames": [d["frame_index"] for d in ds],
            "evidence": [e for d in ds for e in d.get("evidence", [])][:50],
            "quality_flags": sorted({f for d in ds for f in d.get("quality_flags", [])}),
            "chainage_m": t.get("chainage_m"),
        }  # fmt: skip
        rec = ctx.write(Namespace.visual_observations, f"cand_{t['object_track_id']}", "candidate_defect", content,
                        data_status=_ds(d["provenance"]["data_status"] for d in ds),
                        lineage=Lineage(evidence=[AgentEvidence(kind="record", ref=d["detection_id"]) for d in ds][:50],
                                        engine_runs=[a["damage_detection_run"].name, a["tracking_run"].name]))  # fmt: skip
        bus.send("road_damage", MessageKind.evidence_submission, "topic:defect.candidate",
                 {"record_key": rec.key, "record_type": rec.record_type, "content_sha256": rec.content_sha256,
                  "data_status": rec.data_status.value, "summary": {"frames": len(ds),
                                                                    "class_labels": sorted(set(content["class_labels"]))}},
                 evidence=[AgentEvidence(kind="record", ref=d["detection_id"]) for d in ds][:20],
                 correlation_id=rec.record_id)  # fmt: skip
        keys.append(rec.key)
    return keys


def share_verification(store: SharedStore, survey_id: str, artefacts: dict[str, Path]) -> int:
    """M24 verification records into the shared context (Evidence Verification Agent's namespace)."""
    d = artefacts.get("verification_run")
    if d is None:
        return 0
    ctx = store.context(survey_id, "evidence_verification")
    n = 0
    for r in _jsonl(Path(d) / "verification_records.jsonl"):
        ctx.write(Namespace.verification, r["hazard_id"], "hazard_verification", r,
                  data_status=r["data_status"], lineage=Lineage(engine_runs=[Path(d).name]))  # fmt: skip
        n += 1
    return n


def run_collaboration(store: SharedStore, survey_id: str, plan_id: str, package: Path, artefacts: dict[str, Path],
                      *, device_cal=None, mount_cal=None, config: dict | None = None) -> dict:  # fmt: skip
    seed = seed_context(store, survey_id, package, plan_id, device_cal=device_cal, mount_cal=mount_cal, config=config)
    bus = MessageBus(store, survey_id, plan_id)
    register_workflow(bus, artefacts, package)
    reviews: list[str] = []
    bus.subscribe("topic:engineer.review", "system", lambda m, h: reviews.append(m.payload["record_key"]))
    shared_ver = share_verification(store, survey_id, artefacts)
    cands = publish_candidates(bus, artefacts)
    missing = bus.drain()
    ctx = store.context(survey_id, "system")
    return {
        "seed": seed,
        "verification_records": shared_ver,
        "candidates": len(cands),
        "records": {ns.value: len(ctx.list(ns)) for ns in Namespace},
        "messages": len(bus.messages()),
        "review_requests": reviews,
        "conflicts": len(bus.messages(MessageKind.conflict_report)),
        "validation_failures": len(bus.messages(MessageKind.validation_failure)),
        "missing_information": missing,
        "stats": bus.stats,
    }
