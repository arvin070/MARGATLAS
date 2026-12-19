"""M08 pipeline: carriageway width along a survey.

Inputs: validated package; its M03 ingest run (sampled frames, frame times, frame quality); its M04 alignment run
(poses, travelled path, chainage, road segments); M05 device + mount calibration; optionally the M05 orientation
run of this package (IMU pitch/roll correction; required unless ``imu_correction=False``) and detection runs
whose boxes mark occluding objects.

Outputs in ``<runs_dir>/<survey_id>/<run_id>/``::

    cross_sections.csv     every attempted cross-section (valid and rejected, with reason and uncertainty parts)
    width_samples.jsonl    WidthSample per cross-section (measurement_kind = cross_section)
    width_profile.csv      chainage-bin profile
    width_profile.jsonl    WidthSample per bin (measurement_kind = profile_bin)
    narrow_sections.jsonl  NarrowRoadSection candidates (unreviewed)
    width_summary.json     coverage, rejection reasons, orientation and refinement statistics, parameters
    overlays/*.jpg         BEV overlays of some measured frames (unredacted imagery: local only)
    run.json
"""

from __future__ import annotations

import csv
import json
import math
import shutil
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from .. import __version__
from ..alignment.geo import Projector
from ..calibration.intrinsics import scale_profile
from ..calibration.workflow import load_device_calibration, load_projector
from ..contracts.capture import SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import RoadSegment, VisualDetection, WidthSample
from ..contracts.ingest import FrameQuality
from ..contracts.width import NarrowRoadSection
from ..fusion.geoloc import PoseTrack
from ..ingest import video as vid
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .attitude import AttitudeTrack, static_attitude
from .ipm import BevGrid, CameraPose, PoseSigmas
from .profile import ProfileParams, aggregate, narrow_sections
from .section import SectionConfig, measure_frame, survey_pitch_bias
from .segment import SegConfig

MODULE = "processing.width"
OCCLUDER_LABELS = {"vehicle", "car", "truck", "bus", "motorcycle", "bicycle", "auto_rickshaw", "person", "animal"}


@dataclass(frozen=True)
class WidthParams:
    imu_correction: bool = True
    survey_pitch_bias: bool = True
    refine_pitch: bool = True
    reject_motion_blur: bool = True
    reject_low_light: bool = True
    allow_poor_mount: bool = False
    sigma_px: float = 1.0
    static_sigma_pitch_dynamic_deg: float = 0.8  # without IMU correction: unmodelled dive/squat
    static_sigma_roll_dynamic_deg: float = 1.5  # without IMU correction: unmodelled body roll / lean
    imu_sigma_deg: float = 0.2
    max_overlays: int = 20
    profile: ProfileParams = field(default_factory=ProfileParams)
    grid: BevGrid = field(default_factory=BevGrid)
    section: SectionConfig = field(default_factory=SectionConfig)
    seg: SegConfig = field(default_factory=SegConfig)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["section"]["stations_m"] = list(d["section"]["stations_m"])
        return d


def _check_run(run: Path, module: str, msha: str) -> dict:
    rec = json.loads((run / "run.json").read_text())
    if rec.get("module") != module or rec.get("inputs", {}).get("manifest.json") != msha:
        raise ValueError(f"{run} is not a {module} run of this package")
    return rec


def _occluders(runs: list[Path], msha: str) -> dict[tuple[str, int], list[tuple[float, float, float, float]]]:
    out: dict[tuple[str, int], list] = {}
    for r in runs:
        if json.loads((r / "run.json").read_text()).get("inputs", {}).get("manifest.json") != msha:
            raise ValueError(f"occluder run {r} belongs to another package")
        for name in ("detections.jsonl", "visual_detections.jsonl"):
            p = r / name
            if not p.is_file():
                continue
            for line in p.read_text().splitlines():
                if line.strip():
                    d = VisualDetection.model_validate_json(line)
                    if d.class_label in OCCLUDER_LABELS:
                        out.setdefault((d.segment_id, d.frame_index), []).append(tuple(d.bbox_px))
    return out


