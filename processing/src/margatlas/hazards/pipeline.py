"""M12 pipeline: multimodal road hazard evidence fusion for one survey.

Inputs (any subset of modalities; missing ones are recorded, never imputed):
* M04 alignment run (chainage(t), speed, path) - required;
* M10 positioning run (ObjectLocation; it references its M09 tracking run, which gives detection scores and
  frames) - camera evidence for road defects;
* M11 motion run (MotionEvent) - IMU evidence;
* M08 width run (width profile, NarrowRoadSection) - geometry context and narrow-section hazards.

Output: ``hazard_records.jsonl`` (HazardRecord with detection confidence + components, evidence status,
modalities, traversal probability, passage delay, conflicts, explanation, position status and positional
uncertainty, road width context, full source ids and evidence), ``fusion_log.csv`` and ``hazard_summary.json``.
The preliminary review priority here orders by evidence strength only; M13 assesses severity and priority.
"""

from __future__ import annotations

import csv
import json
import math
import shutil
import tempfile
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from scipy.stats import norm

from .. import __version__
from ..alignment.geo import Projector
from ..contracts.capture import SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import HazardRecord, WidthSample
from ..contracts.motion import MotionEvent
from ..contracts.positioning import ObjectLocation
from ..contracts.tracking import ObjectTrack
from ..contracts.width import NarrowRoadSection
from ..fusion.geoloc import PoseTrack
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .fusion import DEFECT_CLASSES, CamObj, FusionParams, ImuEvt, Passage, fuse

MODULE = "processing.hazards"


def _check(run: Path, module: str, msha: str) -> dict:
    rec = json.loads((run / "run.json").read_text())
    if rec.get("module") != module or rec.get("inputs", {}).get("manifest.json") != msha:
        raise ValueError(f"{run} is not a {module} run of this package")
    return rec


def _jsonl(path: Path, model):
    return [model.model_validate_json(x) for x in path.read_text().splitlines() if x.strip()] if path.is_file() else []


def _passage(alignment_run: Path, motion_run: Path | None) -> Passage:
    rows = list(csv.DictReader(open(alignment_run / "aligned_gnss.csv", newline="")))
    f = lambda r, k: float(r[k]) if r.get(k) not in (None, "") else np.nan  # noqa: E731
    t = np.array([int(r["t_mono_ns"]) for r in rows], np.int64)
    ch = np.array([f(r, "chainage_m") for r in rows])
    sp = np.array([f(r, "smoothed_speed_mps") for r in rows])
    ok = ~np.isnan(ch)
    if ok.sum() >= 2:  # chainage is defined on path vertices: interpolate it at every fix time
        ch = np.interp(t, t[ok], ch[ok])
    cover, grade = None, "unknown"
    if motion_run is not None and (motion_run / "vibration_windows.csv").is_file():
        ts = [int(r["t_mono_ns"]) for r in csv.DictReader(open(motion_run / "vibration_windows.csv", newline=""))]
        cover = (min(ts), max(ts)) if ts else None
        grade = json.loads((motion_run / "motion_summary.json").read_text())["mount_quality"]["grade"]
    return Passage(t, ch, np.nan_to_num(sp), cover, grade)


