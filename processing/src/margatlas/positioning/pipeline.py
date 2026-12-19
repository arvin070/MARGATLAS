"""M10 pipeline: GNSS + IMU pose fusion and offset-corrected geolocation of M09 object tracks.

Inputs: package (IMU), M03 ingest run (frame times, frame-time uncertainty, image sizes), M04 alignment run
(smoothed positions + sigma, raw fixes + h_acc, GNSS course, speed, path), M05 device + mount calibration and
orientation run (camera pitch/roll per frame; optional - static mount otherwise, flagged), M09 tracking run
(tracks, cross-track candidates; detections are read from the detection runs it used).

Outputs in ``<runs_dir>/<survey_id>/<run_id>/``::

    frame_poses.csv               per sampled frame: position + sigma, fused heading + sigma, attitude, raw phone fix
    heading_track.csv             fused heading at 1 Hz (source, sigma) + gyro calibration in the summary
    detection_geolocations.csv    per detection: resolved ground point + sigma + range, or the unresolved reason;
                                  the phone-position baseline for comparison
    object_locations.jsonl        ObjectLocation per physical object (after spatial duplicate removal)
    duplicate_resolutions.jsonl   DuplicateResolution for every assessed pair
    positioning_summary.json
    run.json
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
from scipy.spatial import cKDTree

from .. import __version__
from ..alignment.geo import Projector
from ..calibration.intrinsics import scale_profile
from ..calibration.workflow import load_device_calibration, load_projector
from ..contracts.capture import FileRole, SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import VisualDetection
from ..contracts.ingest import FrameAssociation, FrameQuality
from ..contracts.positioning import DuplicateResolution, ObjectLocation
from ..contracts.tracking import CrossTrackCandidate, ObjectTrack
from ..fusion.geoloc import PoseTrack
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from ..tracking.tracker import class_group
from ..width.attitude import AttitudeTrack, static_attitude
from .geometry import FramePose, GeoLimits, GeoObs, Mount, geolocate
from .heading import HeadingParams, fuse_heading, yaw_rate_up
from .multiframe import DupParams, FuseParams, Obj, assess_pair, ellipse, gls
from .poses import quality_sigma

MODULE = "processing.positioning"


def _check(run: Path, module: str, msha: str) -> dict:
    rec = json.loads((run / "run.json").read_text())
    if rec.get("module") != module or rec.get("inputs", {}).get("manifest.json") != msha:
        raise ValueError(f"{run} is not a {module} run of this package")
    return rec


def _gnss(alignment_run: Path):
    rows = list(csv.DictReader(open(alignment_run / "aligned_gnss.csv", newline="")))
    f = lambda r, k: float(r[k]) if r.get(k) not in (None, "") else np.nan  # noqa: E731
    t = np.array([int(r["t_mono_ns"]) for r in rows], np.int64)
    used = np.array([r["status"] == "ok" for r in rows])  # rejected fixes are never used as the phone baseline
    return {
        "t": t,
        "raw_e": np.array([f(r, "easting_m") for r in rows]),
        "raw_n": np.array([f(r, "northing_m") for r in rows]),
        "h_acc": np.array([f(r, "h_acc_m") for r in rows]),
        "heading": np.array([f(r, "heading_deg") for r in rows]),
        "heading_sigma": np.array([f(r, "heading_sigma_deg") for r in rows]),
        "used": used,
        "status": [r["status"] for r in rows],
    }


def _imu(pkg: Path, man: SurveyManifest):
    ta, a, tg, g = [], [], [], []
    with (pkg / man.file(FileRole.imu).path).open(newline="") as fh:
        for r in csv.DictReader(fh):
            v = (float(r["x"]), float(r["y"]), float(r["z"]))
            if r["sensor"] == "accelerometer":
                ta.append(int(r["t_mono_ns"]))
                a.append(v)
            elif r["sensor"] == "gyroscope":
                tg.append(int(r["t_mono_ns"]))
                g.append(v)
    return np.array(ta, np.int64), np.array(a), np.array(tg, np.int64), np.array(g).reshape(-1, 3)


def locate_survey(
    pkg: Path,
    ingest_run: Path,
    alignment_run: Path,
    device_cal: Path,
    mount_cal: Path,
    tracking_run: Path,
    runs_dir: Path,
    *,
    orientation_run: Path | None = None,
    limits: GeoLimits = GeoLimits(),
    fuse_params: FuseParams = FuseParams(),
    dup_params: DupParams = DupParams(),
    heading_params: HeadingParams = HeadingParams(),
    gnss_floor_m: float = 1.0,
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    pkg, runs_dir = Path(pkg), Path(runs_dir)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ing = _check(ingest_run, "processing.ingest", msha)
    ali = _check(alignment_run, "processing.alignment", msha)
    trk = _check(tracking_run, "processing.tracking", msha)
    ori = _check(orientation_run, "processing.orientation", msha) if orientation_run else None
    mpath = Path(mount_cal) / "mount_calibration.json" if Path(mount_cal).is_dir() else Path(mount_cal)
    if ori and ori["inputs"].get("mount_calibration.json") != sha256_file(mpath):
        raise ValueError("orientation run was made with a different mount calibration")
    proj, mc = load_projector(device_cal, mount_cal)
    if mc.height_m is None or mc.pitch_deg is None or mc.roll_deg is None:
        raise ValueError("mount calibration has no height / orientation: object range cannot be estimated")
    dc = load_device_calibration(device_cal)
    m = proj.m
    mount = Mount(m.height_m, m.yaw_deg, m.lateral_offset_m, m.sigma_height_m, m.sigma_yaw_deg)
    poses = PoseTrack.from_alignment_run(alignment_run)
    utm = Projector(poses.epsg)
    gn = _gnss(alignment_run)
    # ---- heading fusion (GNSS course + gyro yaw rate about gravity "up")
    notes = []
    ta, acc, tg, gyr = _imu(pkg, man)
    tw = wu = None
    if len(tg) and len(ta):
        tw, wu = yaw_rate_up(ta, acc, tg, gyr)
    else:
        notes.append("no gyroscope/accelerometer: heading from GNSS course only")
    hs = fuse_heading(gn["t"], gn["heading"], gn["heading_sigma"], tw, wu, heading_params)
    att = AttitudeTrack.from_orientation_run(orientation_run) if orientation_run else None
    if att is None:
        notes.append("no M05 orientation run: static mount pitch/roll used (larger sigma, flagged)")
    okp = ~np.isnan(poses.e)
    raw_ok = gn["used"] & ~np.isnan(gn["raw_e"])

    def pose_at(t: int) -> tuple[FramePose | None, str | None]:
        i = int(np.searchsorted(poses.t, t))
        if i == 0 or i >= len(poses.t) or (poses.t[i] - poses.t[i - 1]) / 1e9 > 3.0:
            return None, "no GNSS position at frame time (gap or outside survey)"
        a, b = i - 1, i
        if not (okp[a] and okp[b]):
            return None, "no smoothed GNSS position"
        w = (t - poses.t[a]) / (poses.t[b] - poses.t[a])
        e = poses.e[a] + w * (poses.e[b] - poses.e[a])
        n = poses.n[a] + w * (poses.n[b] - poses.n[a])
        j = int(np.clip(np.searchsorted(gn["t"], t), 0, len(gn["t"]) - 1))
        hacc = gn["h_acc"][j] if not np.isnan(gn["h_acc"][j]) else None
        sp = float(np.nanmax([poses.sigma_pos[a], poses.sigma_pos[b]]))
        sig = quality_sigma(sp if np.isfinite(sp) else None, hacc, gnss_floor_m)
        h = hs.at(t)
        if h is None:
            return None, "heading unknown at frame time (stationary too long / no GNSS course)"
        if att is not None:
            at = att.at(t, mc.pitch_deg)
            if not at.allowed:
                return None, f"attitude: {at.reason}"
            pitch, roll, spi, sro = (
                at.pitch_deg,
                at.roll_deg,
                math.hypot(m.sigma_pitch_deg, 0.2),
                math.hypot(m.sigma_roll_deg, 0.2),
            )
        else:
            sa = static_attitude(mc.pitch_deg, mc.roll_deg)
            pitch, roll, spi, sro = (
                sa.pitch_deg,
                sa.roll_deg,
                math.hypot(m.sigma_pitch_deg, 0.8),
                math.hypot(m.sigma_roll_deg, 1.5),
            )
        spd = np.nanmax([poses.speed[a], poses.speed[b]])
        re = rn = None
        if raw_ok.any():
            re = float(np.interp(t, gn["t"][raw_ok], gn["raw_e"][raw_ok]))
            rn = float(np.interp(t, gn["t"][raw_ok], gn["raw_n"][raw_ok]))
        return FramePose(
            int(t),
            float(e),
            float(n),
            sig,
            h[0],
            h[1],
            float(0 if np.isnan(spd) else spd),
            h[2],
            pitch,
            roll,
            spi,
            sro,
            re,
            rn,
        ), None

    # ---- M09 tracks, candidates and the original detections
    tracks = [
        ObjectTrack.model_validate_json(x)
        for x in (tracking_run / "object_tracks.jsonl").read_text().splitlines()
        if x.strip()
    ]
    cands = [
        CrossTrackCandidate.model_validate_json(x)
        for x in (tracking_run / "cross_track_candidates.jsonl").read_text().splitlines()
        if x.strip()
    ]
    det_runs = [tracking_run.parent / v for k, v in trk["inputs"].items() if k.startswith("detections_")]
    dets: dict[str, VisualDetection] = {}
    for r in det_runs:
        for name in ("detections.jsonl", "visual_detections.jsonl"):
            f = r / name
            if f.is_file():
                for x in f.read_text().splitlines():
                    if x.strip():
                        d = VisualDetection.model_validate_json(x)
                        dets[d.detection_id] = d
    missing = [i for t in tracks for i in t.detection_ids if i not in dets]
    if missing:
        raise ValueError(f"{len(missing)} track detections not found in the tracking run's detection runs")
    fq, func = {}, {}
    for vs in man.video_segments:
        p = ingest_run / "video" / vs.segment_id / "frame_quality.jsonl"
        if p.is_file():
            for x in p.read_text().splitlines():
                if x.strip():
                    q = FrameQuality.model_validate_json(x)
                    fq[(vs.segment_id, q.frame_index)] = q
        p = ingest_run / "video" / vs.segment_id / "frame_association.jsonl"
        if p.is_file():
            for x in p.read_text().splitlines():
                if x.strip():
                    a = FrameAssociation.model_validate_json(x)
                    func[(a.segment_id, a.frame_index)] = a.t_mono_uncertainty_ns
    ci = dc.intrinsics
    Kcache: dict = {}

    def K_for(size):
        if size not in Kcache:
            Kcache[size] = (
                proj.K
                if size == (ci.width_px, ci.height_px)
                else scale_profile(proj.K, (ci.width_px, ci.height_px), size)
            )
        return Kcache[size]

    pose_cache: dict[int, tuple] = {}
    geo: dict[str, GeoObs] = {}
    for tr in tracks:
        for did in tr.detection_ids:
            d = dets[did]
            k = (d.segment_id, d.frame_index)
            q = fq.get(k)
            size = (q.width_px, q.height_px) if q else (ci.width_px, ci.height_px)
            t = d.t_mono_ns if d.t_mono_ns is not None else (q.t_mono_ns if q else None)
            if t is None:
                geo[did] = GeoObs(did, 0, "unresolved", "detection has no frame time")
                continue
            if t not in pose_cache:
                pose_cache[t] = pose_at(t)
            pose, why = pose_cache[t]
            fs = (func.get(k) or 5_000_000) / 1e9
            o = geolocate(did, d.class_label, tuple(d.bbox_px), size, pose, mount, K_for(size), proj.dist, fs, limits)
            if pose is None:
                o.reason = why
            geo[did] = o
    # ---- per-track multi-frame fusion
    objs: dict[str, Obj] = {}
    frames_of = {
        tr.object_track_id: {(dets[i].segment_id, dets[i].frame_index) for i in tr.detection_ids} for tr in tracks
    }
    for tr in tracks:
        obs = [geo[i] for i in tr.detection_ids]
        ts = [o.t_ns for o in obs if o.t_ns]
        objs[tr.object_track_id] = Obj(
            tr.object_track_id,
            class_group(tr.class_label),
            tr.class_label,
            frames_of[tr.object_track_id],
            min(ts) if ts else 0,
            max(ts) if ts else 0,
            gls(obs, fuse_params),
            obs,
        )
    # ---- spatial duplicates: M09 candidates, then a spatial scan (e.g. repeated passes)
    pairs: dict[tuple[str, str], str] = {}
    for c in cands:
        pairs[tuple(sorted(c.track_ids))] = "m09_candidate"
    loc = [o for o in objs.values() if o.fused is not None]
    if loc:
        tree = cKDTree(np.array([o.fused.x for o in loc]))
        for i, j in tree.query_pairs(dup_params.scan_radius_m):
            key = tuple(sorted([loc[i].key, loc[j].key]))
            if loc[i].group == loc[j].group:
                pairs.setdefault(key, "m10_spatial_scan")
    synthetic = man.data_status == "synthetic"
    created = started.isoformat().replace("+00:00", "Z")
    pd = {
        "limits": asdict(limits),
        "fuse": asdict(fuse_params),
        "dup": asdict(dup_params),
        "heading": asdict(heading_params),
        "gnss_floor_m": gnss_floor_m,
        "orientation": "mount_plus_imu" if att else "mount_static",
    }
    extra = "|".join(
        [ing["run_id"], ali["run_id"], trk["run_id"], sha256_file(mpath)] + ([ori["run_id"]] if ori else [])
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
        decisions = []
        parent = {k: k for k in objs}

        def root(k):
            while parent[k] != k:
                k = parent[k]
            return k

        for (ka, kb), source in sorted(pairs.items()):
            a, b = objs[ka], objs[kb]
            dec, info, why = assess_pair(a, b, list(objs.values()), dup_params)
            if dec == "merged":
                ga = [k for k in objs if root(k) == root(ka)]
                gb = [k for k in objs if root(k) == root(kb)]
                if any(objs[x].frames & objs[y].frames for x in ga for y in gb):
                    dec, why = "undecided", why + ["merging would join objects observed in the same frame"]
                else:
                    parent[root(kb)] = root(ka)
            did = derived_id("dup", man.survey_id, ka, kb)
            decisions.append(
                DuplicateResolution(
                    duplicate_resolution_id=did,
                    survey_id=man.survey_id,
                    track_ids=[ka, kb],
                    source=source,
                    decision=dec,
                    distance_m=info.get("distance_m"),
                    mahalanobis_d2=info.get("mahalanobis_d2"),
                    time_gap_s=info.get("time_gap_s"),
                    co_observed=info["co_observed"],
                    reasons=why,
                    provenance=_prov(synthetic, run_id, created, [ka, kb]),
                )
            )
        w.write_jsonl("duplicate_resolutions.jsonl", decisions)
        groups: dict[str, list[str]] = {}
        for k in objs:
            groups.setdefault(root(k), []).append(k)
        by_track = {t.object_track_id: t for t in tracks}
        dec_of: dict[str, list[DuplicateResolution]] = {}
        for d in decisions:
            for k in d.track_ids:
                dec_of.setdefault(k, []).append(d)
        out = []
        for members in groups.values():
            members.sort(key=lambda k: (objs[k].t0, k))
            keep = members[0]
            trs = [by_track[k] for k in members]
            obs = [o for k in members for o in objs[k].obs]
            fu = gls(obs, fuse_params) if len(members) > 1 else objs[keep].fused
            dlist = sorted({d.duplicate_resolution_id for k in members for d in dec_of.get(k, [])})
            undecided = any(d.decision == "undecided" for k in members for d in dec_of.get(k, []))
            label = Counter(t.class_label for t in trs).most_common(1)[0][0]
            flags = {
                f
                for t in trs
                for f in t.quality_flags
                if f
                in (
                    QualityFlag.MODEL_UNVALIDATED,
                    QualityFlag.SYNTHETIC_INPUT,
                    QualityFlag.PRIVACY_UNREDACTED,
                    QualityFlag.SINGLE_VIEW,
                )
            }
            if not mc.scale_verified:
                flags.add(QualityFlag.SCALE_UNVERIFIED)
            if att is None:
                flags.add(QualityFlag.IMU_UNAVAILABLE)
            best = by_track[keep].best_evidence_detection_id
            bo = geo.get(best)
            phone = None
            if bo is not None and bo.phone_e is not None:
                lo, la = utm.to_wgs84(np.array([bo.phone_e]), np.array([bo.phone_n]))
                phone = {"type": "Point", "coordinates": [round(float(lo[0]), 8), round(float(la[0]), 8)]}
            common = dict(
                object_location_id=derived_id("loc", man.survey_id, keep),
                survey_id=man.survey_id,
                object_track_id=keep,
                merged_track_ids=members[1:],
                category=by_track[keep].category,
                class_label=label,
                phone_tag_position=phone,
                duplicate_status="merged_duplicates"
                if len(members) > 1
                else ("possible_duplicate_unresolved" if undecided else "unique"),
                duplicate_resolution_ids=dlist,
                provenance=_prov(synthetic, run_id, created, members + [o.det_id for o in obs][:40]),
                quality_flags=sorted(flags, key=lambda f: f.value),
                evidence=list(by_track[keep].evidence)[:20],
            )
            if fu is None:
                reasons = Counter(o.reason for o in obs if o.reason)
                out.append(
                    ObjectLocation(
                        **common,
                        status="unresolved",
                        position=None,
                        unresolved_reason=(
                            "no detection with a reliable range: "
                            + "; ".join(f"{r} (x{c})" for r, c in reasons.most_common(4))
                        )[:500],
                        observations_used=0,
                        observations_rejected=len(obs),
                    )
                )
                continue
            a_, b_, ang, r95 = ellipse(fu.P)
            lo, la = utm.to_wgs84(np.array([fu.x[0]]), np.array([fu.x[1]]))
            ch, off = poses.chainage_and_offset(float(fu.x[0]), float(fu.x[1]))
            pt = (
                None
                if bo is None or bo.phone_e is None
                else float(np.hypot(bo.phone_e - fu.x[0], bo.phone_n - fu.x[1]))
            )
            out.append(
                ObjectLocation(
                    **common,
                    status="resolved",
                    position={"type": "Point", "coordinates": [round(float(lo[0]), 8), round(float(la[0]), 8)]},
                    position_uncertainty={
                        "value": round(float(np.sqrt(np.trace(fu.P) / 2)), 3),
                        "unit": "m",
                        "kind": "std_dev",
                        "confidence_level": 0.68,
                        "method": "GLS of offset-corrected ray/ground points; correlated GNSS and heading errors (tau 30 s); smartphone GNSS floor",
                    },
                    covariance_en_m2=[
                        round(float(fu.P[0, 0]), 5),
                        round(float(fu.P[0, 1]), 5),
                        round(float(fu.P[1, 1]), 5),
                    ],
                    ellipse_semi_major_m=round(a_, 3),
                    ellipse_semi_minor_m=round(b_, 3),
                    ellipse_orientation_deg=round(ang, 2) % 180,
                    radius_95_m=round(r95, 3),
                    local_crs_epsg=poses.epsg,
                    easting_m=round(float(fu.x[0]), 3),
                    northing_m=round(float(fu.x[1]), 3),
                    chainage_m=None if ch is None else round(max(0.0, ch), 3),
                    lateral_offset_m=None if off is None else round(off, 3),
                    observations_used=len(fu.used),
                    observations_rejected=len(obs) - len(fu.used),
                    median_range_m=round(float(np.median([o.range_m for o in fu.used])), 2),
                    phone_tag_offset_m=None if pt is None else round(pt, 2),
                )
            )
        out.sort(key=lambda o: (o.chainage_m if o.chainage_m is not None else 1e12, o.object_location_id))
        w.write_jsonl("object_locations.jsonl", out)
        # ---- CSVs
        p = w.path("detection_geolocations.csv")
        with p.open("w", newline="") as fh:
            cw = csv.writer(fh, lineterminator="\n")
            cw.writerow(
                [
                    "detection_id",
                    "object_track_id",
                    "t_mono_ns",
                    "status",
                    "easting_m",
                    "northing_m",
                    "sigma_total_m",
                    "range_m",
                    "phone_easting_m",
                    "phone_northing_m",
                    "reason",
                ]
            )
            for tr in tracks:
                for did in tr.detection_ids:
                    o = geo[did]
                    st = "" if o.status != "resolved" else round(float(np.sqrt(np.trace(o.cov_total()) / 2)), 3)
                    cw.writerow(
                        [
                            did,
                            tr.object_track_id,
                            o.t_ns,
                            o.status,
                            _r(o.e),
                            _r(o.n),
                            st,
                            _r(o.range_m),
                            _r(o.phone_e),
                            _r(o.phone_n),
                            o.reason or "",
                        ]
                    )
        w.register("detection_geolocations.csv")
        p = w.path("frame_poses.csv")
        with p.open("w", newline="") as fh:
            cw = csv.writer(fh, lineterminator="\n")
            cw.writerow(
                [
                    "t_mono_ns",
                    "easting_m",
                    "northing_m",
                    "sigma_pos_m",
                    "heading_deg",
                    "sigma_heading_deg",
                    "speed_mps",
                    "camera_pitch_deg",
                    "camera_roll_deg",
                    "phone_easting_m",
                    "phone_northing_m",
                    "unavailable_reason",
                ]
            )
            for t in sorted({q.t_mono_ns for q in fq.values() if q.t_mono_ns is not None}):
                ps, why = pose_cache.get(t) or pose_at(t)
                if ps is None:
                    cw.writerow([t] + [""] * 10 + [why])
                else:
                    cw.writerow(
                        [
                            t,
                            _r(ps.e),
                            _r(ps.n),
                            _r(ps.sigma_pos_m),
                            _r(ps.heading_deg),
                            _r(ps.sigma_heading_deg),
                            _r(ps.speed_mps),
                            _r(ps.pitch_deg),
                            _r(ps.roll_deg),
                            _r(ps.phone_e),
                            _r(ps.phone_n),
                            "",
                        ]
                    )
        w.register("frame_poses.csv")
        p = w.path("heading_track.csv")
        with p.open("w", newline="") as fh:
            cw = csv.writer(fh, lineterminator="\n")
            cw.writerow(["t_mono_ns", "heading_deg", "sigma_deg", "yaw_rate_dps", "source"])
            stepn = max(1, int(heading_params.grid_hz))
            for i in range(0, len(hs.t), stepn):
                cw.writerow(
                    [int(hs.t[i]), _r(hs.heading_deg[i]), _r(hs.sigma_deg[i]), _r(hs.yaw_rate_dps[i]), hs.source[i]]
                )
        w.register("heading_track.csv")
        res = [o for o in out if o.status == "resolved"]
        reasons = Counter(o.reason.split(":")[0] for o in geo.values() if o.status != "resolved" and o.reason)
        w.write_json(
            "positioning_summary.json",
            {
                "survey_id": man.survey_id,
                "run_id": run_id,
                "data_status": "synthetic" if synthetic else "inferred",
                "tracks_in": len(tracks),
                "objects_out": len(out),
                "objects_resolved": len(res),
                "objects_unresolved": len(out) - len(res),
                "detections_resolved": sum(o.status == "resolved" for o in geo.values()),
                "detections_unresolved_by_reason": dict(reasons.most_common()),
                "duplicates": dict(Counter(d.decision for d in decisions)),
                "radius_95_m": {
                    "p50": _q([o.radius_95_m for o in res], 50),
                    "p95": _q([o.radius_95_m for o in res], 95),
                },
                "phone_tag_offset_m": {
                    "p50": _q([o.phone_tag_offset_m for o in res if o.phone_tag_offset_m is not None], 50),
                    "p95": _q([o.phone_tag_offset_m for o in res if o.phone_tag_offset_m is not None], 95),
                },
                "heading_calibration": hs.calibration,
                "gnss_floor_m": gnss_floor_m,
                "notes": notes
                + [
                    "object positions are ray/ground intersections from the camera pose, not the phone position",
                    "smartphone GNSS is metre-level: no centimetre-level accuracy is claimed; sigma never below the floor",
                    "not validated against field references yet: run 'margatlas locate validate'",
                ],
            },
        )
        inputs = {
            "manifest.json": msha,
            "ingest_run": ing["run_id"],
            "alignment_run": ali["run_id"],
            "tracking_run": trk["run_id"],
            "mount_calibration.json": sha256_file(mpath),
        }
        if ori:
            inputs["orientation_run"] = ori["run_id"]
        w.finish(run_id, pd, inputs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _r(v, nd=4):
    return "" if v is None or (isinstance(v, float) and not np.isfinite(v)) else round(float(v), nd)


def _q(v, k):
    v = [x for x in v if x is not None]
    return round(float(np.percentile(v, k)), 3) if v else None


def _prov(synthetic, run_id, created, inputs) -> dict:
    return {
        "data_status": "synthetic" if synthetic else "inferred",
        "producer_module": MODULE,
        "producer_version": __version__,
        "algorithm": "gnss_imu_heading_fusion+camera_ray_ground_geolocation+correlated_gls+spatial_dedup",
        "algorithm_version": "0.1.0",
        "run_id": run_id,
        "input_ids": list(inputs)[:50],
        "created_utc": created,
    }
