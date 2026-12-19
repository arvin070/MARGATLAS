"""M09 pipeline: track M06 road-damage and M07 roadside-asset detections across a survey's sampled frames.

Inputs: package; its M03 ingest run (sampled frames, times, quality); its M04 alignment run (poses, speed,
travelled path); M05 device + mount calibration; one or more detection runs (M06 ``detections.jsonl``, M07
``visual_detections.jsonl``). The original detections are read, never modified.

Outputs in ``<runs_dir>/<survey_id>/<run_id>/``::

    object_tracks.jsonl              ObjectTrack (survey-level stable object_track_id)
    cross_track_candidates.jsonl     CrossTrackCandidate - uncertain links left for M10
    association_log.csv              one row per detection decision + merge decisions (cost terms, reasons)
    tracking_summary.json
    run.json
"""

from __future__ import annotations

import csv
import json
import shutil
import tempfile
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .. import __version__
from ..alignment.geo import Projector
from ..calibration.intrinsics import scale_profile
from ..calibration.projection import GroundProjector, ProjectionLimits
from ..calibration.workflow import load_device_calibration, load_projector
from ..contracts.capture import SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import VisualDetection
from ..contracts.ingest import FrameAssociation, FrameQuality
from ..contracts.tracking import CrossTrackCandidate, ObjectTrack
from ..fusion.geoloc import PoseTrack, ground_pixel, locate
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .crosstrack import CrossParams, best_evidence, class_summary, confidence, cross_track
from .tracker import TDet, Tracker, TrackParams, View, class_group

MODULE = "processing.tracking"
KEEP_FLAGS = {
    QualityFlag.MODEL_UNVALIDATED,
    QualityFlag.SYNTHETIC_INPUT,
    QualityFlag.MOTION_BLUR,
    QualityFlag.LOW_LIGHT,
    QualityFlag.PRIVACY_UNREDACTED,
}


class _PipeView(View):
    def __init__(self, poses: PoseTrack, proj: GroundProjector, times: list[int | None], size):
        self.poses, self.proj, self.times, self.size = poses, proj, times, size

    def project(self, e, n, seq):
        t = self.times[seq]
        p = self.poses.at(t) if t is not None else None
        if p is None:
            return None
        psi = np.radians(p["heading_deg"])
        d = np.array([e - p["e"], n - p["n"]])
        x = float(d @ np.array([np.sin(psi), np.cos(psi)]))
        y = float(d @ np.array([-np.cos(psi), np.sin(psi)]))
        if x <= 0.5:
            return (0.0, self.size[1] + 1.0, x)
        px = self.proj.to_pixel(x, y)
        return None if px is None else (px[0], px[1], x)


def _check(run: Path, module: str | None, msha: str) -> dict:
    rec = json.loads((run / "run.json").read_text())
    if rec.get("inputs", {}).get("manifest.json") != msha or (module and rec.get("module") != module):
        raise ValueError(f"{run} is not a {module or 'detection'} run of this package")
    return rec


def _speed_at(poses: PoseTrack, t: int) -> float | None:
    i = int(np.searchsorted(poses.t, t))
    if i == 0 or i >= len(poses.t) or (poses.t[i] - poses.t[i - 1]) / 1e9 > 3.0:
        return None
    s = np.interp(t, poses.t[i - 1 : i + 1], poses.speed[i - 1 : i + 1])
    return None if np.isnan(s) else float(s)


