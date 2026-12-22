"""M24 evidence verification engine (pure functions over M06-M13 records; no I/O).

For one hazard (M12 HazardRecord) each factor's evidence is classified as supporting, conflicting, missing,
insufficient or invalid, with the reason. The rules, in brief:

* **Visual** (factors 1-3): model scores, multi-frame consistency and class agreement inside the M09 track. Repeated
  detections of one object (frames of a track, tracks merged by M10) are correlated: they count as ONE independent
  visual observation, never as many.
* **Location** (4): M10 resolved position with its 95 % radius; unresolved ranges, large radii and poor GNSS are
  insufficient or missing, never filled in.
* **Calibration** (5): missing calibration means no camera geometry; nominal intrinsics or an unverified scale keep
  dimensions unavailable.
* **Motion** (6): a matched IMU event supports; no event while the wheels probably missed the object (M12 traversal
  probability < 0.5) is *missing*, not conflicting (the rider avoided it); no event although a wheel probably crossed
  it is a weak conflict. **Vibration alone never confirms a defect** (``vibration_only_unconfirmed``).
* **Road geometry** (7): the object's lateral offset must lie inside the measured carriageway (plus a margin).
* **History** (8): confirmed / probable M17 matches support; uncertain matches are insufficient and are not used.
* **Human review** (9): only engineers' ReviewEvents set ``engineer_status``; model evidence never does.
* **Evidence integrity** (0): evidence files must exist in the package with matching SHA-256, otherwise invalid.

Decision: invalid evidence -> ``rejected_invalid_evidence``; supported and conflict-free -> ``accepted_as_candidate``
(still only a candidate for engineer review); everything else -> ``escalated_for_review``.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from statistics import median

from ..contracts.common import _b32
from ..contracts.verification import EvidenceAssessment, VerificationRecord

CHI2_2D_95 = 5.991


@dataclass(frozen=True)
class VerificationParams:
    """Screening parameters (design choices, documented in docs/VERIFICATION.md; not calibrated on field data)."""

    min_median_score: float = 0.5
    min_frames: int = 2
    max_radius_95_m: float = 10.0
    lateral_margin_m: float = 1.0
    traversal_conflict_p: float = 0.5
    max_merge_distance_m: float = 15.0


@dataclass
class Inputs:
    survey_id: str
    data_status: str
    tracks: dict[str, dict] = field(default_factory=dict)
    detections: dict[str, dict] = field(default_factory=dict)
    locations: dict[str, dict] = field(default_factory=dict)
    motion: dict[str, dict] = field(default_factory=dict)
    width_profile: list[dict] = field(default_factory=list)
    assessments_by_subject: dict[str, dict] = field(default_factory=dict)
    reviews: list[dict] = field(default_factory=list)
    history: dict[str, dict] = field(default_factory=dict)  # hazard id -> {"match_class", "reference_record_id"}
    history_available: bool = False
    calibration: dict = field(default_factory=dict)  # {"device": status, "mount": status}
    evidence_check: Callable[[dict], str | None] | None = None  # None = ok, else the problem
    params: VerificationParams = field(default_factory=VerificationParams)


def _ea(factor, cls, why, ids=(), values=None, independent=False) -> EvidenceAssessment:
    return EvidenceAssessment(factor=factor, classification=cls, explanation=why, source_ids=list(ids),
                              values=values or {}, counts_as_independent=independent)  # fmt: skip


def _visual(h: dict, x: Inputs):
    loc = next((x.locations[i] for i in h["source_record_ids"] if i in x.locations), None)
    tids = [i for i in h["source_record_ids"] if i in x.tracks]
    if loc:
        tids = list(dict.fromkeys([loc["object_track_id"], *loc.get("merged_track_ids", []), *tids]))
    tracks = [x.tracks[t] for t in tids if t in x.tracks]
    dets = [x.detections[d] for t in tracks for d in t.get("detection_ids", []) if d in x.detections]
    return loc, tracks, dets


def assess(h: dict, x: Inputs) -> list[EvidenceAssessment]:
    p = x.params
    out: list[EvidenceAssessment] = []
    loc, tracks, dets = _visual(h, x)
    visual = bool(tracks)

    # 0 evidence integrity
    if x.evidence_check is not None:
        probs = [pr for e in h.get("evidence", []) if (pr := x.evidence_check(e))]
        probs += [pr for d in dets[:50] for e in d.get("evidence", []) if (pr := x.evidence_check(e))]
        if probs:
            out.append(
                _ea(
                    "evidence_integrity",
                    "invalid",
                    "evidence files do not verify: " + "; ".join(sorted(set(probs))[:3]),
                )
            )
        else:
            out.append(_ea("evidence_integrity", "supporting", "every evidence file exists in the package; stored SHA-256 values match"))  # fmt: skip

    # 1 detection confidence
    if not visual:
        out.append(_ea("detection_confidence", "missing", "no camera detection is linked to this hazard"))
    else:
        sc = [d["score"] for d in dets] or [t.get("aggregated_score", 0.0) for t in tracks]
        med = median(sc)
        flags = {f for d in dets for f in d.get("quality_flags", [])}
        note = " (model not validated on MARGATLAS footage)" if "MODEL_UNVALIDATED" in flags else ""
        cls = "supporting" if med >= p.min_median_score else "insufficient"
        out.append(_ea("detection_confidence", cls, f"median model score {med:.2f} over {len(sc)} detections vs "
                       f"screening threshold {p.min_median_score}{note}; a score is not an accuracy",
                       [d["detection_id"] for d in dets][:20], {"median": med, "min": min(sc), "max": max(sc)},
                       independent=cls == "supporting"))  # fmt: skip

    # 2 multi-frame consistency (and classification agreement)
    if visual:
        frames = sorted({d["frame_index"] for d in dets}) or [0] * sum(t.get("frames_observed", 1) for t in tracks)
        labels = sorted(
            {d["class_label"] for d in dets} | {t.get("class_label") for t in tracks if t.get("class_label")}
        )
        states = {t.get("track_state") for t in tracks}
        if len(labels) > 1:
            out.append(_ea("multi_frame_consistency", "conflicting", f"frames of the same object were classified as "
                           f"{', '.join(labels)}", [t["object_track_id"] for t in tracks], {"labels": labels}))  # fmt: skip
        elif len(frames) >= p.min_frames and "confirmed" in states:
            out.append(_ea("multi_frame_consistency", "supporting", f"seen in {len(frames)} frames as {labels[0]}; "
                           "track confirmed", [t["object_track_id"] for t in tracks], {"frames": len(frames)}))  # fmt: skip
        else:
            out.append(_ea("multi_frame_consistency", "insufficient", f"seen in {len(frames)} frame(s); track "
                           f"{', '.join(sorted(s for s in states if s))}: single-view detections are not verified",
                           [t["object_track_id"] for t in tracks], {"frames": len(frames)}))  # fmt: skip
        dup = sum(len(t.get("duplicate_detection_ids", [])) for t in tracks)
        out.append(_ea("repeated_detections", "supporting" if len(dets) > 1 else "insufficient",
                       f"{len(dets)} detections ({dup} same-frame duplicates) in {len(tracks)} track(s) merged into one "
                       "object: correlated, counted as ONE independent visual observation",
                       [t["object_track_id"] for t in tracks], {"detections": len(dets), "tracks": len(tracks)}))  # fmt: skip
    else:
        out.append(_ea("multi_frame_consistency", "missing", "no camera track"))
        out.append(_ea("repeated_detections", "missing", "no camera detections"))

    # 4 location
    if loc is None:
        why = "position from the vehicle (phone) track, not the object" if h.get("position_status") == "vehicle_position" \
            else "no object location (M10) for this hazard"  # fmt: skip
        cls = "insufficient" if h.get("position") else "missing"
        out.append(_ea("location", cls, why, values={"position_status": h.get("position_status")}))
    elif loc.get("status") != "resolved" or loc.get("radius_95_m") is None:
        out.append(_ea("location", "missing", f"object position unresolved: {loc.get('unresolved_reason') or 'no usable range'}",
                       [loc["object_location_id"]]))  # fmt: skip
    else:
        r = float(loc["radius_95_m"])
        poor = sorted({f for f in loc.get("quality_flags", []) if f in ("GNSS_LOW_ACCURACY", "GNSS_GAP")})
        if poor:
            out.append(_ea("location", "insufficient", f"poor GNSS ({', '.join(poor)}): 95 % radius {r:.1f} m",
                           [loc["object_location_id"]], {"radius_95_m": r}))  # fmt: skip
        elif r > p.max_radius_95_m:
            out.append(_ea("location", "insufficient", f"95 % radius {r:.1f} m exceeds {p.max_radius_95_m} m: too "
                           "uncertain to locate for inspection", [loc["object_location_id"]], {"radius_95_m": r}))  # fmt: skip
        else:
            out.append(_ea("location", "supporting", f"camera-ray position, 95 % radius {r:.1f} m from "
                           f"{loc.get('observations_used')} observations", [loc["object_location_id"]],
                           {"radius_95_m": r, "median_range_m": loc.get("median_range_m")}))  # fmt: skip

    # 5 calibration
    dev, mnt = x.calibration.get("device", "missing"), x.calibration.get("mount", "missing")
    if not visual:
        out.append(_ea("calibration", "missing", "not applicable without camera evidence"))
    elif dev != "valid" or mnt != "valid":
        out.append(_ea("calibration", "missing", f"device calibration {dev}, mount calibration {mnt}: no camera "
                       "geometry, so no object position or dimensions"))  # fmt: skip
    else:
        flags = {f for d in dets for f in d.get("quality_flags", [])} | set((loc or {}).get("quality_flags", []))
        weak = sorted(flags & {"INTRINSICS_NOMINAL", "INTRINSICS_UNKNOWN", "SCALE_UNVERIFIED", "MOUNT_UNCALIBRATED"})
        if weak:
            out.append(_ea("calibration", "insufficient", f"calibration present but {', '.join(weak)}: positions are "
                           "usable for review; dimensions stay unavailable", values={"flags": weak}))  # fmt: skip
        else:
            out.append(_ea("calibration", "supporting", "device and mount calibrations valid with a verified scale"))

    # 6 motion correspondence
    mev = [x.motion[i] for i in h["source_record_ids"] if i in x.motion]
    p_hit = h.get("expected_traversal_probability")
    imu_avail = "imu" in (h.get("modalities_available") or [])
    if mev:
        out.append(_ea("motion_correspondence", "supporting" if visual else "insufficient",
                       f"{len(mev)} IMU event(s) at the hazard" + ("" if visual else
                       "; vibration alone never confirms a defect (could be a joint, hump or bump)"),
                       [e["motion_event_id"] for e in mev], {"p_hit": p_hit}, independent=True))  # fmt: skip
    elif not imu_avail:
        out.append(_ea("motion_correspondence", "missing", "no usable IMU evidence for this survey"))
    elif p_hit is not None and p_hit < p.traversal_conflict_p:
        out.append(_ea("motion_correspondence", "missing", f"no IMU event, but a wheel probably missed it (P_hit "
                       f"{p_hit:.2f}): consistent with the rider avoiding the defect; not counted against it",
                       values={"p_hit": p_hit}))  # fmt: skip
    else:
        out.append(_ea("motion_correspondence", "conflicting", f"no IMU event although a wheel probably crossed it "
                       f"(P_hit {p_hit if p_hit is not None else 'unknown'}): weak conflict, needs review",
                       values={"p_hit": p_hit}))  # fmt: skip

    # 7 road geometry
    lat = (loc or {}).get("lateral_offset_m")
    ch = h.get("chainage_m")
    w = None
    if ch is not None and x.width_profile:
        near = min(x.width_profile, key=lambda b: abs(float(b.get("chainage_m", 0)) - ch))
        w = near.get("width_m") if abs(float(near.get("chainage_m", 0)) - ch) <= 25 else None
    if lat is None or w is None:
        out.append(
            _ea("road_geometry", "missing", "no measured carriageway width or object lateral offset at this chainage")
        )
    elif abs(lat) <= w / 2 + p.lateral_margin_m:
        out.append(_ea("road_geometry", "supporting", f"lateral offset {lat:.1f} m inside the measured {w:.1f} m "
                       "carriageway", values={"lateral_offset_m": lat, "width_m": w}))  # fmt: skip
    else:
        out.append(_ea("road_geometry", "conflicting", f"lateral offset {lat:.1f} m lies outside the measured "
                       f"{w:.1f} m carriageway (+{p.lateral_margin_m} m)", values={"lateral_offset_m": lat, "width_m": w}))  # fmt: skip

    # 8 history
    hm = x.history.get(h["hazard_id"])
    if hm is None:
        out.append(_ea("history", "missing", "no earlier survey compared" if not x.history_available
                       else "no match in the earlier survey (not evidence of absence)"))  # fmt: skip
    elif hm.get("match_class") in ("confirmed", "probable"):
        out.append(_ea("history", "supporting", f"{hm['match_class']} match with {hm.get('reference_record_id')} in an "
                       "earlier survey", [hm.get("reference_record_id") or ""], independent=True))  # fmt: skip
    else:
        out.append(_ea("history", "insufficient", "uncertain historical match: not used as evidence",
                       [hm.get("reference_record_id") or ""]))  # fmt: skip

    # 9 human review
    ids = {h["hazard_id"], *h["source_record_ids"]}
    rv = sorted((r for r in x.reviews if r.get("target_id") in ids and r.get("action") != "comment"),
                key=lambda r: r["reviewed_utc"])  # fmt: skip
    if not rv:
        out.append(_ea("human_review", "missing", "not reviewed by an engineer"))
    else:
        last = rv[-1]
        cls = {"confirmed": "supporting", "corrected": "supporting", "rejected": "conflicting"}.get(
            last["new_status"], "insufficient"
        )
        out.append(_ea("human_review", cls, f"engineer {last['action']} ({last['new_status']})",
                       [r["review_event_id"] for r in rv], {"status": last["new_status"]}))  # fmt: skip
    return out


def verdict(h: dict, ev: list[EvidenceAssessment]) -> tuple[str, str, list[str]]:
    c = {e.factor: e.classification for e in ev}
    model = [e for e in ev if e.factor != "human_review"]
    why: list[str] = []
    if any(e.classification == "invalid" for e in model):
        return "invalid", "rejected_invalid_evidence", [e.explanation for e in model if e.classification == "invalid"]
    visual = c.get("detection_confidence") not in (None, "missing")
    if (
        not visual
        and c.get("motion_correspondence") in ("supporting", "insufficient")
        and h.get("evidence_status") == "imu_only"
    ):
        return (
            "vibration_only_unconfirmed",
            "escalated_for_review",
            ["vibration without visual confirmation: never confirmed by MARGATLAS; site inspection needed"],
        )
    conflicts = [e for e in model if e.classification == "conflicting"]
    if conflicts:
        return "conflicting", "escalated_for_review", [f"conflict ({e.factor}): {e.explanation}" for e in conflicts]
    core = ("detection_confidence", "multi_frame_consistency", "location")
    if all(c.get(f) == "supporting" for f in core):
        why.append("visual detection consistent over frames and located with a usable uncertainty")
        return "supported", "accepted_as_candidate", why
    gaps = [f"{f}: {c.get(f)}" for f in core if c.get(f) != "supporting"]
    if not visual and h.get("evidence_status") == "geometry_only":
        gaps = ["geometry evidence only (M08 width)"]
    return "insufficient", "escalated_for_review", ["insufficient evidence: " + "; ".join(gaps)]


def _vid(survey: str, hazard: str) -> str:
    return "hvr_" + _b32(hashlib.sha256(f"{survey}|{hazard}|verification".encode()).digest())


def verify(hazards: list[dict], x: Inputs, created_utc) -> list[VerificationRecord]:
    recs = []
    for h in hazards:
        ev = assess(h, x)
        status, decision, why = verdict(h, ev)
        loc, tracks, dets = _visual(h, x)
        rv = next(e for e in ev if e.factor == "human_review")
        eng = rv.values.get("status", "unreviewed") if rv.classification != "missing" else "unreviewed"
        indep = {"camera": int(any(e.factor == "detection_confidence" and e.counts_as_independent for e in ev)),
                 "imu": int(any(e.factor == "motion_correspondence" and e.counts_as_independent and e.source_ids for e in ev)),
                 "geometry": int(h.get("evidence_status") == "geometry_only"),
                 "history": int(any(e.factor == "history" and e.counts_as_independent for e in ev))}  # fmt: skip
        sc = [d["score"] for d in dets]
        loc_unc = None
        loc_why = None
        if loc and loc.get("status") == "resolved" and loc.get("radius_95_m") is not None:
            loc_unc = {"radius_95_m": loc["radius_95_m"], "position_uncertainty": loc.get("position_uncertainty"),
                       "source": "M10 covariance (correlated pose error floor)"}  # fmt: skip
        elif h.get("position_uncertainty"):
            loc_unc = {"position_uncertainty": h["position_uncertainty"], "source": f"M12 ({h.get('position_status')})"}
        else:
            loc_why = "no position could be estimated"
        meas, meas_why = None, "no dimension of this hazard is measured"
        if h.get("evidence_status") == "geometry_only" and h.get("road_width_m"):
            meas = {"min_width_m": h["road_width_m"], "position_uncertainty": h.get("position_uncertainty"),
                    "source": "M08 width with its uncertainty"}  # fmt: skip
            meas_why = None
        a = x.assessments_by_subject.get(h["hazard_id"])
        sev = ({"severity_level": a.get("severity_level"), "inspection_priority_level": a.get("inspection_priority_level"),
                "basis": "M13 screening rules; not an engineering rating"} if a else None)  # fmt: skip
        recs.append(VerificationRecord(
            verification_id=_vid(x.survey_id, h["hazard_id"]), survey_id=x.survey_id, hazard_id=h["hazard_id"],
            hazard_type=h["hazard_type"], evidence=ev, prediction_status=status, decision=decision,
            engineer_status=eng, engineer_review_ids=rv.source_ids if eng != "unreviewed" else [],
            independent_observations=indep,
            detection_confidence={"fused_belief_m12": h.get("detection_confidence"),
                                  "model_score_median": median(sc) if sc else None, "frames": len(sc),
                                  "note": "belief that the hazard exists; not position accuracy"},
            location_uncertainty=loc_unc, location_unavailable_reason=loc_why,
            measurement_uncertainty=meas, measurement_unavailable_reason=meas_why, engineering_severity=sev,
            rationale=why, data_status="synthetic" if x.data_status == "synthetic" else "inferred",
            created_utc=created_utc,
        ))  # fmt: skip
    return dedupe(recs, hazards, x.params)


def _sigma(h: dict) -> float | None:
    u = h.get("position_uncertainty")
    if not u or not h.get("position"):
        return None
    v = float(u["value"])
    return v / 2.4477 if u.get("kind") == "accuracy_radius" else v


def _en(h: dict) -> tuple[float, float]:
    lon, lat = h["position"]["coordinates"][:2]
    return lon * 111320.0 * math.cos(math.radians(lat)), lat * 110540.0


def dedupe(recs: list[VerificationRecord], hazards: list[dict], p: VerificationParams) -> list[VerificationRecord]:
    """Conservative geographic duplicates among hazards of the same type and evidence class: a pair is merged only if
    each is the other's single candidate within the 95 % gate (combined uncertainty); ambiguous neighbours are only
    listed. The surviving record keeps the larger location uncertainty: the members share correlated pose error, so
    averaging would claim precision that does not exist."""
    by = {h["hazard_id"]: h for h in hazards}
    cand: dict[str, list[str]] = {r.hazard_id: [] for r in recs}
    for i, a in enumerate(recs):
        ha = by[a.hazard_id]
        sa = _sigma(ha)
        for b in recs[i + 1 :]:
            hb = by[b.hazard_id]
            sb = _sigma(hb)
            if (
                None in (sa, sb)
                or ha["hazard_type"] != hb["hazard_type"]
                or ha.get("evidence_status") != hb.get("evidence_status")
            ):
                continue
            (ea, na), (eb, nb) = _en(ha), _en(hb)
            d2 = (ea - eb) ** 2 + (na - nb) ** 2
            if d2 / (sa * sa + sb * sb) <= CHI2_2D_95 and math.sqrt(d2) <= p.max_merge_distance_m:
                cand[a.hazard_id].append(b.hazard_id)
                cand[b.hazard_id].append(a.hazard_id)
    out, rank = [], {r.hazard_id: (-sum(r.independent_observations.values()), r.hazard_id) for r in recs}
    for r in recs:
        c = cand[r.hazard_id]
        if len(c) == 1 and len(cand[c[0]]) == 1:
            keep = min((r.hazard_id, c[0]), key=rank.get)
            if keep != r.hazard_id:
                out.append(r.model_copy(update={"duplicate_of": keep, "rationale": [*r.rationale,
                           f"conservative duplicate of {keep} (single mutual candidate within the 95 % gate)"]}))  # fmt: skip
                continue
            other = next(x for x in recs if x.hazard_id == c[0])
            lu = max((r.location_uncertainty, other.location_uncertainty),
                     key=lambda u: (u or {}).get("radius_95_m") or 0)  # fmt: skip
            out.append(r.model_copy(update={"location_uncertainty": lu or r.location_uncertainty,
                                            "rationale": [*r.rationale, f"absorbs duplicate {c[0]}; keeps the larger "
                                                          "location uncertainty (correlated pose errors)"]}))  # fmt: skip
        elif len(c) > 1:
            out.append(r.model_copy(update={"possible_duplicates": sorted(c), "rationale": [*r.rationale,
                       f"{len(c)} nearby hazards of the same type: possible duplicates, not merged (ambiguous)"]}))  # fmt: skip
        else:
            out.append(r)
    return out