def measure_survey(
    pkg: Path,
    ingest_run: Path,
    alignment_run: Path,
    device_cal: Path,
    mount_cal: Path,
    runs_dir: Path,
    *,
    orientation_run: Path | None = None,
    occluder_runs: list[Path] = (),
    params: WidthParams = WidthParams(),
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    pkg, runs_dir = Path(pkg), Path(runs_dir)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ing_rec = _check_run(ingest_run, "processing.ingest", msha)
    ali_rec = _check_run(alignment_run, "processing.alignment", msha)
    mpath = Path(mount_cal) / "mount_calibration.json" if Path(mount_cal).is_dir() else Path(mount_cal)
    if params.imu_correction:
        if orientation_run is None:
            raise ValueError(
                "IMU pitch/roll correction needs the M05 orientation run of this package (margatlas calibrate "
                "orient); pass imu_correction=False / --no-imu-correction to use the static mount only"
            )
        ori_rec = _check_run(orientation_run, "processing.orientation", msha)
        if ori_rec["inputs"].get("mount_calibration.json") != sha256_file(mpath):
            raise ValueError("orientation run was made with a different mount calibration")
    proj, mc = load_projector(device_cal, mount_cal)
    dc = load_device_calibration(device_cal)
    if mc.height_m is None or mc.pitch_deg is None or mc.roll_deg is None:
        raise ValueError("mount calibration has no height or orientation: no metric scale, width cannot be measured")
    if mc.grade == "poor" and not params.allow_poor_mount:
        raise ValueError(f"mount calibration grade is poor ({'; '.join(mc.grade_reasons)}): re-calibrate the mount")
    K0, dist = proj.K, proj.dist
    m = proj.m
    poses = PoseTrack.from_alignment_run(alignment_run)
    utm = Projector(poses.epsg)
    segs = [
        RoadSegment.model_validate_json(x)
        for x in (alignment_run / "road_segments.jsonl").read_text().splitlines()
        if x.strip()
    ]
    track = AttitudeTrack.from_orientation_run(orientation_run) if params.imu_correction else None
    occ = _occluders(list(occluder_runs), msha)
    synthetic = man.data_status == "synthetic"
    pdict = params.to_dict() | {"device_calibration_id": dc.calibration_id, "mount_calibration_id": mc.calibration_id}
    extra = "|".join(
        [ing_rec["run_id"], ali_rec["run_id"], sha256_file(mpath)]
        + ([json.loads((orientation_run / "run.json").read_text())["run_id"]] if orientation_run else [])
        + sorted(json.loads((r / "run.json").read_text())["run_id"] for r in occluder_runs)
    )
    run_id = run_id_for(msha, pdict, MODULE, extra=extra)
    final = runs_dir / man.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(final)
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    created = started.isoformat().replace("+00:00", "Z")
    base_flags = {QualityFlag.SYNTHETIC_INPUT} if synthetic else set()
    if not mc.scale_verified:
        base_flags.add(QualityFlag.SCALE_UNVERIFIED)
    if dc.intrinsics.source == "nominal_fov":
        base_flags.add(QualityFlag.INTRINSICS_NOMINAL)
    notes = []
    try:
        rows: list[dict] = []
        n_overlay = 0

        def frames():
            for vs in man.video_segments:
                fqp = ingest_run / "video" / vs.segment_id / "frame_quality.jsonl"
                if not fqp.is_file():
                    continue
                fq = {
                    q.frame_index: q
                    for q in (FrameQuality.model_validate_json(x) for x in fqp.read_text().splitlines() if x.strip())
                }
                wanted = {i for i, q in fq.items() if q.t_mono_ns is not None}
                K = None
                for fi, img in vid.iter_frames(pkg / vs.video_path, wanted):
                    if K is None:
                        hh, ww = img.shape[:2]
                        ci = dc.intrinsics
                        K = (
                            K0
                            if (ww, hh) == (ci.width_px, ci.height_px)
                            else scale_profile(K0, (ci.width_px, ci.height_px), (ww, hh))
                        )
                    yield vs, fi, fq[fi], img, K

        for vs in man.video_segments:
            if not (ingest_run / "video" / vs.segment_id / "frame_quality.jsonl").is_file():
                notes.append(f"{vs.segment_id}: no frame_quality.jsonl in the ingest run (no sampled frames)")
        bias = None
        if params.survey_pitch_bias:  # pass 1: parallel-edge pitch evidence of every usable frame
            deltas = []
            for vs, fi, q, img, K in frames():
                d = _frame_pitch_delta(img, q, K, dist, m, mc, track, params, occ.get((vs.segment_id, fi), []))
                if d is not None:
                    deltas.append(d)
            bias = survey_pitch_bias(deltas)
            if bias is None:
                notes.append(
                    f"survey pitch bias not applied: {len(deltas)} frames with a pitch check (need >= 10) or the "
                    "estimate exceeds 1 deg (recalibrate the mount)"
                )
        for vs, fi, q, img, K in frames():
            fr_rows = _frame(
                img,
                fi,
                q,
                vs.segment_id,
                K,
                dist,
                m,
                mc,
                track,
                params,
                occ.get((vs.segment_id, fi), []),
                poses,
                utm,
                bias,
            )
            ov = fr_rows[-1].pop("_overlay", None) if fr_rows else None
            for r_ in fr_rows:
                r_["video_path"] = vs.video_path
            if ov is not None and n_overlay < params.max_overlays:
                rel = f"overlays/{vs.segment_id}_f{fi:06d}.jpg"
                cv2.imwrite(str(w.path(rel)), ov, [cv2.IMWRITE_JPEG_QUALITY, 85])
                w.register(rel)
                n_overlay += 1
            rows += fr_rows
        for r in rows:
            ch = r.get("chainage_m")
            r["road_segment_id"] = next(
                (s.road_segment_id for s in segs if ch is not None and s.chainage_start_m <= ch < s.chainage_end_m),
                segs[-1].road_segment_id if segs and ch is not None and ch >= segs[-1].chainage_end_m - 1e-6 else None,
            )
            r["id"] = derived_id("wid", run_id, r["segment_id"], r["frame_index"], r["station_x_m"])
        _write_csv(w, rows)
        samples = []
        for r in rows:
            if r["chainage_m"] is None or r["road_segment_id"] is None:
                continue
            samples.append(_sample(r, man.survey_id, run_id, mc, dc, created, base_flags, synthetic))
        w.write_jsonl("width_samples.jsonl", samples)
        bins = aggregate(rows, params.profile)
        prof = []
        for b in bins:
            if b["road_segment_id"] is None:
                continue
            b["id"] = derived_id("wid", run_id, "bin", b["bin"])
            prof.append(_bin_sample(b, man.survey_id, run_id, mc, dc, created, base_flags, synthetic, utm, poses))
        w.write_jsonl("width_profile.jsonl", prof)
        _write_profile_csv(w, bins)
        nar = []
        for k, s in enumerate(narrow_sections([b for b in bins if b["road_segment_id"]], params.profile)):
            ids = [b["id"] for b in bins if b["bin"] in s["bins"]]
            nar.append(
                NarrowRoadSection(
                    narrow_section_id=derived_id("nrs", run_id, s["kind"], s["chainage_start_m"]),
                    survey_id=man.survey_id,
                    road_segment_ids=s["road_segment_ids"],
                    kind=s["kind"],
                    chainage_start_m=s["chainage_start_m"],
                    chainage_end_m=s["chainage_end_m"],
                    min_width_m=s["min_width_m"],
                    min_width_uncertainty=_unc(s["min_width_sigma_m"], "profile bin aggregate (see docs/WIDTH.md)"),
                    reference_width_m=s["reference_width_m"],
                    z_score=params.profile.z,
                    width_sample_ids=ids,
                    provenance=_prov(synthetic, run_id, created, ids),
                    quality_flags=sorted(base_flags, key=lambda f: f.value),
                    evidence=[
                        dict(
                            evidence_id=derived_id("evd", run_id, "nrs", k, i),
                            kind="record",
                            survey_id=man.survey_id,
                            record_id=i,
                        )
                        for i in ids[:20]
                    ],
                )
            )
        w.write_jsonl("narrow_sections.jsonl", nar)
        w.write_json(
            "width_summary.json",
            _summary(man, run_id, rows, bins, nar, mc, dc, params, notes, synthetic, track is not None)
            | {
                "survey_pitch_bias_deg": None if bias is None else round(bias[0], 4),
                "survey_pitch_bias_sigma_deg": None if bias is None else round(bias[1], 4),
                "survey_pitch_bias_frames": None if bias is None else bias[2],
            },
        )
        inputs = {
            "manifest.json": msha,
            "mount_calibration.json": sha256_file(mpath),
            "ingest_run": ing_rec["run_id"],
            "alignment_run": ali_rec["run_id"],
        }
        if orientation_run:
            inputs["orientation_run"] = json.loads((orientation_run / "run.json").read_text())["run_id"]
        w.finish(run_id, pdict, inputs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _frame_pitch_delta(img, q, K, dist, m, mc, track, params: WidthParams, boxes) -> float | None:
    att = track.at(q.t_mono_ns, mc.pitch_deg) if track is not None else static_attitude(mc.pitch_deg, mc.roll_deg)
    flags = {f.value for f in q.quality_flags}
    if not att.allowed or (params.reject_motion_blur and "MOTION_BLUR" in flags):
        return None
    if params.reject_low_light and "LOW_LIGHT" in flags:
        return None
    pose = CameraPose(m.height_m, att.pitch_deg, att.roll_deg, m.yaw_deg, m.lateral_offset_m)
    fr = measure_frame(
        img,
        K,
        dist,
        pose,
        _sig(params, m, track is not None, None),
        grid=params.grid,
        seg_cfg=params.seg,
        cfg=params.section,
        occluder_boxes=boxes,
    )
    return fr.metrics.get("pitch_check_delta_deg") if fr.code is None else None


def _sig(params: WidthParams, m, imu: bool, bias) -> PoseSigmas:
    sdyn_p, sdyn_r = (
        (params.imu_sigma_deg, params.imu_sigma_deg)
        if imu
        else (params.static_sigma_pitch_dynamic_deg, params.static_sigma_roll_dynamic_deg)
    )
    sp = bias[1] if bias is not None else m.sigma_pitch_deg
    return PoseSigmas(params.sigma_px, m.sigma_height_m, sp, m.sigma_roll_deg, m.sigma_yaw_deg, sdyn_p, sdyn_r)


def _frame(
    img, fi, q: FrameQuality, seg_id, K, dist, m, mc, track, params: WidthParams, boxes, poses, utm, bias=None
) -> list[dict]:
    st = list(params.section.stations_m)
    base = {"segment_id": seg_id, "frame_index": fi, "t_mono_ns": q.t_mono_ns, "frame_key": (seg_id, fi)}
    att = track.at(q.t_mono_ns, mc.pitch_deg) if track is not None else static_attitude(mc.pitch_deg, mc.roll_deg)
    pw = poses.at(q.t_mono_ns)
    veh_ch = poses.chainage_and_offset(pw["e"], pw["n"])[0] if pw else None

    def reject(code, reason):
        return [
            base
            | {
                "station_x_m": x,
                "status": "rejected",
                "code": code,
                "reason": reason,
                "chainage_m": None if veh_ch is None else round(veh_ch + x, 3),
                "chainage_approximate": True,
                "orientation_source": att.source,
                "camera_pitch_deg": att.pitch_deg,
                "camera_roll_deg": att.roll_deg,
            }
            for x in st
        ]

    flags = {f.value for f in q.quality_flags}
    if params.reject_motion_blur and "MOTION_BLUR" in flags:
        return reject("frame_quality", "frame flagged MOTION_BLUR by M03")
    if params.reject_low_light and "LOW_LIGHT" in flags:
        return reject("frame_quality", "frame flagged LOW_LIGHT by M03")
    if not att.allowed:
        return reject(att.code, att.reason)
    pb = bias[0] if bias is not None else 0.0
    pose = CameraPose(m.height_m, att.pitch_deg + pb, att.roll_deg, m.yaw_deg, m.lateral_offset_m)
    sig = _sig(params, m, track is not None, bias)
    fr = measure_frame(
        img,
        K,
        dist,
        pose,
        sig,
        grid=params.grid,
        seg_cfg=params.seg,
        cfg=params.section,
        occluder_boxes=boxes,
        refine_pitch=params.refine_pitch,
    )
    pu = fr.pose_used or pose
    out = []
    for cs in fr.sections:
        r = base | {
            "station_x_m": cs.station_x_m,
            "status": cs.status,
            "code": cs.code,
            "reason": cs.reason,
            "orientation_source": att.source,
            "camera_pitch_deg": round(pu.pitch_deg, 4),
            "camera_roll_deg": round(pu.roll_deg, 4),
            "pitch_refinement_deg": fr.metrics.get("pitch_refinement_deg"),
            "pitch_check_z": fr.metrics.get("pitch_check_z"),
            "occluded": cs.occluded,
        }
        if cs.centre_xy is not None and pw is not None:
            psi = math.radians(pw["heading_deg"])
            f = np.array([math.sin(psi), math.cos(psi)])
            lft = np.array([-math.cos(psi), math.sin(psi)])
            x, y = cs.centre_xy
            e, n = np.array([pw["e"], pw["n"]]) + x * f + y * lft
            ch, off = poses.chainage_and_offset(float(e), float(n))
            lo, la = utm.to_wgs84(np.array([e]), np.array([n]))
            r |= {
                "easting_m": float(e),
                "northing_m": float(n),
                "lon_deg": round(float(lo[0]), 8),
                "lat_deg": round(float(la[0]), 8),
                "chainage_m": None if ch is None else round(ch, 3),
            }
            r["chainage_approximate"] = False
        else:
            r["chainage_m"] = None if veh_ch is None else round(veh_ch + cs.station_x_m, 3)
            r["chainage_approximate"] = True
        if cs.status == "ok":
            comp = cs.sigma_components
            r |= {
                "width_m": cs.width_m,
                "surface_width_m": cs.surface_width_m,
                "sigma_m": cs.sigma_m,
                "sigma_components": comp,
                "sigma_static_m": comp["mount_static"],
                "sigma_random_m": math.sqrt(
                    comp["edge_px"] ** 2 + comp["segmentation"] ** 2 + comp["attitude_dynamic"] ** 2
                ),
                "confidence": cs.confidence,
                "shoulder_status": cs.shoulder_status,
                "shoulder_left_m": cs.shoulder_left_m,
                "shoulder_right_m": cs.shoulder_right_m,
                "edge_source_left": cs.edge_source_left,
                "edge_source_right": cs.edge_source_right,
            }
        out.append(r)
    if params.max_overlays and fr.bev is not None and fr.seg is not None and any(c.status == "ok" for c in fr.sections):
        ov = fr.bev.image.copy()
        ov[fr.seg.mask] = (0.6 * ov[fr.seg.mask] + np.array([0, 90, 0])).astype(np.uint8)
        ov[fr.seg.marking] = (0, 0, 255)
        g = params.grid
        for cs in fr.sections:
            if cs.status == "ok":
                c = np.array(cs.centre_xy)
                nn = np.array(cs.normal)
                a = c + nn * (cs.width_m / 2)
                b = c - nn * (cs.width_m / 2)
                pa = (int(g.col_of_y(a[1])), int(g.row_of_x(a[0])))
                pb = (int(g.col_of_y(b[1])), int(g.row_of_x(b[0])))
                cv2.line(ov, pa, pb, (255, 255, 0), 1)
        out[-1]["_overlay"] = cv2.flip(ov, 0)  # far at the top
    return out


def _unc(v: float, method: str) -> dict:
    return {"value": round(float(v), 4), "unit": "m", "kind": "std_dev", "confidence_level": 0.68, "method": method}


def _prov(synthetic: bool, run_id: str, created: str, inputs: list[str]) -> dict:
    return {
        "data_status": "synthetic" if synthetic else "inferred",
        "producer_module": MODULE,
        "producer_version": __version__,
        "algorithm": "ipm+appearance_segmentation+perpendicular_cross_sections+imu_and_parallel_edge_pitch",
        "algorithm_version": "0.1.0",
        "run_id": run_id,
        "input_ids": inputs[:50],
        "created_utc": created,
    }


def _sample(r, survey_id, run_id, mc, dc, created, base_flags, synthetic) -> WidthSample:
    flags = set(base_flags)
    if r.get("occluded"):
        flags.add(QualityFlag.OCCLUDED)
    ok = r["status"] == "ok"
    pos = {"type": "Point", "coordinates": [r["lon_deg"], r["lat_deg"]]} if r.get("lon_deg") is not None else None
    return WidthSample(
        width_sample_id=r["id"],
        survey_id=survey_id,
        road_segment_id=r["road_segment_id"],
        chainage_m=max(0.0, r["chainage_m"]),
        t_mono_ns=r["t_mono_ns"],
        position=pos,
        width_m=r.get("width_m") if ok else None,
        width_uncertainty=_unc(r["sigma_m"], "first-order: edge pixels, segmentation, mount, attitude") if ok else None,
        width_unavailable_reason=None if ok else f"{r['code']}: {r['reason']}"[:500],
        method="monocular_ground_plane",
        provenance=_prov(synthetic, run_id, created, []),
        quality_flags=sorted(flags, key=lambda f: f.value),
        evidence=[
            dict(
                evidence_id=derived_id("evd", run_id, r["segment_id"], r["frame_index"]),
                kind="video_frame",
                survey_id=survey_id,
                path=r["video_path"],
                frame_index=r["frame_index"],
                t_mono_start_ns=r["t_mono_ns"],
                note="supporting frame; chainage approximate (vehicle chainage + station)"
                if r["chainage_approximate"]
                else None,
            )
        ],
        measurement_kind="cross_section",
        rejection_code=None if ok else r["code"],
        segment_id=r["segment_id"],
        frame_index=r["frame_index"],
        device_calibration_id=dc.calibration_id,
        mount_calibration_id=mc.calibration_id,
        scale_source="calibrated_mount_height",
        orientation_source=r["orientation_source"],
        camera_pitch_deg=r.get("camera_pitch_deg"),
        camera_roll_deg=r.get("camera_roll_deg"),
        station_forward_m=r["station_x_m"],
        confidence=r.get("confidence") if ok else None,
        surface_width_m=r.get("surface_width_m") if ok else None,
        shoulder_status=r.get("shoulder_status") if ok else None,
        shoulder_left_m=r.get("shoulder_left_m") if ok else None,
        shoulder_right_m=r.get("shoulder_right_m") if ok else None,
        edge_source_left=r.get("edge_source_left") if ok else None,
        edge_source_right=r.get("edge_source_right") if ok else None,
        sigma_components_m=r.get("sigma_components") if ok else None,
    )


def _bin_sample(b, survey_id, run_id, mc, dc, created, base_flags, synthetic, utm, poses) -> WidthSample:
    ok = b["width_m"] is not None
    pos = None
    if poses.path is not None:
        pt = poses.path.interpolate(_planar_from_chainage(poses, b["chainage_m"]))
        lo, la = utm.to_wgs84(np.array([pt.x]), np.array([pt.y]))
        pos = {"type": "Point", "coordinates": [round(float(lo[0]), 8), round(float(la[0]), 8)]}
    return WidthSample(
        width_sample_id=b["id"],
        survey_id=survey_id,
        road_segment_id=b["road_segment_id"],
        chainage_m=b["chainage_m"],
        t_mono_ns=b["t_mono_ns"],
        position=pos,
        width_m=b["width_m"],
        width_uncertainty=_unc(b["sigma_m"], "median of frames; random/sqrt(n) + static mount (correlated)")
        if ok
        else None,
        width_unavailable_reason=None if ok else b["reason"][:500],
        method="monocular_ground_plane",
        provenance=_prov(synthetic, run_id, created, b["member_ids"]),
        quality_flags=sorted(base_flags, key=lambda f: f.value),
        evidence=[
            dict(
                evidence_id=derived_id("evd", run_id, "bin", b["bin"], i),
                kind="record",
                survey_id=survey_id,
                record_id=m,
            )
            for i, m in enumerate((b["member_ids"] or b["attempt_ids"])[:20])
        ],
        measurement_kind="profile_bin",
        rejection_code=None if ok else b["code"],
        frames_used=b["frames"],
        measurements_used=b["valid"],
        device_calibration_id=dc.calibration_id,
        mount_calibration_id=mc.calibration_id,
        scale_source="calibrated_mount_height",
        confidence=b.get("confidence") if ok else None,
        surface_width_m=b.get("surface_width_m") if ok else None,
    )


def _planar_from_chainage(poses: PoseTrack, ch: float) -> float:
    verts = np.asarray(poses.path.coords)
    planar = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(verts, axis=0).T))])
    return float(np.interp(ch, poses.path_chainage, planar))