def track_survey(
    pkg: Path,
    ingest_run: Path,
    alignment_run: Path,
    device_cal: Path,
    mount_cal: Path,
    detection_runs: list[Path],
    runs_dir: Path,
    *,
    params: TrackParams = TrackParams(),
    cross: CrossParams = CrossParams(),
    stationary_speed_mps: float = 0.3,
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    pkg, runs_dir = Path(pkg), Path(runs_dir)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ing = _check(ingest_run, "processing.ingest", msha)
    ali = _check(alignment_run, "processing.alignment", msha)
    det_recs = [_check(r, None, msha) for r in detection_runs]
    proj, mc = load_projector(device_cal, mount_cal)
    poses = PoseTrack.from_alignment_run(alignment_run)
    utm = Projector(poses.epsg)
    # ---- frames (survey order) and detections
    fq: dict[tuple[str, int], FrameQuality] = {}
    for vs in man.video_segments:
        p = ingest_run / "video" / vs.segment_id / "frame_quality.jsonl"
        if p.is_file():
            for x in p.read_text().splitlines():
                if x.strip():
                    q = FrameQuality.model_validate_json(x)
                    fq[(vs.segment_id, q.frame_index)] = q
    dets: list[VisualDetection] = []
    for r in detection_runs:
        for name in ("detections.jsonl", "visual_detections.jsonl"):
            f = r / name
            if f.is_file():
                dets += [VisualDetection.model_validate_json(x) for x in f.read_text().splitlines() if x.strip()]
    if not dets:
        raise ValueError("no detections in the given runs")
    if len({d.detection_id for d in dets}) != len(dets):
        raise ValueError("duplicate detection_id across detection runs")
    keys = set(fq) | {(d.segment_id, d.frame_index) for d in dets}
    order = sorted(keys, key=lambda k: ((fq[k].t_mono_ns if k in fq else None) or 0, k))
    seq_of = {k: i for i, k in enumerate(order)}
    times = [fq[k].t_mono_ns if k in fq else None for k in order]
    for d in dets:
        if d.t_mono_ns is not None and times[seq_of[(d.segment_id, d.frame_index)]] is None:
            times[seq_of[(d.segment_id, d.frame_index)]] = d.t_mono_ns
    ci = load_device_calibration(device_cal).intrinsics
    sizes = {k: (q.width_px, q.height_px) for k, q in fq.items()}
    size0 = next(iter(sizes.values()), (ci.width_px, ci.height_px))
    K = proj.K if size0 == (ci.width_px, ci.height_px) else scale_profile(proj.K, (ci.width_px, ci.height_px), size0)
    P = GroundProjector(K, proj.dist, proj.m, proj.lim)
    PC = GroundProjector(
        K, proj.dist, proj.m, ProjectionLimits(min_depression_deg=0.5, max_range_m=80.0, max_rel_uncertainty=1.0)
    )
    frame_unc = {}
    for fa in (ingest_run / "video").glob("*/frame_association.jsonl"):
        for x in fa.read_text().splitlines():
            if x.strip():
                a = FrameAssociation.model_validate_json(x)
                frame_unc[(a.segment_id, a.frame_index)] = a.t_mono_uncertainty_ns
    by_seq: dict[int, list[TDet]] = {}
    src = {d.detection_id: d for d in dets}
    for d in dets:
        k = (d.segment_id, d.frame_index)
        s = seq_of[k]
        t = d.t_mono_ns if d.t_mono_ns is not None else times[s]
        pose = poses.at(t) if t is not None else None
        gp = P.project(*ground_pixel(d.class_label, d.bbox_px))
        wp = locate(pose, gp, frame_unc.get(k))
        cw = (
            locate(pose, PC.project(*ground_pixel(d.class_label, d.bbox_px)), frame_unc.get(k))
            if wp.e is None
            else None
        )
        q = fq.get(k)
        qual = 1.0
        if q is not None:
            fl = {f.value for f in q.quality_flags}
            qual = (0.5 if "MOTION_BLUR" in fl else 1.0) * (0.7 if "LOW_LIGHT" in fl else 1.0)
        pv = pose["sigma_pos"] ** 2 if pose else None
        by_seq.setdefault(s, []).append(
            TDet(
                d.detection_id,
                d.class_label,
                float(d.score),
                s,
                t,
                tuple(d.bbox_px),
                wp.e,
                wp.n,
                wp.cov,
                pv if wp.e is not None else None,
                gp.x_m if wp.e is not None else None,
                wp.reason,
                qual,
                sizes.get(k, size0),
                cw.e if cw is not None else None,
                cw.n if cw is not None else None,
                cw.cov if cw is not None else None,
            )
        )
        if wp.e is None and cw is not None and cw.e is not None:
            by_seq[s][-1].pose_var = pv
    view = _PipeView(poses, P, times, size0)
    tr = Tracker(params, view)
    prev_t = None
    for s in range(len(order)):
        t = times[s]
        sp = _speed_at(poses, t) if t is not None else None
        stationary = sp is not None and sp < stationary_speed_mps and prev_t is not None
        tr.step(s, t, by_seq.get(s, []), stationary=stationary)
        prev_t = t
    tracks = tr.finish()
    tracks, merges, cands = cross_track(tracks, params, cross)
    # ---- outputs
    pd = {"track": asdict(params), "cross": asdict(cross), "stationary_speed_mps": stationary_speed_mps}
    extra = "|".join(
        sorted(
            [
                ing["run_id"],
                ali["run_id"],
                sha256_file(
                    Path(mount_cal) if Path(mount_cal).is_file() else Path(mount_cal) / "mount_calibration.json"
                ),
            ]
            + [r["run_id"] for r in det_recs]
        )
    )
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
        created = started.isoformat().replace("+00:00", "Z")
        synthetic = man.data_status == "synthetic"
        obs_id = {}
        for t in tracks:
            anchor = min(t.members, key=lambda m: (m.t_ns or 0, m.det_id))
            obs_id[t.tid] = derived_id("obs", man.survey_id, class_group(anchor.label), anchor.det_id)
        absorbed = {m["absorbed"]: m["kept"] for m in merges}

        def oid(tid):
            while tid in absorbed:
                tid = absorbed[tid]
            return obs_id.get(tid)

        cand_recs, cands_of = [], {}
        for c in cands:
            ids = sorted([obs_id[c["a"]], obs_id[c["b"]]])
            cid = derived_id("xtc", man.survey_id, *ids)
            cand_recs.append(
                CrossTrackCandidate(
                    cross_track_candidate_id=cid,
                    survey_id=man.survey_id,
                    track_ids=ids,
                    kind=c["kind"],
                    distance_m=c["distance_m"],
                    mahalanobis_d2=c["mahalanobis_d2"],
                    time_gap_s=c["time_gap_s"],
                    classes=c["classes"],
                    reasons=c["reasons"],
                    provenance=_prov(synthetic, run_id, created, ids),
                )
            )
            for x in ids:
                cands_of.setdefault(x, []).append(cid)
        recs = []
        for t in tracks:
            members = [src[m.det_id] for m in t.members]
            label, dist, cons = class_summary(t)
            conf = confidence(t)
            best, why = best_evidence(t)
            flags = {f for m in members for f in m.quality_flags if f in KEEP_FLAGS} | {
                QualityFlag.FRAME_TIME_ESTIMATED
            }
            if conf["frames"] == 1:
                flags.add(QualityFlag.SINGLE_VIEW)
            if not mc.scale_verified:
                flags.add(QualityFlag.SCALE_UNVERIFIED)
            if synthetic:
                flags.add(QualityFlag.SYNTHETIC_INPUT)
            pos = unc = reason = ch = off = None
            if t.located:
                mu = t.position()
                sig = float(np.sqrt(np.trace(t.fused_cov()) / 2))
                lo, la = utm.to_wgs84(np.array([mu[0]]), np.array([mu[1]]))
                pos = {"type": "Point", "coordinates": [round(float(lo[0]), 8), round(float(la[0]), 8)]}
                unc = {
                    "value": round(sig, 3),
                    "unit": "m",
                    "kind": "std_dev",
                    "confidence_level": 0.68,
                    "method": "inverse-variance fusion of offset projections; floored at pose variance (preliminary, M10 verifies)",
                }
                ch, off = poses.chainage_and_offset(float(mu[0]), float(mu[1]))
            else:
                reason = (
                    "no member detection could be ground-projected: "
                    + "; ".join(sorted({m.unlocated_reason or "unknown" for m in t.members}))
                )[:500]
            low_only = all(m.score < params.high_score for m in t.members)
            state = (
                "confirmed"
                if conf["frames"] >= 2
                else ("unconfirmed_low_score" if low_only else "unconfirmed_single_view")
            )
            ev = [e for e in src[best].evidence] + [e for m in members if m.detection_id != best for e in m.evidence]
            oidt = obs_id[t.tid]
            recs.append(
                ObjectTrack(
                    object_track_id=oidt,
                    survey_id=man.survey_id,
                    category="defect" if members[0].category.value == "defect" else "asset",
                    class_label=label,
                    class_distribution=dist,
                    class_consistency=cons,
                    class_status="consistent" if cons >= 0.7 else "inconsistent",
                    track_state=state,
                    lifecycle_end=t.end,
                    detection_ids=[m.det_id for m in t.members],
                    duplicate_detection_ids=[d.det_id for d in t.dups],
                    frames_observed=conf["frames"],
                    frames_expected_visible=(conf["frames"] + t.misses) if t.located else None,
                    missed_frames=t.misses,
                    reidentifications=t.reids,
                    longest_gap_s=round(t.longest_gap_s, 3),
                    merged_fragments=t.merged_fragments,
                    first_t_mono_ns=t.first.t_ns,
                    last_t_mono_ns=t.last.t_ns,
                    max_score=conf["max_score"],
                    mean_score=conf["mean_score"],
                    aggregated_score=conf["aggregated_score"],
                    best_evidence_detection_id=best,
                    best_evidence_reason=why,
                    position=pos,
                    position_uncertainty=unc,
                    position_unavailable_reason=reason,
                    local_crs_epsg=poses.epsg if pos else None,
                    chainage_m=None if ch is None else round(max(0.0, ch), 3),
                    lateral_offset_m=None if off is None else round(off, 3),
                    spatial_verification="pending_m10" if cands_of.get(oidt) else "not_needed",
                    cross_track_candidate_ids=sorted(cands_of.get(oidt, [])),
                    provenance=_prov(synthetic, run_id, created, [m.det_id for m in t.members]),
                    quality_flags=sorted(flags, key=lambda f: f.value),
                    evidence=ev[:20],
                )
            )
        recs.sort(key=lambda r: (r.first_t_mono_ns or 0, r.object_track_id))
        w.write_jsonl("object_tracks.jsonl", recs)
        w.write_jsonl("cross_track_candidates.jsonl", sorted(cand_recs, key=lambda c: c.cross_track_candidate_id))
        cols = [
            "seq", "segment_id", "frame_index", "det_id", "label", "score", "decision", "object_track_id",
            "cost", "second_best_cost", "d2", "dist_m", "iou_predicted", "iou_predicted_grown", "iou_consecutive",
            "iou_static_camera", "class_penalty", "frame_gap", "duplicate_of", "veto", "reason",
        ]  # fmt: skip
        p = w.path("association_log.csv")
        with p.open("w", newline="") as f:
            cw = csv.writer(f, lineterminator="\n")
            cw.writerow(cols)
            for r in tr.log:
                seg, fi = order[r["seq"]]
                row = r | {"segment_id": seg, "frame_index": fi, "object_track_id": oid(r["track"])}
                cw.writerow(["" if row.get(c) is None else row.get(c) for c in cols])
            for m in merges:
                cw.writerow(
                    [
                        "" if c not in ("decision", "object_track_id", "d2", "dist_m", "reason") else
                        {"decision": "merged_fragment", "object_track_id": oid(m["kept"]), "d2": m["d2"],
                         "dist_m": m["dist_m"], "reason": f"{obs_id[m['absorbed']]} absorbed: {m['reason']}"}[c]
                        for c in cols
                    ]
                )  # fmt: skip
        w.register("association_log.csv")
        dec = Counter(r["decision"] for r in tr.log)
        w.write_json(
            "tracking_summary.json",
            {
                "survey_id": man.survey_id,
                "run_id": run_id,
                "data_status": "synthetic" if synthetic else "inferred",
                "detections": len(dets),
                "frames": len(order),
                "tracks": len(recs),
                "tracks_by_state": dict(Counter(r.track_state for r in recs)),
                "tracks_by_category": dict(Counter(r.category for r in recs)),
                "tracks_located": sum(r.position is not None for r in recs),
                "class_inconsistent_tracks": sum(r.class_status == "inconsistent" for r in recs),
                "duplicate_detections": sum(len(r.duplicate_detection_ids) for r in recs),
                "reidentifications": sum(r.reidentifications for r in recs),
                "merged_fragments": len(merges),
                "cross_track_candidates_pending_m10": len(cand_recs),
                "lifecycle_end": dict(Counter(r.lifecycle_end for r in recs)),
                "decisions": dict(dec),
                "notes": [
                    "original detections are unchanged; every decision is in association_log.csv",
                    "positions are preliminary; uncertain cross-track links are left for M10 spatial verification",
                    "not validated on field data: no annotated MARGATLAS tracks exist",
                ],
            },
        )
        w.finish(
            run_id,
            pd,
            {"manifest.json": msha, "ingest_run": ing["run_id"], "alignment_run": ali["run_id"]}
            | {f"detections_{i}": r["run_id"] for i, r in enumerate(det_recs)},
            started,
            "succeeded",
        )
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _prov(synthetic, run_id, created, inputs) -> dict:
    return {
        "data_status": "synthetic" if synthetic else "inferred",
        "producer_module": MODULE,
        "producer_version": __version__,
        "algorithm": "two_stage_hungarian+ground_relative_gating+pose_motion_compensation+crosstrack_rules",
        "algorithm_version": "0.1.0",
        "run_id": run_id,
        "input_ids": list(inputs)[:50],
        "created_utc": created,
    }
