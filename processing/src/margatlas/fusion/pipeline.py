"""Fusion prototype pipeline: geolocate M06/M07 detections and fuse them into physical-object observations.

Inputs: survey package; its M03 ingest run (frame-time uncertainty); its M04 alignment run (poses, heading, path);
an M05 device + mount calibration; one or more detection runs (M06 ``detections.jsonl`` and/or M07
``visual_detections.jsonl`` + ``asset_observations.jsonl``).

Outputs in ``<runs_dir>/<survey_id>/<run_id>/``: ``geolocated_detections.csv``, ``defect_observations.jsonl``
(DefectObservation), ``asset_observations.jsonl`` (fused AssetObservation with positions), ``fusion_summary.json``,
``run.json``.
"""

from __future__ import annotations

import csv
import json
import shutil
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .. import __version__
from ..alignment.geo import Projector
from ..calibration.workflow import load_projector
from ..contracts.capture import SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import AssetClass, AssetObservation, VisualDetection
from ..contracts.fusion import DefectObservation
from ..contracts.ingest import FrameAssociation
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .fuse import Det, associate, fused_cov
from .geoloc import PoseTrack, ground_pixel, locate

MODULE = "processing.fusion"
DEFECTS = {"pothole", "longitudinal_crack", "transverse_crack", "alligator_crack"}


def _load_dets(run: Path) -> tuple[list[VisualDetection], dict[str, str]]:
    """VisualDetections of a detection run + per-detection classification status (assets) if present."""
    vd = []
    for name in ("detections.jsonl", "visual_detections.jsonl"):
        p = run / name
        if p.is_file():
            vd += [VisualDetection.model_validate_json(x) for x in p.read_text().splitlines() if x.strip()]
    status = {}
    ao = run / "asset_observations.jsonl"
    if ao.is_file():
        for x in ao.read_text().splitlines():
            o = AssetObservation.model_validate_json(x)
            for d in o.detection_ids:
                status[d] = o.classification_status
    if not vd:
        raise ValueError(f"no detections in {run}")
    return vd, status