CSV_COLS = [
    "id",
    "segment_id",
    "frame_index",
    "t_mono_ns",
    "station_x_m",
    "status",
    "code",
    "reason",
    "width_m",
    "surface_width_m",
    "sigma_m",
    "sigma_static_m",
    "sigma_random_m",
    "confidence",
    "shoulder_status",
    "shoulder_left_m",
    "shoulder_right_m",
    "edge_source_left",
    "edge_source_right",
    "orientation_source",
    "camera_pitch_deg",
    "camera_roll_deg",
    "pitch_refinement_deg",
    "pitch_check_z",
    "chainage_m",
    "chainage_approximate",
    "easting_m",
    "northing_m",
    "road_segment_id",
]


def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return f"{v:.4f}"
    return v


def _write_csv(w: RunWriter, rows: list[dict]) -> None:
    p = w.path("cross_sections.csv")
    with p.open("w", newline="") as f:
        cw = csv.writer(f, lineterminator="\n")
        cw.writerow(CSV_COLS)
        for r in rows:
            cw.writerow([_fmt(r.get(c)) for c in CSV_COLS])
    w.register("cross_sections.csv")


def _write_profile_csv(w: RunWriter, bins: list[dict]) -> None:
    cols = [
        "chainage_start_m",
        "chainage_end_m",
        "road_segment_id",
        "width_m",
        "sigma_m",
        "sigma_random_m",
        "sigma_static_m",
        "frames",
        "valid",
        "attempted",
        "surface_width_m",
        "confidence",
        "code",
    ]
    p = w.path("width_profile.csv")
    with p.open("w", newline="") as f:
        cw = csv.writer(f, lineterminator="\n")
        cw.writerow(cols)
        for b in bins:
            cw.writerow([_fmt(b.get(c)) for c in cols])
    w.register("width_profile.csv")


