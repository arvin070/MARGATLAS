"""M11 pipeline: motion and vibration evidence for one survey.

Inputs: validated package (imu.csv: accelerometer + gyroscope, monotonic clock), its M04 alignment run (GNSS
speed, positions, chainage) and optionally the M05 mount calibration (device -> vehicle axes).

Outputs in ``<runs_dir>/<survey_id>/<run_id>/``::

    vibration_windows.csv   1 s windows: RMS, peak, crest, kurtosis, FFT band shares, dominant / spatial
                            frequency, speed, speed-normalised vibration index (NOT IRI)
    motion_events.jsonl     MotionEvent candidates (never confirmed defects)
    motion_summary.json     mount quality, timing report (gaps, jitter, IMU-GNSS lag), speed model, skipped
                            stationary peaks, CNN-GRU readiness, notes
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

from .. import __version__
from ..alignment.geo import Projector
from ..calibration.frames import r_device_from_camera, r_vehicle_from_camera
from ..contracts.calibration import MountCalibration
from ..contracts.capture import FileRole, SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.motion import MotionEvent
from ..fusion.geoloc import PoseTrack
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from ..positioning.poses import quality_sigma
from .analyse import MotionParams, analyse
from .learning import readiness

MODULE = "processing.motion"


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
    return (
        np.array(ta, np.int64),
        np.array(a).reshape(-1, 3),
        (np.array(tg, np.int64) if tg else None),
        (np.array(g).reshape(-1, 3) if g else None),
    )


def motion_survey(
    pkg: Path,
    alignment_run: Path,
    runs_dir: Path,
    *,
    mount_cal: Path | None = None,
    labels_csv: Path | None = None,
    params: MotionParams = MotionParams(),
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    pkg, runs_dir = Path(pkg), Path(runs_dir)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ali = json.loads((alignment_run / "run.json").read_text())
    if ali.get("module") != "processing.alignment" or ali["inputs"].get("manifest.json") != msha:
        raise ValueError(f"{alignment_run} is not an M04 alignment run of this package")
    if man.file(FileRole.imu) is None:
        raise ValueError("package has no IMU file: motion analysis impossible")
    ta, acc, tg, gyr = _imu(pkg, man)
    notes = []
    if tg is None:
        notes.append("no gyroscope: gravity from accelerometer low-pass; no pitch rate (speed-breaker cue missing)")
    R_vd = None
    mpath = None
    if mount_cal is not None:
        mpath = Path(mount_cal) / "mount_calibration.json" if Path(mount_cal).is_dir() else Path(mount_cal)
        mc = MountCalibration.model_validate_json(mpath.read_text())
        if mc.pitch_deg is not None and mc.roll_deg is not None:
            R_vc = r_vehicle_from_camera(mc.pitch_deg, mc.roll_deg, mc.yaw_deg or 0.0)
            R_vd = R_vc @ r_device_from_camera(mc.display_rotation_deg).T
    poses = PoseTrack.from_alignment_run(alignment_run)
    sp_ok = ~np.isnan(poses.speed)
    t_speed = poses.t[sp_ok] if sp_ok.sum() >= 2 else None
    speed = poses.speed[sp_ok] if sp_ok.sum() >= 2 else None
    if t_speed is None:
        notes.append("no GNSS speed: no speed normalisation, no speed gating, events not typed")
    an = analyse(ta, acc, tg, gyr, t_speed, speed, R_vehicle_from_device=R_vd, params=params)
    utm = Projector(poses.epsg)
    pd = asdict(params) | {"mount_calibration": bool(mpath)}
    extra = "|".join([ali["run_id"]] + ([sha256_file(mpath)] if mpath else []))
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
        lag_t = an.signals.timing.get("imu_to_gnss_lag_s")
        timing_sigma = 0.15 if (an.lag_s != 0.0 or (lag_t is not None and abs(lag_t) < params.min_lag_s)) else 0.3
        okp = ~np.isnan(poses.e)
        flags_base = {QualityFlag.SYNTHETIC_INPUT} if synthetic else set()
        if tg is None:
            flags_base.add(QualityFlag.IMU_UNAVAILABLE)
        evs = []
        for k, e in enumerate(an.events):
            t = e["t_peak"]
            sp = e["features"].get("speed_mps")
            pos = unc = ch = chs = None
            if okp.sum() >= 2 and poses.t[okp][0] <= t <= poses.t[okp][-1]:
                ee = float(np.interp(t, poses.t[okp], poses.e[okp]))
                nn = float(np.interp(t, poses.t[okp], poses.n[okp]))
                sg = quality_sigma(
                    float(np.nanmax(poses.sigma_pos)) if np.isfinite(poses.sigma_pos).any() else None, None
                )
                spv = sp or 0.0
                s_tot = math.hypot(sg, spv * timing_sigma)
                lo, la = utm.to_wgs84(np.array([ee]), np.array([nn]))
                pos = {"type": "Point", "coordinates": [round(float(lo[0]), 8), round(float(la[0]), 8)]}
                unc = {
                    "value": round(s_tot, 3),
                    "unit": "m",
                    "kind": "std_dev",
                    "confidence_level": 0.68,
                    "method": "GNSS sigma (+) speed x timing sigma; vehicle position, not the defect",
                }
                c, _ = poses.chainage_and_offset(ee, nn)
                ch, chs = (None if c is None else round(max(0.0, c), 2)), round(s_tot, 2)
            flags = set(flags_base)
            evs.append(
                MotionEvent(
                    motion_event_id=derived_id("mev", run_id, k, e["t_peak"]),
                    survey_id=man.survey_id,
                    candidate_type=e["candidate_type"],
                    t_start_mono_ns=e["t_start"],
                    t_peak_mono_ns=e["t_peak"],
                    t_end_mono_ns=e["t_end"],
                    duration_s=max(e["duration_s"], 0.01),
                    timing_uncertainty_s=timing_sigma,
                    speed_mps=sp,
                    speed_uncertainty_mps=0.2 if sp is not None else None,
                    vehicle_position=pos,
                    vehicle_position_uncertainty=unc,
                    local_crs_epsg=poses.epsg if pos else None,
                    chainage_m=ch,
                    chainage_uncertainty_m=chs,
                    features={k2: (None if v is None else float(v)) for k2, v in e["features"].items()},
                    rule_scores=e["rule_scores"],
                    rule_explanation=e["explanation"],
                    mount_quality=an.mount["grade"],
                    quality_indicators={
                        "orientation_source": an.signals.orientation_source,
                        "forward_axis_source": an.signals.forward_source,
                        "imu_gnss_lag_applied_s": an.lag_s,
                        "accelerometer_rate_hz": an.signals.timing.get("accelerometer", {}).get("rate_hz"),
                        "gps_speed_available": sp is not None,
                    },
                    provenance={
                        "data_status": "synthetic" if synthetic else "inferred",
                        "producer_module": MODULE,
                        "producer_version": __version__,
                        "algorithm": "gravity_compensation+bandpass+peaks+fft+explainable_rules",
                        "algorithm_version": "0.1.0",
                        "run_id": run_id,
                        "created_utc": created,
                    },
                    quality_flags=sorted(flags, key=lambda f: f.value),
                    evidence=[
                        {
                            "evidence_id": derived_id("evd", run_id, "imu", k),
                            "kind": "imu_window",
                            "survey_id": man.survey_id,
                            "path": man.file(FileRole.imu).path,
                            "t_mono_start_ns": e["t_start"] - int(1e9),
                            "t_mono_end_ns": e["t_end"] + int(1e9),
                        }
                    ],
                )
            )
        w.write_jsonl("motion_events.jsonl", evs)
        cols = [
            "t_mono_ns",
            "valid_fraction",
            "speed_mps",
            "rms_z",
            "peak_abs_z",
            "crest",
            "kurtosis",
            "dominant_hz",
            "spatial_freq_cpm",
            "e_0p5_3hz",
            "e_3_8hz",
            "e_8_20hz",
            "rms_hf",
            "rms_per_speed",
            "pitch_rate_rms",
            "vib_index",
            "vib_z",
        ]
        p = w.path("vibration_windows.csv")
        with p.open("w", newline="") as fh:
            cw = csv.writer(fh, lineterminator="\n")
            cw.writerow(cols)
            for r in an.windows:
                cw.writerow(["" if r.get(c) is None else r.get(c) for c in cols])
        w.register("vibration_windows.csv")
        w.write_json(
            "motion_summary.json",
            {
                "survey_id": man.survey_id,
                "run_id": run_id,
                "data_status": "synthetic" if synthetic else "inferred",
                "events_by_type": dict(Counter(e.candidate_type for e in evs)),
                "skipped_stationary_peaks": len(an.skipped_peaks),
                "mount_quality": an.mount,
                "timing": an.signals.timing,
                "imu_gnss_lag_applied_s": an.lag_s,
                "orientation_source": an.signals.orientation_source,
                "forward_axis_source": an.signals.forward_source,
                "speed_model": an.speed_model,
                "cnn_gru_readiness": readiness(labels_csv),
                "notes": notes
                + [
                    "vibration indices are smartphone accelerations of this vehicle + mount: NOT IRI",
                    "every event is a candidate; a vibration peak alone is never a confirmed pothole",
                    "no vibration does not mean no defect (the wheels may have missed it)",
                ],
            },
        )
        inputs = {"manifest.json": msha, "alignment_run": ali["run_id"]}
        if mpath:
            inputs["mount_calibration.json"] = sha256_file(mpath)
        w.finish(run_id, pd, inputs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
