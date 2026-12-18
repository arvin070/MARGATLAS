"""M03 processing pipeline for one imported (or any validated) survey package.

Outputs, in ``<runs_dir>/<run_id>/``::

    run.json                       RunRecord (parameters, input + output SHA-256, environment, code revision)
    validation_report.json         validator result for the input package
    clock_model.json               ClockModel (GNSS UTC vs monotonic)
    imu_uniform.csv                accel/gyro on a uniform grid (short gaps interpolated, long gaps empty)
    sensor_gaps.json               GNSS/IMU gaps (not interpolated)
    video/<segment_id>/meta.json   container metadata (ffprobe)
    video/<segment_id>/sync.json   SyncEstimate
    video/<segment_id>/frame_pts.jsonl         FramePTS rows (every encoded frame)
    video/<segment_id>/frame_association.jsonl FrameAssociation rows (every encoded frame)
    video/<segment_id>/frame_quality.jsonl     FrameQuality rows (sampled frames)
    video/<segment_id>/frames/f_<index>.jpg    sampled frames (unredacted imagery - local only)
    survey_quality.json            SurveyQualityReport

Raw survey files are only read. Processing is sequential and memory-bounded (one decoded frame at a time).
"""

from __future__ import annotations

import csv
import shutil
import tempfile
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from ..contracts.capture import FileRole, FramePTS, SurveyManifest
from ..contracts.common import QualityFlag
from ..contracts.ingest import ClockModel, FrameAssociation, FrameQuality, SurveyQualityReport, SyncEstimate
from ..package.validate import ValidationConfig, sha256_file, validate_package
from . import video as vid
from .align import (
    AlignConfig,
    GnssArrays,
    ImuArrays,
    associate_gnss,
    gaps,
    imu_window_stats,
    resample_uniform,
    round_or_none,
)
from .runs import RunWriter, run_id_for
from .timing import estimate_gnss_clock, estimate_video_sync

NS = 1_000_000_000


class ProcessingError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProcessParams:
    sample_interval_s: float = 1.0
    save_frames: bool = True
    jpeg_quality: int = 90
    blur_sharpness_ratio_threshold: float = 0.02
    blur_min_grey_std: float = 5.0
    low_light_mean_luma: float = 50.0
    low_light_dark_fraction: float = 0.6
    max_position_uncertainty_m: float = 10.0
    max_gnss_gap_s: float = 2.5
    nearest_tolerance_s: float = 0.5
    max_h_acc_m: float = 30.0
    imu_rate_hz: float = 100.0
    max_imu_gap_s: float = 0.05
    imu_gap_report_s: float = 0.1
    gnss_gap_report_s: float = 2.0

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- loading


