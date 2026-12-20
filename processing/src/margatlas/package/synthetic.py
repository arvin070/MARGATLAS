"""Deterministic SYNTHETIC survey package generator (test fixtures only).

Everything produced here is labelled ``data_status: synthetic`` with a disclaimer and the generator
seed. The trajectory is a simple kinematic model (stationary -> accelerate -> cruise along a gentle
curve -> decelerate -> stationary) with seeded Gaussian noise. It exists to exercise contracts and
code paths; it says nothing about real-world accuracy.
"""

from __future__ import annotations

import csv
import json
import math
import random
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .. import __version__
from ..contracts.capture import CSV_STREAMS, FileRole, csv_header
from ..contracts.common import CONTRACT_VERSION, derived_id
from ..geo import destination
from .validate import sha256_file

GENERATOR = "margatlas.package.synthetic"
G = 9.80665
BOOT_OFFSET_NS = 5_000 * 1_000_000_000  # pretend the phone booted 5000 s before recording


def _speed_profile(t: float, dur: float, cruise: float, ramp: float = 8.0, still: float = 3.0) -> float:
    ramp = max(1e-3, min(ramp, (dur - 2 * still) / 2))
    if t < still or t > dur - still:
        return 0.0
    if t < still + ramp:
        return cruise * (t - still) / ramp
    if t > dur - still - ramp:
        return cruise * (dur - still - t) / ramp
    return cruise


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return f"{v:.9g}"
    return str(v)


def _write_csv(path: Path, role: FileRole, rows: list[dict]) -> None:
    header = csv_header(CSV_STREAMS[role])
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        for r in rows:
            w.writerow([_fmt(r.get(h)) for h in header])