def fuse_survey(
    pkg: Path,
    ingest_run: Path,
    alignment_run: Path,
    device_cal: Path,
    mount_cal: Path,
    detection_runs: list[Path],
    runs_dir: Path,
    *,
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    for r, mod in ((ingest_run, "processing.ingest"), (alignment_run, "processing.alignment")):
        rec = json.loads((r / "run.json").read_text())
        if rec.get("module") != mod or rec["inputs"].get("manifest.json") != msha:
            raise ValueError(f"{r} is not a {mod} run of this package")
    for r in detection_runs:
        if json.loads((r / "run.json").read_text())["inputs"].get("manifest.json") != msha:
            raise ValueError(f"detection run {r} belongs to another package")
    proj, mc = load_projector(device_cal, mount_cal)
    poses = PoseTrack.from_alignment_run(alignment_run)
    utm = Projector(poses.epsg)
    func = {}
    for fa in (ingest_run / "video").glob("*/frame_association.jsonl"):
        for x in fa.read_text().splitlines():
            a = FrameAssociation.model_validate_json(x)
            func[(a.segment_id, a.frame_index)] = a.t_mono_uncertainty_ns
    params = {"gate": "chi2_2dof_0.99", "max_dist_m": 4.0, "mount_calibration_id": mc.calibration_id}
    extra = "|".join(
        sorted(json.loads((r / "run.json").read_text())["run_id"] for r in detection_runs + [ingest_run, alignment_run])
    )
    run_id = run_id_for(msha, params, MODULE, extra=extra)
    final = runs_dir / man.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(final)
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    try:
        vds, status, src = [], {}, {}
        for r in detection_runs:
            v, st = _load_dets(r)
            vds += v
            status.update(st)
            for d in v:
                src[d.detection_id] = d
        reasons: Counter[str] = Counter()
        det_reason: dict[str, str] = {}
        dets: list[Det] = []
        rows = []
        for d in vds:
            pose = poses.at(d.t_mono_ns) if d.t_mono_ns is not None else None
            u, v = ground_pixel(d.class_label, d.bbox_px)
            gp = proj.project(u, v)
            wp = locate(pose, gp, func.get((d.segment_id, d.frame_index)))
            if wp.e is None:
                reasons[wp.reason.split(":")[0]] += 1
                det_reason[d.detection_id] = wp.reason
            dets.append(
                Det(
                    d.detection_id,
                    d.class_label,
                    d.t_mono_ns,
                    d.score,
                    wp.e,
                    wp.n,
                    wp.cov,
                    (pose["sigma_pos"] ** 2) if pose else None,
                    (d.segment_id, d.frame_index),
                )
            )
            lon = lat = sig = None
            if wp.e is not None:
                lo, la = utm.to_wgs84(np.array([wp.e]), np.array([wp.n]))
                lon, lat, sig = float(lo[0]), float(la[0]), float(np.sqrt(np.trace(wp.cov) / 2))
            rows.append(
                [
                    d.detection_id,
                    d.class_label,
                    d.segment_id,
                    d.frame_index,
                    d.t_mono_ns,
                    round(d.score, 4),
                    "" if wp.e is None else round(wp.e, 3),
                    "" if wp.n is None else round(wp.n, 3),
                    "" if lat is None else round(lat, 8),
                    "" if lon is None else round(lon, 8),
                    "" if sig is None else round(sig, 3),
                    "" if wp.range_m is None else round(wp.range_m, 2),
                    wp.reason or "",
                ]
            )
        p = w.path("geolocated_detections.csv")
        with p.open("w", newline="") as f:
            cw = csv.writer(f, lineterminator="\n")
            cw.writerow(
                [
                    "detection_id",
                    "class_label",
                    "segment_id",
                    "frame_index",
                    "t_mono_ns",
                    "score",
                    "easting_m",
                    "northing_m",
                    "lat_deg",
                    "lon_deg",
                    "sigma_m",
                    "range_m",
                    "unlocated_reason",
                ]
            )
            cw.writerows(rows)
        w.register("geolocated_detections.csv")
        clusters = associate(dets)
        synthetic = man.data_status == "synthetic"
        created = started.isoformat().replace("+00:00", "Z")
        defects, assets = [], []
        for c in sorted(clusters, key=lambda c: (c.label, min(m.t_ns or 0 for m in c.members))):
            ids = sorted(m.det_id for m in c.members)
            members = [src[i] for i in ids]
            track = derived_id("trk", run_id, c.label, *ids)
            flags = set()
            for m in members:
                flags.update(m.quality_flags)
            flags = {
                f
                for f in flags
                if f
                in (
                    QualityFlag.MODEL_UNVALIDATED,
                    QualityFlag.SYNTHETIC_INPUT,
                    QualityFlag.MOTION_BLUR,
                    QualityFlag.LOW_LIGHT,
                    QualityFlag.PRIVACY_UNREDACTED,
                    QualityFlag.FRAME_TIME_ESTIMATED,
                )
            }
            flags.add(QualityFlag.FRAME_TIME_ESTIMATED)
            if len({m.frame_key for m in c.members}) == 1:
                flags.add(QualityFlag.SINGLE_VIEW)
            if not mc.scale_verified:
                flags.add(QualityFlag.SCALE_UNVERIFIED)
            pos = unc = reason = None
            ch = lat_off = None
            if c.located:
                mu = np.linalg.solve(c.info, c.info_vec)
                sig = float(np.sqrt(np.trace(fused_cov(c)) / 2))
                lo, la = utm.to_wgs84(np.array([mu[0]]), np.array([mu[1]]))
                pos = {"type": "Point", "coordinates": [round(float(lo[0]), 8), round(float(la[0]), 8)]}
                unc = {
                    "value": round(sig, 3),
                    "unit": "m",
                    "kind": "std_dev",
                    "confidence_level": 0.68,
                    "method": "inverse-variance fusion of offset projections; floored at pose variance",
                }
                ch, lat_off = poses.chainage_and_offset(float(mu[0]), float(mu[1]))
            else:
                reason = (
                    "no member detection could be ground-projected: "
                    + "; ".join(sorted({det_reason.get(i, "unknown") for i in ids}))
                )[:500]
            prov = {
                "data_status": "synthetic" if synthetic else "inferred",
                "producer_module": MODULE,
                "producer_version": __version__,
                "algorithm": "offset_projection+mahalanobis_association+inverse_variance_fusion",
                "algorithm_version": "0.1.0",
                "run_id": run_id,
                "input_ids": ids,
                "created_utc": created,
            }
            evd = [e for m in members for e in m.evidence][:20]
            ts = [m.t_mono_ns for m in members if m.t_mono_ns is not None]
            flags_l = sorted(flags, key=lambda f: f.value)
            if c.label in DEFECTS:
                defects.append(
                    DefectObservation(
                        defect_observation_id=derived_id("dfo", run_id, track),
                        survey_id=man.survey_id,
                        defect_class=c.label,
                        position=pos,
                        position_uncertainty=unc,
                        position_unavailable_reason=reason,
                        geolocation_method="offset_projection_fused" if pos else "none",
                        local_crs_epsg=poses.epsg if pos else None,
                        chainage_m=None if ch is None else round(ch, 2),
                        lateral_offset_m=None if lat_off is None else round(lat_off, 2),
                        track_id=track,
                        detection_ids=ids,
                        frames_observed=len({m.frame_key for m in c.members}),
                        first_t_mono_ns=min(ts) if ts else None,
                        last_t_mono_ns=max(ts) if ts else None,
                        max_score=round(max(m.score for m in members), 4),
                        mean_score=round(float(np.mean([m.score for m in members])), 4),
                        provenance=prov,
                        quality_flags=flags_l,
                        evidence=evd,
                    )
                )
            else:
                try:
                    aclass = AssetClass(c.label)
                except ValueError:
                    continue
                st = "unsupported" if any(status.get(i, "unsupported") == "unsupported" for i in ids) else "uncertain"
                side = "unknown" if lat_off is None else ("left" if lat_off > 0 else "right")
                assets.append(
                    AssetObservation(
                        asset_observation_id=derived_id("ast", run_id, track),
                        survey_id=man.survey_id,
                        asset_class=aclass,
                        position=pos,
                        position_uncertainty=unc,
                        position_unavailable_reason=reason,
                        geolocation_method="offset_triangulation" if pos else "none",
                        side_of_road=side,
                        detection_ids=ids,
                        classification_status=st,
                        confidence=round(max(m.score for m in members), 4),
                        operational_status="not_assessed" if aclass is AssetClass.streetlight else None,
                        provenance=prov,
                        quality_flags=flags_l,
                        evidence=evd,
                    )
                )
        w.write_jsonl("defect_observations.jsonl", iter(defects))
        w.write_jsonl("asset_observations.jsonl", iter(assets))
        located = [c for c in clusters if c.located]
        w.write_json(
            "fusion_summary.json",
            {
                "survey_id": man.survey_id,
                "detections": len(vds),
                "detections_located": sum(1 for d in dets if d.e is not None),
                "unlocated_reasons": dict(reasons),
                "clusters": len(clusters),
                "clusters_located": len(located),
                "defect_observations": len(defects),
                "asset_observations": len(assets),
                "median_position_sigma_m": round(
                    float(np.median([np.sqrt(np.trace(fused_cov(c)) / 2) for c in located])), 3
                )
                if located
                else None,
                "mount_scale_verified": mc.scale_verified,
                "local_crs_epsg": poses.epsg,
                "notes": [
                    "Positions use the vehicle travelled path (M04) and flat-road projection (M05); not surveyed coordinates.",
                    "Fusion never infers absence; unlocated detections keep null positions.",
                ],
            },
        )
        inputs = {
            "manifest.json": msha,
            "ingest_run.json": sha256_file(ingest_run / "run.json"),
            "alignment_run.json": sha256_file(alignment_run / "run.json"),
            "mount_calibration.json": sha256_file(
                (mount_cal / "mount_calibration.json") if mount_cal.is_dir() else mount_cal
            ),
        }
        for r in detection_runs:
            inputs[f"detection_run/{r.name}/run.json"] = sha256_file(r / "run.json")
        w.finish(run_id, params, inputs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