def _read_csv(path: Path):
    with path.open(newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def _f(v: str) -> float:
    return float(v) if v not in ("", None) else np.nan


def load_gnss(path: Path, max_h_acc_m: float) -> GnssArrays:
    t, lat, lon, hacc, spd, good = [], [], [], [], [], []
    for r in _read_csv(path):
        t.append(int(r["t_mono_ns"]))
        lat.append(float(r["lat_deg"]))
        lon.append(float(r["lon_deg"]))
        h = _f(r["h_acc_m"])
        hacc.append(h)
        spd.append(_f(r["speed_mps"]))
        good.append(not np.isnan(h) and h <= max_h_acc_m and r["is_mock"] != "true")
    return GnssArrays(
        np.array(t, dtype=np.int64),
        np.array(lat),
        np.array(lon),
        np.array(hacc),
        np.array(spd),
        np.array(good, dtype=bool),
    )


def load_gnss_utc(path: Path) -> tuple[np.ndarray, np.ndarray]:
    t, u = [], []
    for r in _read_csv(path):
        t.append(int(r["t_mono_ns"]))
        u.append(int(r["utc_time_ms"]))
    return np.array(t, dtype=np.int64), np.array(u, dtype=np.int64)


def load_imu(path: Path) -> ImuArrays:
    ta, a, tg, g = [], [], [], []
    for r in _read_csv(path):
        row = (float(r["x"]), float(r["y"]), float(r["z"]))
        if r["sensor"] == "accelerometer":
            ta.append(int(r["t_mono_ns"]))
            a.append(row)
        elif r["sensor"] == "gyroscope":
            tg.append(int(r["t_mono_ns"]))
            g.append(row)

    def arr(t, v):
        t = np.array(t, dtype=np.int64)
        v = np.array(v, dtype=np.float64).reshape(-1, 3)
        # keep first of exact duplicate timestamps (validator already warned)
        keep = np.concatenate([[True], np.diff(t) > 0]) if len(t) else np.array([], dtype=bool)
        return t[keep], v[keep]

    ta_, a_ = arr(ta, a)
    tg_, g_ = arr(tg, g)
    return ImuArrays(ta_, a_, tg_, g_)


def load_events(path: Path) -> dict[str, list[int]]:
    ev: dict[str, list[int]] = {}
    for r in _read_csv(path):
        ev.setdefault(r["event"], []).append(int(r["t_mono_ns"]))
    return ev


def load_anchors(path: Path) -> tuple[np.ndarray, int | None]:
    t, extra = [], []
    for r in _read_csv(path):
        t.append(int(r["t_sensor_ns"]))
        e = r.get("exposure_ns") or ""
        s = r.get("rolling_shutter_skew_ns") or ""
        if e or s:
            extra.append((int(e) if e else 0) + (int(s) if s else 0))
    half_exposure = int(np.median(extra) // 2) if extra else None
    return np.array(t, dtype=np.int64), half_exposure


# --------------------------------------------------------------------------- pipeline


def process_survey(
    pkg: str | Path, runs_dir: str | Path, params: ProcessParams | None = None, *, force: bool = False
) -> Path:
    prm = params or ProcessParams()
    pkg = Path(pkg)
    started = datetime.now(UTC)
    rep = validate_package(pkg, ValidationConfig())
    if not rep.valid:
        errs = "; ".join(f"{i.code}: {i.message}" for i in rep.issues if i.severity == "error")
        raise ProcessingError(f"package invalid, not processed: {errs}")
    manifest = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    params = prm.to_dict()
    run_id = run_id_for(msha, params)
    runs_dir = Path(runs_dir)
    final = runs_dir / manifest.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(f"{final} exists (same inputs and parameters); use verify-run or --force")
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp)
    try:
        _run(pkg, manifest, rep, run_id, prm, w)
        inputs = {fe.path: fe.sha256 for fe in manifest.files} | {"manifest.json": msha}
        w.finish(run_id, params, inputs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _run(pkg: Path, manifest: SurveyManifest, rep, run_id: str, prm: ProcessParams, w: RunWriter) -> None:
    synthetic = manifest.data_status == "synthetic"
    base_flags = [QualityFlag.SYNTHETIC_INPUT] if synthetic else []
    w.write_json("validation_report.json", rep.to_dict())
    events = load_events(pkg / manifest.file(FileRole.events).path)
    window = (events.get("recording_start", [None])[0], (events.get("recording_stop") or [None])[0])
    cfg = AlignConfig(
        prm.max_gnss_gap_s,
        prm.nearest_tolerance_s,
        prm.max_h_acc_m,
        imu_nominal_hz=prm.imu_rate_hz,
        max_imu_gap_s=prm.max_imu_gap_s,
    )

    gpath = pkg / manifest.file(FileRole.gnss).path
    gnss = load_gnss(gpath, prm.max_h_acc_m)
    t_utc, utc_ms = load_gnss_utc(gpath)
    cf = estimate_gnss_clock(t_utc, utc_ms)
    w.write_json(
        "clock_model.json",
        ClockModel(
            survey_id=manifest.survey_id,
            run_id=run_id,
            ref_mono_ns=cf.ref_mono_ns,
            offset_ns=cf.offset_ns,
            drift_ppm=cf.drift_ppm,
            drift_ppm_uncertainty=cf.drift_ppm_uncertainty,
            residual_p95_ns=cf.residual_p95_ns,
            fixes_used=cf.used,
            status=cf.status,
            notes=cf.notes,
        ),
    )

    imu = load_imu(pkg / manifest.file(FileRole.imu).path)
    _write_imu_uniform(w, imu, prm)
    sensor_gaps = {
        "gnss_good_fix_gaps_over_s": prm.gnss_gap_report_s,
        "gnss": [
            dict(zip(("start_ns", "end_ns", "duration_s"), g, strict=True))
            for g in gaps(gnss.t[gnss.good], prm.gnss_gap_report_s)
        ],
        "imu_gaps_over_s": prm.imu_gap_report_s,
        "accelerometer": [
            dict(zip(("start_ns", "end_ns", "duration_s"), g, strict=True))
            for g in gaps(imu.t_acc, prm.imu_gap_report_s)
        ],
        "gyroscope": [
            dict(zip(("start_ns", "end_ns", "duration_s"), g, strict=True))
            for g in gaps(imu.t_gyr, prm.imu_gap_report_s)
        ],
        "policy": "gaps listed here are NOT interpolated (except IMU gaps <= max_imu_gap_s in imu_uniform.csv)",
    }
    w.write_json("sensor_gaps.json", sensor_gaps)

    seg_metrics = {}
    for seg in manifest.video_segments:
        seg_metrics[seg.segment_id] = _segment(pkg, manifest, seg, events, gnss, imu, cfg, prm, run_id, w, base_flags)

    _quality(manifest, rep, run_id, prm, w, gnss, imu, cf, seg_metrics, sensor_gaps, window, base_flags)


def _write_imu_uniform(w: RunWriter, imu: ImuArrays, prm: ProcessParams) -> None:
    p = w.path("imu_uniform.csv")
    with p.open("w", encoding="utf-8", newline="") as f:
        f.write("sensor,t_mono_ns,x,y,z,long_gap\n")
        for name, t, v in (("accelerometer", imu.t_acc, imu.acc), ("gyroscope", imu.t_gyr, imu.gyr)):
            grid, vals, flag = resample_uniform(t, v, prm.imu_rate_hz, prm.max_imu_gap_s)
            for i in range(len(grid)):
                x = vals[i]
                cells = ["" if np.isnan(c) else f"{c:.6g}" for c in x]
                f.write(f"{name},{grid[i]},{cells[0]},{cells[1]},{cells[2]},{int(flag[i])}\n")
    w.register("imu_uniform.csv")


def _segment(pkg, manifest, seg, events, gnss, imu, cfg, prm, run_id, w, base_flags) -> dict:
    sdir = f"video/{seg.segment_id}"
    vpath = pkg / seg.video_path
    meta = vid.probe(vpath)
    pts = vid.packet_pts_ns(vpath)
    meta = replace(meta, packets=len(pts))
    w.write_json(f"{sdir}/meta.json", meta.to_dict())
    anchors, half_exp = (None, None)
    if seg.camera_timestamps_path:
        anchors, half_exp = load_anchors(pkg / seg.camera_timestamps_path)
    start_ev = (events.get("video_segment_start") or [seg.t_mono_start_ns])[0]
    m = seg.pts_mapping
    sync = estimate_video_sync(pts, anchors, start_ev, m.t_mono_at_pts0_ns, m.uncertainty_ns, seg.nominal_fps)
    flags = list(base_flags)
    notes = list(sync.notes)
    unc = sync.uncertainty_ns
    if unc is not None and half_exp:
        unc += half_exp
        notes.append(f"uncertainty includes half of median exposure+rolling-shutter skew ({half_exp / 1e6:.1f} ms)")
    if manifest.device.camera_timestamp_source == "unknown" and sync.status.startswith("anchor"):
        flags.append(QualityFlag.FRAME_CLOCK_UNVERIFIED)
        notes.append("camera timestamp source UNKNOWN: anchors may not share the sensor clock")
    if sync.status != "unknown":
        flags.append(QualityFlag.FRAME_TIME_ESTIMATED)
    disagreement = None
    if sync.t0_ns is not None and m.t_mono_at_pts0_ns is not None:
        disagreement = sync.t0_ns - m.t_mono_at_pts0_ns
        if m.uncertainty_ns is not None and abs(disagreement) > m.uncertainty_ns:
            notes.append(
                f"estimate disagrees with manifest t0 by {disagreement / 1e6:.1f} ms (> stated {m.uncertainty_ns / 1e6:.0f} ms)"
            )
    est = SyncEstimate(
        survey_id=manifest.survey_id,
        segment_id=seg.segment_id,
        run_id=run_id,
        status=sync.status,
        t0_ns=sync.t0_ns,
        drift_ppm=round_or_none(sync.drift_ppm, 4),
        drift_ppm_uncertainty=round_or_none(sync.drift_ppm_uncertainty, 4),
        uncertainty_ns=unc,
        residual_p95_ns=sync.residual_p95_ns,
        matched_frames=sync.matched_frames,
        encoded_frames=len(pts),
        camera_anchors=0 if anchors is None else len(anchors),
        indistinguishable_offsets=sync.indistinguishable_offsets,
        manifest_t0_ns=m.t_mono_at_pts0_ns,
        manifest_uncertainty_ns=m.uncertainty_ns,
        manifest_disagreement_ns=disagreement,
        camera_timestamp_source=manifest.device.camera_timestamp_source,
        method=sync.method,
        quality_flags=flags,
        notes=notes,
    )
    w.write_json(f"{sdir}/sync.json", est)

    ft = sync.frame_times(pts)
    n = len(pts)
    unc_arr = np.full(n, unc if unc is not None else 0, dtype=np.int64)
    w.write_jsonl(
        f"{sdir}/frame_pts.jsonl",
        (
            FramePTS(
                segment_id=seg.segment_id,
                frame_index=i,
                pts_ns=int(pts[i]),
                t_mono_ns=None if ft is None else int(ft[i]),
                t_mono_uncertainty_ns=None if ft is None else int(unc),
            )
            for i in range(n)
        ),
    )

    # ---- association
    if ft is not None:
        ga = associate_gnss(ft, unc_arr, gnss, cfg)
        half_iv = NS / seg.nominal_fps / 2
        hw = np.minimum(np.maximum(half_iv, unc_arr), cfg.imu_window_cap_s * NS).astype(np.int64)
        ia = imu_window_stats(ft, hw, imu, cfg)
    status_names = {0: "unavailable", 1: "interpolated", 2: "nearest"}
    counts = {"interpolated": 0, "nearest": 0, "unavailable": 0}
    pos_unc: list[float] = []

    def rows():
        for i in range(n):
            fl = list(flags)
            if ft is None:
                counts["unavailable"] += 1
                yield FrameAssociation(
                    segment_id=seg.segment_id,
                    frame_index=i,
                    pts_ns=int(pts[i]),
                    t_mono_ns=None,
                    t_mono_uncertainty_ns=None,
                    gnss_status="unavailable",
                    gnss_unavailable_reason="no frame time",
                    imu_status="unavailable",
                    accel_samples=0,
                    gyro_samples=0,
                    quality_flags=fl + [QualityFlag.GNSS_UNAVAILABLE, QualityFlag.IMU_UNAVAILABLE],
                )
                continue
            st = status_names[int(ga["status"][i])]
            counts[st] += 1
            if st == "unavailable":
                fl.append(QualityFlag.GNSS_UNAVAILABLE)
            else:
                pos_unc.append(float(ga["unc"][i]))
                if ga["unc"][i] > prm.max_position_uncertainty_m:
                    fl.append(QualityFlag.GNSS_LOW_ACCURACY)
            exp_n = 2 * hw[i] / NS * prm.imu_rate_hz
            na, ng = int(ia["acc_n"][i]), int(ia["gyr_n"][i])
            if na == 0 and ng == 0:
                imu_st = "unavailable"
                fl.append(QualityFlag.IMU_UNAVAILABLE)
            elif min(na, ng) < cfg.min_imu_fraction * exp_n:
                imu_st = "sparse"
                fl.append(QualityFlag.IMU_RATE_LOW)
            else:
                imu_st = "ok"
            yield FrameAssociation(
                segment_id=seg.segment_id,
                frame_index=i,
                pts_ns=int(pts[i]),
                t_mono_ns=int(ft[i]),
                t_mono_uncertainty_ns=int(unc),
                gnss_status=st,
                lat_deg=round_or_none(ga["lat"][i], 8),
                lon_deg=round_or_none(ga["lon"][i], 8),
                position_uncertainty_m=round_or_none(ga["unc"][i], 2),
                gnss_bracket_gap_s=round_or_none(ga["gap"][i], 3),
                speed_mps=round_or_none(ga["speed"][i], 3),
                gnss_unavailable_reason=ga["reason"][i] or None if st == "unavailable" else None,
                imu_status=imu_st,
                imu_window_ns=int(2 * hw[i]),
                accel_samples=na,
                gyro_samples=ng,
                accel_mag_mean_mps2=round_or_none(ia["acc_mean"][i], 4),
                accel_mag_std_mps2=round_or_none(ia["acc_std"][i], 4),
                gyro_mag_mean_rad_s=round_or_none(ia["gyr_mean"][i], 5),
                quality_flags=fl,
            )

    w.write_jsonl(f"{sdir}/frame_association.jsonl", rows())

    # ---- sampled frame extraction + image quality
    step_ns = int(prm.sample_interval_s * NS)
    wanted: list[int] = []
    next_t = 0
    for i in range(n):
        if pts[i] >= next_t:
            wanted.append(i)
            next_t = pts[i] + step_ns
    wanted_set = set(wanted)
    decoded = blur = dark = 0
    qrows = []
    for i, frame in vid.iter_frames(vpath, wanted_set):
        decoded += 1
        im = vid.image_metrics(frame)
        fl = list(base_flags)
        if im.grey_std >= prm.blur_min_grey_std and im.sharpness_ratio < prm.blur_sharpness_ratio_threshold:
            fl.append(QualityFlag.MOTION_BLUR)
            blur += 1
        if im.mean_luma < prm.low_light_mean_luma or im.dark_fraction > prm.low_light_dark_fraction:
            fl.append(QualityFlag.LOW_LIGHT)
            dark += 1
        fl.append(QualityFlag.PRIVACY_UNREDACTED)
        rel = sha = None
        if prm.save_frames:
            rel = f"{sdir}/frames/f_{i:06d}.jpg"
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, prm.jpeg_quality])
            if ok:
                w.path(rel).write_bytes(buf.tobytes())
                w.register(rel)
                sha = w.outputs[rel]
        h, wd = frame.shape[:2]
        qrows.append(
            FrameQuality(
                segment_id=seg.segment_id,
                frame_index=i,
                t_mono_ns=None if ft is None else int(ft[i]),
                image_path=rel,
                image_sha256=sha,
                width_px=wd,
                height_px=h,
                laplacian_var=round(im.laplacian_var, 3),
                sharpness_ratio=round(im.sharpness_ratio, 5),
                grey_std=round(im.grey_std, 3),
                mean_luma=round(im.mean_luma, 3),
                dark_fraction=round(im.dark_fraction, 5),
                bright_fraction=round(im.bright_fraction, 5),
                quality_flags=fl,
            )
        )
        del frame
    w.write_jsonl(f"{sdir}/frame_quality.jsonl", iter(qrows))
    notes_seg = []
    if decoded < len(wanted):
        notes_seg.append(f"decoder returned {decoded} of {len(wanted)} requested frames (truncated or corrupt stream)")
    iv = np.diff(pts) / NS if n > 1 else np.array([])
    med = float(np.median(iv)) if len(iv) else None
    return {
        "sync_status": sync.status,
        "sync_uncertainty_ms": None if unc is None else round(unc / 1e6, 2),
        "drift_ppm": round_or_none(sync.drift_ppm, 3),
        "encoded_frames": n,
        "matched_frames": sync.matched_frames,
        "pts_gaps_over_1_5x_median": int(np.count_nonzero(iv > 1.5 * med)) if med else 0,
        "manifest_disagreement_ms": None if disagreement is None else round(disagreement / 1e6, 2),
        "gnss_association": counts,
        "position_uncertainty_m_median": round(float(np.median(pos_unc)), 2) if pos_unc else None,
        "frames_sampled": len(wanted),
        "frames_decoded": decoded,
        "fraction_blurred": round(blur / decoded, 4) if decoded else None,
        "fraction_low_light": round(dark / decoded, 4) if decoded else None,
        "resolution": f"{meta.width_px}x{meta.height_px}",
        "codec": meta.codec,
        "notes": notes_seg,
    }