def generate(
    out_dir: str | Path,
    *,
    seed: int = 7,
    duration_s: float = 40.0,
    origin_lat_deg: float = 13.0,
    origin_lon_deg: float = 80.2,
    cruise_mps: float = 8.0,
    gnss_hz: float = 1.0,
    imu_hz: float = 100.0,
    with_video: bool = False,
    video_size: tuple[int, int] = (160, 90),
    video_fps: float = 10.0,
    started_utc: datetime = datetime(2026, 1, 15, 4, 30, tzinfo=UTC),
    camera_drop_frames: tuple[int, ...] = (),
    encoder_drop_frames: tuple[int, ...] = (),
    true_t0_error_ns: int = 0,
    video_drift_ppm: float = 0.0,
    video_effects: bool = False,
    gnss_clock_drift_ppm: float = 0.0,
    gnss_dropout_s: tuple[float, float] | None = None,
    omit_gyro: bool = False,
    omit_anchors: bool = False,
    video_frame_source=None,
    road_impulses: tuple[tuple[float, float], ...] = (),
) -> Path:
    """Write a synthetic package to ``out_dir`` (must not exist or be empty) and return it.

    Scenario knobs (all default to a no-op, keeping committed fixtures byte-identical):
    camera_drop_frames: frame indices the camera never produced (missing from anchors AND video);
    encoder_drop_frames: frames produced by the camera (anchor present) but not encoded;
    true_t0_error_ns: true anchor timing minus what the manifest claims (manifest mapping is wrong by this);
    video_drift_ppm: camera clock runs (1+d) relative to encoded PTS;
    video_effects: blur 30-50 % and darken 60-80 % of the video duration;
    gnss_clock_drift_ppm: GNSS UTC advances (1+d) x monotonic time;
    gnss_dropout_s: (start, end) seconds without GNSS fixes; omit_gyro / omit_anchors: drop those streams.
    road_impulses: (t_s, peak_m_s2) synthetic vertical shocks (damped 12 Hz oscillation, 0.35 s) added to the
        gravity axis of the accelerometer - stand-ins for pothole / bump traversals; empty by default (the default
        output is unchanged and draws no extra random numbers);
    video_frame_source: optional callable frame_index -> BGR uint8 image (video_size) encoded instead of the
    ffmpeg test pattern (e.g. SYNTHETIC rendered road scenes for M08 tests).
    """
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    survey_id = derived_id("svy", "run_5YNTHET1C00000000000000000", "survey", seed)
    t0 = BOOT_OFFSET_NS
    ns = 1_000_000_000

    # ---- ground-truth kinematics at 100 Hz, integrated ----
    dt = 0.01
    steps = int(duration_s / dt) + 1
    lat, lon, heading = origin_lat_deg, origin_lon_deg, 45.0
    truth = []
    for k in range(steps):
        t = k * dt
        v = _speed_profile(t, duration_s, cruise_mps)
        yaw_rate = math.radians(1.5) if v > 0 else 0.0  # gentle curve, deg/s
        truth.append((t, lat, lon, heading, v, yaw_rate))
        heading = (heading + math.degrees(yaw_rate) * dt) % 360
        lat, lon = destination(lat, lon, heading, v * dt)

    def accel_at(k: int) -> float:
        k0, k1 = max(0, k - 1), min(steps - 1, k + 1)
        return (truth[k1][4] - truth[k0][4]) / ((k1 - k0) * dt)

    # ---- GNSS ----
    gnss = []
    step = max(1, round(1 / (gnss_hz * dt)))
    for k in range(0, steps, step):
        t, la, lo, hd, v, _ = truth[k]
        h_acc = 3.0 + abs(rng.gauss(0, 0.8))
        e, n = rng.gauss(0, h_acc / 1.5), rng.gauss(0, h_acc / 1.5)
        nla, nlo = destination(la, lo, 90.0, e)
        nla, nlo = destination(nla, nlo, 0.0, n)
        t_ns = t0 + int(t * ns) + rng.randint(0, 2_000_000)
        if gnss_dropout_s and gnss_dropout_s[0] <= t < gnss_dropout_s[1]:
            continue
        gnss.append(
            {
                "t_mono_ns": t_ns,
                "utc_time_ms": int(started_utc.timestamp() * 1000 + t * 1000 * (1 + gnss_clock_drift_ppm * 1e-6)),
                "lat_deg": round(nla, 8),
                "lon_deg": round(nlo, 8),
                "alt_wgs84_m": round(-80.0 + rng.gauss(0, 2), 2),  # placeholder ellipsoidal height
                "h_acc_m": round(h_acc, 2),
                "v_acc_m": round(h_acc * 1.8, 2),
                "speed_mps": round(max(0.0, v + rng.gauss(0, 0.05)) if v > 0 else 0.0, 3),
                "speed_acc_mps": 0.3,
                "bearing_deg": round(hd, 2) if v > 0.5 else None,
                "bearing_acc_deg": 5.0 if v > 0.5 else None,
                "provider": "gps",
                "is_mock": False,
            }
        )

    # ---- IMU (device frame, phone in landscape on handlebar; gravity mostly on +x) ----
    imu = []
    istep = max(1, round(1 / (imu_hz * dt)))
    for k in range(0, steps, istep):
        t, _, _, _, v, yaw = truth[k]
        a_long = accel_at(k)
        vib = 0.6 if v > 0 else 0.02
        t_ns = t0 + int(t * ns)
        shock = sum(
            pk * math.exp(-(t - ti) / 0.08) * math.sin(2 * math.pi * 12.0 * (t - ti))
            for ti, pk in road_impulses
            if 0.0 <= t - ti <= 0.35
        )
        imu.append(
            {
                "t_mono_ns": t_ns,
                "sensor": "accelerometer",
                "x": round(G + rng.gauss(0, vib) + shock, 5),
                "y": round(rng.gauss(0, vib), 5),
                "z": round(-a_long + rng.gauss(0, vib), 5),
                "accuracy": 3,
            }
        )
        gyro = {
            "t_mono_ns": t_ns + 250_000,
            "sensor": "gyroscope",
            "x": round(yaw + rng.gauss(0, 0.01), 6),
            "y": round(rng.gauss(0, 0.01), 6),
            "z": round(rng.gauss(0, 0.01), 6),
            "accuracy": 3,
        }
        if not omit_gyro:
            imu.append(gyro)

    t_start, t_stop = t0 + int(0.5 * ns), t0 + int((duration_s - 0.5) * ns)
    events = [
        {"t_mono_ns": t0 + int(0.2 * ns), "event": "preflight_passed", "detail": "synthetic"},
        {"t_mono_ns": t_start, "event": "recording_start", "detail": None},
        {"t_mono_ns": t_stop, "event": "recording_stop", "detail": None},
    ]

    files: list[tuple[FileRole, str]] = []
    for role, name, rows in (
        (FileRole.events, "events.csv", events),
        (FileRole.gnss, "gnss.csv", gnss),
        (FileRole.imu, "imu.csv", imu),
    ):
        _write_csv(out / name, role, rows)
        files.append((role, name))

    segments = []
    if with_video:
        if not shutil.which("ffmpeg"):
            raise RuntimeError("ffmpeg is required for with_video=True")
        (out / "video").mkdir()
        vdur = (t_stop - t_start) / ns
        nframes = int(vdur * video_fps)
        w, h = video_size
        cam_drop, enc_drop = set(camera_drop_frames), set(encoder_drop_frames)
        removed = sorted(cam_drop | enc_drop)
        vf = [f"trim=end_frame={nframes}"]  # -frames:v counts OUTPUT frames once frames are removed
        if video_effects:
            vf += [
                f"boxblur=8:2:enable='between(t,{0.3 * vdur:.3f},{0.5 * vdur:.3f})'",
                f"eq=brightness=-0.75:enable='between(t,{0.6 * vdur:.3f},{0.8 * vdur:.3f})'",
            ]
        if removed:
            vf.append("select='not(" + "+".join(f"eq(n\\,{i})" for i in removed) + ")'")
        src = (
            ["-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(video_fps), "-i", "-"]
            if video_frame_source is not None
            else ["-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={video_fps}"]
        )
        cmd = ["ffmpeg", "-v", "error", *src, "-frames:v", str(nframes)]
        if len(vf) > 1:
            cmd += ["-vf", ",".join(vf), "-fps_mode", "passthrough"]
        cmd += [
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-bitexact",
            "-metadata",
            "comment=SYNTHETIC rendered scene - not field video"
            if video_frame_source is not None
            else "comment=SYNTHETIC test pattern - not field video",
            "video/seg_000.mp4",
        ]
        if video_frame_source is not None:
            data = b"".join(video_frame_source(i).astype("uint8").tobytes() for i in range(nframes))
            subprocess.run(cmd, cwd=out, check=True, input=data)
        else:
            subprocess.run(cmd, cwd=out, check=True)
        cam = []
        for i in range(nframes):
            jitter = rng.randint(-200_000, 200_000)
            if i in cam_drop:
                continue
            cam.append(
                {
                    "frame_number": i + 100,
                    "t_sensor_ns": t_start
                    + 30_000_000
                    + true_t0_error_ns
                    + int(i * ns / video_fps * (1 + video_drift_ppm * 1e-6))
                    + jitter,
                    "exposure_ns": 4_000_000,
                    "rolling_shutter_skew_ns": None,
                }
            )
        if not omit_anchors:
            _write_csv(out / "video" / "seg_000_camera_ts.csv", FileRole.camera_timestamps, cam)
        files.append((FileRole.video, "video/seg_000.mp4"))
        if not omit_anchors:
            files.append((FileRole.camera_timestamps, "video/seg_000_camera_ts.csv"))
        segments.append(
            {
                "segment_id": derived_id("vseg", "run_5YNTHET1C00000000000000000", survey_id, 0),
                "video_path": "video/seg_000.mp4",
                "camera_timestamps_path": None if omit_anchors else "video/seg_000_camera_ts.csv",
                "codec": "h264",
                "width_px": w,
                "height_px": h,
                "nominal_fps": video_fps,
                "rotation_deg": 0,
                "t_mono_start_ns": t_start,
                "t_mono_end_ns": t_stop,
                "pts_mapping": {
                    "method": "anchor_offset_estimate",
                    "t_mono_at_pts0_ns": t_start + 30_000_000,
                    "uncertainty_ns": 33_000_000,
                    "notes": "synthetic: first camera anchor taken as PTS 0",
                },
                "calibration_id": None,
            }
        )

    manifest = {
        "contract": "margatlas.SurveyManifest",
        "contract_version": CONTRACT_VERSION,
        "survey_id": survey_id,
        "data_status": "synthetic",
        "synthetic": {"generator": GENERATOR, "generator_version": __version__, "seed": seed},
        "created_utc": (started_utc + timedelta(seconds=duration_s + 5)).isoformat().replace("+00:00", "Z"),
        "time_base": "android_elapsed_realtime_ns",
        "device": {
            "manufacturer": "SYNTHETIC",
            "model": "SYNTHETIC",
            "android_sdk_int": None,
            "capture_app_version": f"{GENERATOR}/{__version__}",
            "camera_timestamp_source": "realtime",
            "measured_rates_hz": {"gnss": gnss_hz, "accelerometer": imu_hz, "gyroscope": imu_hz},
        },
        "calibration_id": None,
        "mount": {
            "vehicle_class": "two_wheeler",
            "mount_type": "handlebar_clamp",
            "secured_hands_free": True,
            "camera_height_m": 1.1,
            "camera_height_method": "estimated",
            "camera_lateral_offset_m": 0.0,
            "device_orientation": "landscape",
            "camera_pitch_deg": None,
            "camera_roll_deg": None,
            "orientation_method": "unknown",
        },
        "privacy": {"contains_unredacted_imagery": False, "redaction_status": "none", "sharing_scope": "local_only"},
        "capture": {
            "started_utc": started_utc.isoformat().replace("+00:00", "Z"),
            "ended_utc": (started_utc + timedelta(seconds=duration_s)).isoformat().replace("+00:00", "Z"),
            "session_state": "complete",
            "operator_id": None,
            "notes": "SYNTHETIC fixture - not a field survey",
        },
        "video_segments": segments,
        "files": [
            {"role": r.value, "path": p, "sha256": sha256_file(out / p), "size_bytes": (out / p).stat().st_size}
            for r, p in files
        ],
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return out