def _summary(man, run_id, rows, bins, nar, mc, dc, params, notes, synthetic, imu) -> dict:
    ok = [r for r in rows if r["status"] == "ok"]
    codes = Counter(r["code"] for r in rows if r["status"] != "ok")
    frames = {r["frame_key"] for r in rows}
    fok = {r["frame_key"] for r in ok}
    traversed = [b for b in bins if b["attempted"]]
    ref = [r["pitch_refinement_deg"] for r in ok if r.get("pitch_refinement_deg") is not None]

    def q(a, k):
        return round(float(np.percentile(a, k)), 4) if len(a) else None

    wv = np.array([r["width_m"] for r in ok])
    return {
        "survey_id": man.survey_id,
        "run_id": run_id,
        "data_status": "synthetic" if synthetic else "inferred",
        "device_calibration_id": dc.calibration_id,
        "mount_calibration_id": mc.calibration_id,
        "mount_scale_verified": mc.scale_verified,
        "orientation": "mount_plus_imu" if imu else "mount_static",
        "pitch_refinement": params.refine_pitch,
        "frames": len(frames),
        "frames_with_valid_width": len(fok),
        "cross_sections_attempted": len(rows),
        "cross_sections_valid": len(ok),
        "coverage_cross_sections": round(len(ok) / len(rows), 4) if rows else 0.0,
        "bins_traversed": len(traversed),
        "bins_with_width": sum(b["width_m"] is not None for b in traversed),
        "coverage_bins": round(sum(b["width_m"] is not None for b in traversed) / len(traversed), 4)
        if traversed
        else 0.0,
        "rejections": dict(codes.most_common()),
        "width_m": {"p05": q(wv, 5), "p50": q(wv, 50), "p95": q(wv, 95)},
        "sigma_m": {
            "p50": q(np.array([r["sigma_m"] for r in ok]), 50),
            "p95": q(np.array([r["sigma_m"] for r in ok]), 95),
        },
        "pitch_refinement_deg": {"p50_abs": q(np.abs(ref), 50), "p95_abs": q(np.abs(ref), 95)} if ref else None,
        "camera_pitch_used_deg": {
            "p05": q(np.array([r["camera_pitch_deg"] for r in ok]), 5),
            "p95": q(np.array([r["camera_pitch_deg"] for r in ok]), 95),
        },
        "camera_roll_used_deg": {
            "p05": q(np.array([r["camera_roll_deg"] for r in ok]), 5),
            "p95": q(np.array([r["camera_roll_deg"] for r in ok]), 95),
        },
        "narrow_sections": {k: sum(n.kind == k for n in nar) for k in ("below_threshold", "local_constriction")},
        "notes": notes
        + [
            "metric scale from the calibrated mount height only; no relative monocular depth is used",
            "widths are NOT field-validated: run 'margatlas width validate' against independent tape/wheel references",
            "provisional research target MAE 0.30 m is not a demonstrated result",
        ]
        + (["SYNTHETIC package: nothing here is a field result"] if synthetic else []),
    }