def hazard_survey(
    pkg: Path,
    alignment_run: Path,
    runs_dir: Path,
    *,
    positioning_run: Path | None = None,
    motion_run: Path | None = None,
    width_run: Path | None = None,
    params: FusionParams = FusionParams(),
    lateral_rel_sigma_m: float = 0.4,
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    pkg, runs_dir = Path(pkg), Path(runs_dir)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ali = _check(alignment_run, "processing.alignment", msha)
    recs = {"alignment_run": ali["run_id"]}
    if positioning_run is None and motion_run is None and width_run is None:
        raise ValueError("no evidence: give at least one of the positioning (camera), motion (IMU) or width runs")
    avail = []
    locs, tracks = [], {}
    if positioning_run is not None:
        pr = _check(positioning_run, "processing.positioning", msha)
        recs["positioning_run"] = pr["run_id"]
        locs = _jsonl(positioning_run / "object_locations.jsonl", ObjectLocation)
        trk_dir = positioning_run.parent / pr["inputs"]["tracking_run"]
        tracks = {t.object_track_id: t for t in _jsonl(trk_dir / "object_tracks.jsonl", ObjectTrack)}
        avail.append("camera")
    mevs = []
    if motion_run is not None:
        mr = _check(motion_run, "processing.motion", msha)
        recs["motion_run"] = mr["run_id"]
        mevs = _jsonl(motion_run / "motion_events.jsonl", MotionEvent)
        avail.append("imu")
    nrs, prof = [], []
    if width_run is not None:
        wr = _check(width_run, "processing.width", msha)
        recs["width_run"] = wr["run_id"]
        nrs = _jsonl(width_run / "narrow_sections.jsonl", NarrowRoadSection)
        prof = [w for w in _jsonl(width_run / "width_profile.jsonl", WidthSample) if w.width_m is not None]
        avail.append("geometry")
    poses = PoseTrack.from_alignment_run(alignment_run)
    utm = Projector(poses.epsg)
    passage = _passage(alignment_run, motion_run)

    def ch_to_time(c):
        ok = ~np.isnan(passage.ch)
        return int(np.interp(c, passage.ch[ok], passage.t[ok])) if ok.sum() >= 2 else None

    def t_to_ch(t):
        ok = ~np.isnan(passage.ch)
        return float(np.interp(t, passage.t[ok], passage.ch[ok])) if ok.sum() >= 2 else None

    def width_at(c):
        if c is None or not prof:
            return None
        b = min(prof, key=lambda w: abs(w.chainage_m - c))
        return b.width_m if abs(b.chainage_m - c) <= 10 else None

    cams, cam_src = [], {}
    for o in locs:
        tr = tracks.get(o.object_track_id)
        if tr is None or o.class_label not in DEFECT_CLASSES:
            continue  # roadside assets go to M13 directly; M12 fuses road-surface defects
        q = 1.0
        if QualityFlag.MODEL_UNVALIDATED in tr.quality_flags:
            q *= 0.8
        if tr.class_status == "inconsistent":
            q *= 0.8
        sig = o.position_uncertainty.value if o.position_uncertainty else 3.0
        cams.append(
            CamObj(
                o.object_location_id,
                o.class_label,
                tr.aggregated_score,
                tr.frames_observed,
                o.chainage_m,
                sig,
                o.lateral_offset_m,
                lateral_rel_sigma_m,
                tr.first_t_mono_ns,
                q,
                sig,
                o.radius_95_m,
            )
        )
        cam_src[o.object_location_id] = (o, tr)
    imus, imu_src = [], {}
    for e in mevs:
        ex = {}
        if e.candidate_type == "rough_surface_segment":
            a, b = t_to_ch(e.t_start_mono_ns), t_to_ch(e.t_end_mono_ns)
            ex = {"chainage_start": a, "chainage_end": b}
        sc = max(e.rule_scores.values()) if e.rule_scores else 0.5
        imus.append(
            ImuEvt(
                e.motion_event_id,
                e.candidate_type,
                float(sc),
                e.t_peak_mono_ns,
                e.chainage_m,
                e.chainage_uncertainty_m or 3.0,
                e.speed_mps,
                e.mount_quality,
                ex,
            )
        )
        imu_src[e.motion_event_id] = e
    hz = fuse(cams, imus, passage, params)
    pd = asdict(params) | {"lateral_rel_sigma_m": lateral_rel_sigma_m, "modalities": avail}
    run_id = run_id_for(msha, pd, MODULE, extra="|".join(f"{k}={v}" for k, v in sorted(recs.items())))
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
        out, log = [], []
        for k, h in enumerate(hz):
            flags = {QualityFlag.SYNTHETIC_INPUT} if synthetic else set()
            src_ids, ev = [], []
            pos = unc = None
            pstat = "unresolved"
            if h["camera"] is not None:
                o, tr = cam_src[h["camera"].id]
                src_ids += [o.object_location_id, o.object_track_id] + list(o.merged_track_ids)
                ev += list(o.evidence)[:10]
                flags |= {
                    f
                    for f in o.quality_flags
                    if f
                    in (
                        QualityFlag.MODEL_UNVALIDATED,
                        QualityFlag.SCALE_UNVERIFIED,
                        QualityFlag.SINGLE_VIEW,
                        QualityFlag.SYNTHETIC_INPUT,
                    )
                }
                if o.position is not None:
                    pos, unc, pstat = o.position, o.position_uncertainty, "object_position"
            if h["imu"] is not None and (h["camera"] is None or "imu" in h["modalities_used"]):
                e = imu_src[h["imu"].id]
                src_ids.append(e.motion_event_id)
                ev += list(e.evidence)
                if h["camera"] is None and e.vehicle_position is not None:
                    pos = e.vehicle_position
                    s = math.hypot(e.vehicle_position_uncertainty.value, 1.5)
                    unc = {
                        "value": round(s, 3),
                        "unit": "m",
                        "kind": "std_dev",
                        "confidence_level": 0.68,
                        "method": "vehicle position at the IMU peak (+) unknown lateral position of the wheel (1.5 m)",
                    }
                    pstat = "vehicle_position"
            if not src_ids:
                continue
            r95 = (
                h["camera"].radius_95
                if h["camera"] is not None and h["camera"].radius_95
                else (2.45 * unc["value"] if isinstance(unc, dict) else (2.45 * unc.value if unc else None))
            )
            agree = {"multimodal_agreement": 1.0, "camera_only": 0.5, "imu_only": 0.5, "conflicting": 0.25}[h["status"]]
            posq = 0.0 if r95 is None else max(0.0, 1 - min(r95 / 10.0, 1.0))
            factors = [
                {
                    "factor": "detection_confidence",
                    "value": h["confidence"],
                    "weight": 60.0,
                    "contribution": round(60 * h["confidence"], 4),
                    "rationale": "fused evidence belief that the hazard exists",
                },
                {
                    "factor": "modality_agreement",
                    "value": h["status"],
                    "weight": 20.0,
                    "contribution": round(20 * agree, 4),
                    "rationale": "independent modalities agreeing raise review priority; conflicts lower it",
                },
                {
                    "factor": "positioning_quality",
                    "value": None if r95 is None else round(r95, 2),
                    "unit": "m (95 % radius)",
                    "weight": 20.0,
                    "contribution": round(20 * posq, 4),
                    "rationale": "easier to find on site when well located",
                },
            ]
            score = round(sum(f["contribution"] for f in factors), 4)
            level = "P1" if score >= 75 else "P2" if score >= 50 else "P3" if score >= 25 else "P4"
            hid = derived_id("hzd", man.survey_id, h["hazard_type"], *sorted(src_ids))
            ch = h["chainage"]
            out.append(
                HazardRecord(
                    hazard_id=hid,
                    survey_id=man.survey_id,
                    hazard_type=h["hazard_type"],
                    position=pos,
                    position_uncertainty=unc,
                    chainage_m=None if ch is None else round(max(0.0, ch), 2),
                    review_priority_score=score,
                    review_priority_level=level,
                    priority_factors=factors,
                    source_record_ids=src_ids,
                    provenance={
                        "data_status": "synthetic" if synthetic else "inferred",
                        "producer_module": MODULE,
                        "producer_version": __version__,
                        "algorithm": "chainage_time_association+traversal_model+weighted_log_lr_fusion",
                        "algorithm_version": "0.1.0",
                        "run_id": run_id,
                        "input_ids": src_ids[:50],
                        "created_utc": created,
                    },
                    quality_flags=sorted(flags, key=lambda f: f.value),
                    evidence=ev[:20]
                    or [
                        {
                            "evidence_id": derived_id("evd", run_id, k),
                            "kind": "record",
                            "survey_id": man.survey_id,
                            "record_id": src_ids[0],
                        }
                    ],
                    detection_confidence=h["confidence"],
                    confidence_components=h["components"],
                    evidence_status=h["status"],
                    modalities_available=avail,
                    modalities_used=h["modalities_used"],
                    position_status=pstat,
                    expected_traversal_probability=h["p_hit"],
                    passage_delay_s=h["passage_delay_s"],
                    conflicts=h["conflicts"] or None,
                    fusion_explanation=h["explanation"]
                    + (
                        [f"missing modalities: {', '.join(m for m in ('camera', 'imu') if m not in avail)}"]
                        if len(set(avail) & {"camera", "imu"}) < 2
                        else []
                    ),
                    road_width_m=width_at(ch),
                )
            )
            log.append(
                [
                    hid,
                    h["hazard_type"],
                    h["status"],
                    h["confidence"],
                    h["camera"].id if h["camera"] else "",
                    h["imu"].id if h["imu"] else "",
                    h["p_hit"],
                    h["passage_delay_s"],
                    " | ".join(h["explanation"]),
                ]
            )
        for n in nrs:  # geometry hazards
            sig = n.min_width_uncertainty.value
            conf = (
                float(norm.cdf((n.reference_width_m - n.min_width_m) / max(sig, 1e-3)))
                if n.kind == "below_threshold"
                else 0.9
            )
            c_mid = (n.chainage_start_m + n.chainage_end_m) / 2
            pos = unc = None
            if poses.path is not None:
                verts = np.asarray(poses.path.coords)
                planar = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(verts, axis=0).T))])
                pt = poses.path.interpolate(float(np.interp(c_mid, poses.path_chainage, planar)))
                lo, la = utm.to_wgs84(np.array([pt.x]), np.array([pt.y]))
                pos = {"type": "Point", "coordinates": [round(float(lo[0]), 8), round(float(la[0]), 8)]}
                unc = {
                    "value": round(max(3.0, (n.chainage_end_m - n.chainage_start_m) / 2), 2),
                    "unit": "m",
                    "kind": "half_width_ci",
                    "confidence_level": 0.95,
                    "method": "half the section length along the travelled path",
                }
            factors = [
                {
                    "factor": "detection_confidence",
                    "value": round(conf, 4),
                    "weight": 60.0,
                    "contribution": round(60 * conf, 4),
                    "rationale": "probability that the width is below the reference given its uncertainty",
                },
                {
                    "factor": "modality_agreement",
                    "value": "geometry_only",
                    "weight": 20.0,
                    "contribution": 10.0,
                    "rationale": "single modality (M08 geometry)",
                },
                {
                    "factor": "positioning_quality",
                    "value": None,
                    "weight": 20.0,
                    "contribution": 10.0,
                    "rationale": "section, located by chainage",
                },
            ]
            score = round(sum(f["contribution"] for f in factors), 4)
            out.append(
                HazardRecord(
                    hazard_id=derived_id("hzd", man.survey_id, "narrow", n.narrow_section_id),
                    survey_id=man.survey_id,
                    hazard_type="narrow_road_section" if n.kind == "below_threshold" else "local_road_constriction",
                    position=pos,
                    position_uncertainty=unc,
                    chainage_m=round(c_mid, 2),
                    review_priority_score=score,
                    review_priority_level="P1"
                    if score >= 75
                    else "P2"
                    if score >= 50
                    else "P3"
                    if score >= 25
                    else "P4",
                    priority_factors=factors,
                    source_record_ids=[n.narrow_section_id] + n.width_sample_ids[:20],
                    provenance={
                        "data_status": "synthetic" if synthetic else "inferred",
                        "producer_module": MODULE,
                        "producer_version": __version__,
                        "algorithm": "geometry_evidence",
                        "run_id": run_id,
                        "created_utc": created,
                    },
                    quality_flags=list(n.quality_flags),
                    evidence=list(n.evidence)[:20],
                    detection_confidence=round(conf, 4),
                    confidence_components={"width_below_reference_probability": round(conf, 4)},
                    evidence_status="geometry_only",
                    modalities_available=avail,
                    modalities_used=["geometry"],
                    position_status="object_position" if pos else "unresolved",
                    fusion_explanation=[
                        f"M08 {n.kind}: min width {n.min_width_m} m +- {sig} m vs reference {n.reference_width_m} m over chainage {n.chainage_start_m}-{n.chainage_end_m} m"
                    ],
                    road_width_m=n.min_width_m,
                )
            )
        out.sort(key=lambda h: (-h.review_priority_score, h.hazard_id))
        w.write_jsonl("hazard_records.jsonl", out)
        p = w.path("fusion_log.csv")
        with p.open("w", newline="") as fh:
            cw = csv.writer(fh, lineterminator="\n")
            cw.writerow(
                [
                    "hazard_id",
                    "hazard_type",
                    "evidence_status",
                    "detection_confidence",
                    "camera_object",
                    "motion_event",
                    "p_hit",
                    "passage_delay_s",
                    "explanation",
                ]
            )
            cw.writerows(log)
        w.register("fusion_log.csv")
        w.write_json(
            "hazard_summary.json",
            {
                "survey_id": man.survey_id,
                "run_id": run_id,
                "data_status": "synthetic" if synthetic else "inferred",
                "modalities_available": avail,
                "hazards": len(out),
                "by_type": dict(Counter(h.hazard_type for h in out)),
                "by_evidence_status": dict(Counter(h.evidence_status for h in out)),
                "reported_confidence_ge_0_5": sum((h.detection_confidence or 0) >= 0.5 for h in out),
                "notes": [
                    "absence of vibration never removes a camera hazard (the wheels may have missed it)",
                    "detection_confidence (does it exist?) and position_uncertainty (where?) are separate",
                    "review priority here is evidence strength only; M13 assesses severity and inspection priority",
                    "roadside assets are not fused here (no IMU signature); M13 uses them directly",
                ],
            },
        )
        w.finish(run_id, pd, {"manifest.json": msha} | recs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