def _quality(manifest, rep, run_id, prm, w, gnss, imu, cf, seg_metrics, sensor_gaps, window, base_flags) -> None:
    reasons: list[str] = []
    flags = set(base_flags)
    grade = "usable"

    def lower(to: str, why: str):
        nonlocal grade
        order = ["usable", "limited", "unusable"]
        if order.index(to) > order.index(grade):
            grade = to
        reasons.append(f"[{to}] {why}")

    good = int(gnss.good.sum())
    dur = (window[1] - window[0]) / NS if window[0] is not None and window[1] is not None else None
    if good == 0:
        lower("unusable", "no GNSS fix with acceptable accuracy")
        flags.add(QualityFlag.GNSS_UNAVAILABLE)
    elif good / max(1, len(gnss.t)) < 0.8:
        lower("limited", f"only {good}/{len(gnss.t)} GNSS fixes pass h_acc <= {prm.max_h_acc_m} m")
        flags.add(QualityFlag.GNSS_LOW_ACCURACY)
    if sensor_gaps["gnss"]:
        lower("limited", f"{len(sensor_gaps['gnss'])} GNSS gaps > {prm.gnss_gap_report_s} s")
        flags.add(QualityFlag.GNSS_GAP)
    if len(imu.t_acc) == 0 or len(imu.t_gyr) == 0:
        lower("limited", "accelerometer or gyroscope missing")
        flags.add(QualityFlag.IMU_UNAVAILABLE)
    if not manifest.video_segments:
        lower("limited", "no video segments")
    for sid, s in seg_metrics.items():
        if s["sync_status"] == "unknown":
            lower("unusable", f"{sid}: no frame timing")
        elif s["sync_status"] == "event_only":
            lower("limited", f"{sid}: frame timing from recording event only (±{s['sync_uncertainty_ms']} ms)")
        elif s["sync_status"] == "anchor_ambiguous":
            lower("limited", f"{sid}: frame offset ambiguous (±{s['sync_uncertainty_ms']} ms)")
        c = s["gnss_association"]
        tot = sum(c.values())
        cov = (c["interpolated"] + c["nearest"]) / tot if tot else 0
        if cov < 0.5:
            lower("unusable", f"{sid}: only {cov:.0%} of frames have a position")
        elif cov < 0.9:
            lower("limited", f"{sid}: {cov:.0%} of frames have a position")
        if s["fraction_blurred"] is not None and s["fraction_blurred"] > 0.3:
            lower("limited", f"{sid}: {s['fraction_blurred']:.0%} of sampled frames below blur threshold")
            flags.add(QualityFlag.MOTION_BLUR)
        if s["fraction_low_light"] is not None and s["fraction_low_light"] > 0.3:
            lower("limited", f"{sid}: {s['fraction_low_light']:.0%} of sampled frames low-light")
            flags.add(QualityFlag.LOW_LIGHT)
    if manifest.capture.session_state != "complete":
        lower("limited", f"session_state {manifest.capture.session_state}")
    warn_codes = sorted({i.code for i in rep.issues if i.severity == "warning"})
    if any(c.startswith("SAFETY_") for c in warn_codes):
        flags.add(QualityFlag.SAFETY_PROTOCOL_DEVIATION)
        reasons.append("[note] capture safety protocol deviation reported by validator")
    if manifest.video_segments:
        flags.add(QualityFlag.FRAME_TIME_ESTIMATED)
    if not reasons:
        reasons.append("no automated quality issue detected")
    metrics = {
        "recording_duration_s": dur,
        "gnss": {"fixes": int(len(gnss.t)), "good_fixes": good, "validator_stats": rep.stats.get("gnss")},
        "imu": {
            "accelerometer_samples": int(len(imu.t_acc)),
            "gyroscope_samples": int(len(imu.t_gyr)),
            "validator_stats": rep.stats.get("imu"),
        },
        "clock_model": {
            "status": cf.status,
            "drift_ppm": round_or_none(cf.drift_ppm, 3),
            "residual_p95_ms": None if cf.residual_p95_ns is None else round(cf.residual_p95_ns / 1e6, 3),
        },
        "video_segments": seg_metrics,
        "sensor_gap_counts": {k: len(v) for k, v in sensor_gaps.items() if isinstance(v, list)},
    }
    thresholds = {
        k: float(v) for k, v in prm.to_dict().items() if isinstance(v, int | float) and not isinstance(v, bool)
    }
    w.write_json(
        "survey_quality.json",
        SurveyQualityReport(
            survey_id=manifest.survey_id,
            run_id=run_id,
            data_status=manifest.data_status,
            grade=grade,
            grade_reasons=reasons,
            metrics=metrics,
            validator_warnings=warn_codes,
            quality_flags=sorted(flags, key=lambda f: f.value),
            thresholds=thresholds,
        ),
    )


def verify_run(run_dir: str | Path, pkg: str | Path) -> tuple[bool, list[str]]:
    """Re-run with the recorded parameters into a temporary directory and compare every output hash."""
    import json

    run_dir = Path(run_dir)
    rec = json.loads((run_dir / "run.json").read_text())
    prm = ProcessParams(**rec["parameters"])
    with tempfile.TemporaryDirectory() as td:
        out = process_survey(pkg, td, prm)
        rec2 = json.loads((out / "run.json").read_text())
    diffs = [
        k for k in sorted(set(rec["outputs"]) | set(rec2["outputs"])) if rec["outputs"].get(k) != rec2["outputs"].get(k)
    ]
    if rec["run_id"] != rec2["run_id"]:
        diffs.insert(0, f"run_id differs ({rec['run_id']} vs {rec2['run_id']})")
    return not diffs, diffs
