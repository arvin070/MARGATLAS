"""Per-survey orientation run: complementary-filter attitude, gravity-compensated acceleration and
per-sample eligibility for ground projection relative to the mount calibration.

    <runs_dir>/<survey_id>/<run_id>/orientation.csv       (decimated to output_hz)
    <runs_dir>/<survey_id>/<run_id>/orientation_summary.json
    <runs_dir>/<survey_id>/<run_id>/run.json

Eligibility rules: roll relative to the road = mount roll + (roll_gravity - reference roll), assuming
negligible crossfall (two-wheeler lean shows up here); projection is disallowed when |roll| exceeds
the limit, or when the pitch deviation from the reference exceeds max_pitch_dev_deg (slope change,
braking dive, vertical curve: the flat-plane-under-the-vehicle model may not hold).
"""

from __future__ import annotations

import csv
import json
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ..contracts.calibration import MountCalibration
from ..contracts.capture import FileRole, SurveyManifest
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import ValidationConfig, sha256_file, validate_package
from .orientation import FilterConfig, complementary_filter

MODULE = "processing.orientation"


def orient_survey(
    pkg: Path,
    runs_dir: Path,
    mount_cal: Path,
    *,
    output_hz: float = 10.0,
    max_pitch_dev_deg: float = 2.0,
    max_abs_roll_deg: float = 15.0,
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    rep = validate_package(pkg, ValidationConfig(probe_video=False))
    if not rep.valid:
        raise ValueError("package invalid")
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    mpath = mount_cal / "mount_calibration.json" if mount_cal.is_dir() else mount_cal
    mc = MountCalibration.model_validate_json(mpath.read_text())
    msha = sha256_file(pkg / "manifest.json")
    params = {
        "output_hz": output_hz,
        "max_pitch_dev_deg": max_pitch_dev_deg,
        "max_abs_roll_deg": max_abs_roll_deg,
        "tau_s": FilterConfig().tau_s,
        "accel_gate_mps2": FilterConfig().accel_gate_mps2,
    }
    run_id = run_id_for(msha, params, MODULE, extra=sha256_file(mpath))
    final = runs_dir / man.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(f"{final} exists")
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    try:
        ta, a, tg, g = [], [], [], []
        with (pkg / man.file(FileRole.imu).path).open(newline="") as f:
            for r in csv.DictReader(f):
                v = (float(r["x"]), float(r["y"]), float(r["z"]))
                if r["sensor"] == "accelerometer":
                    ta.append(int(r["t_mono_ns"]))
                    a.append(v)  # noqa: E702
                elif r["sensor"] == "gyroscope":
                    tg.append(int(r["t_mono_ns"]))
                    g.append(v)  # noqa: E702
        notes = []
        if not ta:
            raise ValueError("no accelerometer data")
        if not tg:
            notes.append(
                "no gyroscope: tilt from accelerometer only (dynamic acceleration not rejected by integration)"
            )
        tr = complementary_filter(
            np.array(ta, np.int64), np.array(a), np.array(tg, np.int64), np.array(g).reshape(-1, 3)
        )
        pitch_g, roll_g = tr.camera_angles(mc.display_rotation_deg)
        ref_p = mc.reference_gravity_pitch_deg
        ref_r = mc.reference_gravity_roll_deg
        if ref_p is None:
            # no IMU reference stored: use the attitude during the first 2 s (assumed parked, as the protocol requires)
            sel = tr.t_ns <= tr.t_ns[0] + 2_000_000_000
            ref_p, ref_r = float(np.median(pitch_g[sel])), float(np.median(roll_g[sel]))
            notes.append(
                "reference attitude taken from the first 2 s of this survey (no IMU reference in the mount calibration)"
            )
        d_pitch = pitch_g - ref_p
        d_roll = roll_g - ref_r
        road_roll = (mc.roll_deg or 0.0) + d_roll
        ok = np.ones(len(tr.t_ns), dtype=bool)
        reason = np.full(len(tr.t_ns), "", dtype=object)
        bad_p = np.abs(d_pitch) > max_pitch_dev_deg
        bad_r = np.abs(road_roll) > max_abs_roll_deg
        ok &= ~(bad_p | bad_r)
        reason[bad_p] = "pitch_deviation"
        reason[bad_r & ~bad_p] = "roll_or_lean"
        reason[bad_r & bad_p] = "pitch_deviation+roll_or_lean"
        if mc.height_m is None or mc.pitch_deg is None:
            ok[:] = False
            reason[:] = "mount_calibration_incomplete"
        step = (
            max(1, int(round(len(tr.t_ns) / max(1e-9, (tr.t_ns[-1] - tr.t_ns[0]) / 1e9) / output_hz)))
            if len(tr.t_ns) > 1
            else 1
        )
        p = w.path("orientation.csv")
        with p.open("w", encoding="utf-8", newline="") as f:
            wr = csv.writer(f, lineterminator="\n")
            wr.writerow(
                [
                    "t_mono_ns",
                    "camera_pitch_vs_gravity_deg",
                    "camera_roll_vs_gravity_deg",
                    "pitch_deviation_deg",
                    "road_roll_deg",
                    "accel_correction_used",
                    "lin_acc_x_mps2",
                    "lin_acc_y_mps2",
                    "lin_acc_z_mps2",
                    "projection_allowed",
                    "reason",
                ]
            )
            for i in range(0, len(tr.t_ns), step):
                la = tr.linear_acc_dev[i]
                wr.writerow(
                    [
                        int(tr.t_ns[i]),
                        f"{pitch_g[i]:.3f}",
                        f"{roll_g[i]:.3f}",
                        f"{d_pitch[i]:.3f}",
                        f"{road_roll[i]:.3f}",
                        "true" if tr.accel_used[i] else "false",
                        f"{la[0]:.4f}",
                        f"{la[1]:.4f}",
                        f"{la[2]:.4f}",
                        "true" if ok[i] else "false",
                        reason[i],
                    ]
                )
        w.register("orientation.csv")
        w.write_json(
            "orientation_summary.json",
            {
                "survey_id": man.survey_id,
                "run_id": run_id,
                "mount_calibration_id": mc.calibration_id,
                "data_status": man.data_status,
                "samples": int(len(tr.t_ns)),
                "output_step": step,
                "projection_allowed_fraction": round(float(ok.mean()), 4),
                "pitch_deviation_deg": {
                    "p50": round(float(np.median(np.abs(d_pitch))), 3),
                    "p95": round(float(np.percentile(np.abs(d_pitch), 95)), 3),
                },
                "road_roll_deg": {
                    "p50": round(float(np.median(np.abs(road_roll))), 3),
                    "p95": round(float(np.percentile(np.abs(road_roll), 95)), 3),
                },
                "accel_correction_fraction": round(float(tr.accel_used.mean()), 4),
                "reference_pitch_deg": round(ref_p, 3),
                "reference_roll_deg": round(ref_r, 3),
                "limits": {"max_pitch_dev_deg": max_pitch_dev_deg, "max_abs_roll_deg": max_abs_roll_deg},
                "notes": notes
                + ["crossfall assumed negligible; road grade changes appear as pitch deviation and disable projection"],
            },
        )
        w.finish(
            run_id, params, {"manifest.json": msha, "mount_calibration.json": sha256_file(mpath)}, started, "succeeded"
        )
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def summary(run: Path) -> dict:
    return json.loads((run / "orientation_summary.json").read_text())
