"""Survey package validator.

Reads a package without modifying it (raw data is preserved) and returns a ValidationReport.
* error   - package must not be processed until fixed
* warning - quality flag that travels with every downstream product
* info    - note (e.g. synthetic data, unknown mount height)

Memory is bounded: files are hashed in 1 MiB chunks, CSV rows are validated one at a time against
the Pydantic stream contracts, and only running statistics plus capped issue examples are kept.
"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import statistics
import subprocess
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from .. import __version__
from ..contracts.capture import (
    CSV_STREAMS,
    DeviceCalibration,
    FileRole,
    SurveyManifest,
    csv_header,
)
from ..geo import haversine_m

Severity = Literal["error", "warning", "info"]
MANIFEST_NAME = "manifest.json"
NS = 1_000_000_000


@dataclass(frozen=True)
class ValidationConfig:
    max_gnss_gap_s: float = 5.0
    stationary_speed_mps: float = 0.5
    stationary_window_s: float = 3.0
    good_h_acc_m: float = 10.0
    min_gnss_rate_hz: float = 0.5
    min_imu_rate_hz: float = 50.0
    max_stream_outside_window_s: float = 2.0
    max_utc_offset_spread_s: float = 1.0
    max_capture_utc_mismatch_s: float = 120.0
    fps_tolerance_ratio: float = 0.2
    max_issue_examples_per_code: int = 20
    verify_hashes: bool = True
    probe_video: bool = True
    ffprobe_timeout_s: float = 120.0


@dataclass
class Issue:
    severity: Severity
    code: str
    message: str
    file: str | None = None
    row: int | None = None


@dataclass
class ValidationReport:
    package_path: str
    validator_version: str
    valid: bool = False
    survey_id: str | None = None
    data_status: str | None = None
    issues: list[Issue] = field(default_factory=list)
    suppressed_issue_counts: dict[str, int] = field(default_factory=dict)
    stats: dict[str, object] = field(default_factory=dict)

    def codes(self, severity: Severity | None = None) -> set[str]:
        return {i.code for i in self.issues if severity is None or i.severity == severity}

    def to_dict(self) -> dict:
        return asdict(self)


class _Collector:
    def __init__(self, report: ValidationReport, cap: int):
        self.report, self.cap = report, cap
        self.per_code: Counter[str] = Counter()
        self.errors = 0

    def add(self, severity: Severity, code: str, message: str, file: str | None = None, row: int | None = None):
        self.per_code[code] += 1
        self.errors += severity == "error"
        if self.per_code[code] > self.cap:
            self.report.suppressed_issue_counts[code] = self.per_code[code] - self.cap
            return
        self.report.issues.append(Issue(severity, code, message, file, row))


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


def _fmt_err(err: dict) -> str:
    loc = ".".join(str(x) for x in err["loc"]) or "<root>"
    return f"{loc}: {err['msg']}"


def iter_stream(path: Path, role: FileRole, rel: str, col: _Collector) -> Iterator[tuple[int, object]]:
    """Yield (line_number, contract_row). Header mismatch stops the stream with an error."""
    model = CSV_STREAMS[role]
    header_expected = csv_header(model)
    try:
        f = path.open("r", encoding="utf-8", newline="")
    except OSError as e:
        col.add("error", "FILE_UNREADABLE", str(e), rel)
        return
    with f:
        reader = csv.reader(f)
        try:
            header = next(reader, None)
        except (csv.Error, UnicodeDecodeError) as e:
            col.add("error", "CSV_MALFORMED", str(e), rel, 1)
            return
        if header is None:
            col.add("error", "CSV_EMPTY", "file has no header row", rel)
            return
        if [h.strip() for h in header] != header_expected:
            col.add("error", "CSV_HEADER_MISMATCH", f"expected {header_expected}, got {header}", rel, 1)
            return
        line = 1
        while True:
            try:
                row = next(reader)
            except StopIteration:
                break
            except (csv.Error, UnicodeDecodeError) as e:
                col.add("error", "CSV_MALFORMED", str(e), rel, line + 1)
                break
            line += 1
            if not row:
                continue
            if len(row) != len(header_expected):
                col.add("error", "ROW_INVALID", f"expected {len(header_expected)} cells, got {len(row)}", rel, line)
                continue
            data = {k: (v.strip() or None) for k, v in zip(header_expected, row, strict=False)}
            try:
                yield line, model.model_validate(data)
            except ValidationError as e:
                col.add("error", "ROW_INVALID", "; ".join(_fmt_err(x) for x in e.errors()), rel, line)


def _resolve_inside(root: Path, rel: str) -> Path | None:
    p = (root / rel).resolve()
    try:
        p.relative_to(root.resolve())
    except ValueError:
        return None
    return p


def _ffprobe(path: Path, timeout: float) -> dict | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    cmd = [
        exe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-count_packets",
        "-show_entries",
        "stream=codec_name,width,height,nb_read_packets",
        "-of",
        "json",
        str(path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True)
        streams = json.loads(out.stdout).get("streams", [])
        return streams[0] if streams else {}
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return {}


def validate_package(root: str | Path, config: ValidationConfig | None = None) -> ValidationReport:
    cfg = config or ValidationConfig()
    root = Path(root)
    report = ValidationReport(package_path=str(root), validator_version=__version__)
    col = _Collector(report, cfg.max_issue_examples_per_code)
    try:
        _validate(root, cfg, report, col)
    finally:
        report.valid = col.errors == 0
    return report


def _validate(root: Path, cfg: ValidationConfig, report: ValidationReport, col: _Collector) -> None:
    if not root.is_dir():
        col.add("error", "PACKAGE_NOT_DIRECTORY", "package path is not a directory")
        return
    mpath = root / MANIFEST_NAME
    if not mpath.is_file():
        col.add("error", "MANIFEST_MISSING", f"{MANIFEST_NAME} not found", MANIFEST_NAME)
        return
    try:
        manifest = SurveyManifest.model_validate_json(mpath.read_bytes())
    except ValidationError as e:
        for err in e.errors():
            code = "MANIFEST_NOT_JSON" if err["type"] == "json_invalid" else "MANIFEST_INVALID"
            col.add("error", code, _fmt_err(err), MANIFEST_NAME)
        return

    report.survey_id = manifest.survey_id
    report.data_status = manifest.data_status
    synthetic = manifest.data_status == "synthetic"
    if synthetic:
        s = manifest.synthetic
        col.add(
            "info",
            "SYNTHETIC_DATA",
            f"SYNTHETIC package ({s.generator} {s.generator_version}, seed {s.seed}); "
            "nothing derived from it is a field result",
        )

    # ---- files: containment, existence, size, hash ----
    usable: dict[str, Path] = {}
    for fe in manifest.files:
        p = _resolve_inside(root, fe.path)
        if p is None:
            col.add("error", "FILE_PATH_ESCAPES_PACKAGE", "path resolves outside the package", fe.path)
        elif not p.is_file():
            col.add("error", "FILE_MISSING", "declared file not found", fe.path)
        elif p.stat().st_size != fe.size_bytes:
            col.add("error", "FILE_SIZE_MISMATCH", f"manifest {fe.size_bytes} B, actual {p.stat().st_size} B", fe.path)
        elif cfg.verify_hashes and sha256_file(p) != fe.sha256:
            col.add("error", "FILE_HASH_MISMATCH", "SHA-256 differs from manifest (corrupt or modified)", fe.path)
        else:
            usable[fe.path] = p
    declared = {fe.path for fe in manifest.files} | {MANIFEST_NAME}
    for p in sorted(root.rglob("*")):
        if p.is_file() and (rel := p.relative_to(root).as_posix()) not in declared:
            col.add("warning", "UNDECLARED_FILE", "file present but not listed in manifest", rel)

    def path_of(role: FileRole) -> tuple[str, Path] | None:
        fe = manifest.file(role)
        return (fe.path, usable[fe.path]) if fe and fe.path in usable else None

    stats: dict[str, object] = {}
    report.stats = stats

    # ---- calibration ----
    if (cal := path_of(FileRole.calibration)) is not None:
        try:
            calib = DeviceCalibration.model_validate_json(cal[1].read_bytes())
            if calib.calibration_id != manifest.calibration_id:
                col.add(
                    "error",
                    "CALIBRATION_ID_MISMATCH",
                    f"calibration.json has {calib.calibration_id}, manifest says {manifest.calibration_id}",
                    cal[0],
                )
        except ValidationError as e:
            for err in e.errors():
                col.add("error", "CALIBRATION_INVALID", _fmt_err(err), cal[0])

    # ---- events: recording window ----
    window: tuple[int, int] | None = None
    if (ev := path_of(FileRole.events)) is not None:
        starts, stops, prev_t = [], [], -1
        counts: Counter[str] = Counter()
        for line, r in iter_stream(ev[1], FileRole.events, ev[0], col):
            if r.t_mono_ns < prev_t:
                col.add("error", "TIME_NOT_MONOTONIC", "event timestamps decrease", ev[0], line)
            prev_t = max(prev_t, r.t_mono_ns)
            counts[r.event] += 1
            if r.event == "recording_start":
                starts.append(r.t_mono_ns)
            elif r.event == "recording_stop":
                stops.append(r.t_mono_ns)
        stats["events"] = dict(counts)
        if len(starts) != 1 or len(stops) > 1:
            col.add(
                "error",
                "RECORDING_WINDOW_INVALID",
                f"need one recording_start and at most one recording_stop (found {len(starts)}/{len(stops)})",
                ev[0],
            )
        elif not stops:
            if manifest.capture.session_state == "complete":
                col.add("error", "RECORDING_WINDOW_INVALID", "complete session without recording_stop", ev[0])
            else:
                col.add(
                    "warning",
                    "SESSION_PARTIAL",
                    f"partial session ({manifest.capture.session_state}) "
                    "without recording_stop; window ends at last event",
                    ev[0],
                )
                window = (starts[0], prev_t) if prev_t > starts[0] else None
        elif stops[0] <= starts[0]:
            col.add("error", "RECORDING_WINDOW_INVALID", "recording_stop is not after recording_start", ev[0])
        else:
            window = (starts[0], stops[0])
        if window:
            stats["recording_duration_s"] = round((window[1] - window[0]) / NS, 3)
    if manifest.capture.session_state != "complete":
        col.add("warning", "SESSION_PARTIAL", f"session_state is {manifest.capture.session_state}")

    tol = int(cfg.max_stream_outside_window_s * NS)

    def check_window(rel: str, first: int | None, last: int | None):
        if window and first is not None and last is not None and (first < window[0] - tol or last > window[1] + tol):
            col.add(
                "warning",
                "STREAM_OUTSIDE_RECORDING_WINDOW",
                f"stream spans {(first - window[0]) / NS:+.2f} s .. {(last - window[1]) / NS:+.2f} s "
                "relative to recording start/stop (clock mismatch?)",
                rel,
            )

    if (g := path_of(FileRole.gnss)) is not None:
        _gnss(manifest, g, cfg, col, stats, window, check_window, synthetic)
    if (i := path_of(FileRole.imu)) is not None:
        _imu(i, cfg, col, stats, check_window)
    for seg in manifest.video_segments:
        _segment(seg, usable, cfg, col, stats, check_window, manifest)

    # ---- metadata quality notes ----
    if manifest.video_segments and manifest.device.camera_timestamp_source == "unknown":
        col.add(
            "warning",
            "FRAME_CLOCK_UNVERIFIED",
            "camera timestamp source UNKNOWN: camera anchors may not share the elapsedRealtime clock",
        )
    if manifest.mount.camera_height_m is None:
        col.add("info", "MOUNT_HEIGHT_UNKNOWN", "camera height unknown: metric width estimation unavailable")
    if manifest.video_segments and manifest.calibration_id is None:
        col.add("info", "INTRINSICS_UNKNOWN", "no calibration: metric image measurements unavailable")
    if not manifest.mount.secured_hands_free:
        col.add("warning", "SAFETY_MOUNT_NOT_ATTESTED", "operator did not attest a secured, hands-free mount")
    if manifest.privacy.contains_unredacted_imagery:
        col.add("info", "PRIVACY_UNREDACTED", "unredacted imagery: keep local; redact faces/plates before sharing")


def _gnss(manifest, g, cfg, col, stats, window, check_window, synthetic):
    rel, path = g
    n = good = mock = 0
    first = prev_t = first_utc_ms = None
    prev_ll = None
    max_gap = gaps = 0
    length_m = 0.0
    off_min = off_max = None
    start_v, stop_v = [], []
    w = int(cfg.stationary_window_s * NS)
    for line, r in iter_stream(path, FileRole.gnss, rel, col):
        t = r.t_mono_ns
        if prev_t is not None and t <= prev_t:
            col.add("error", "TIME_NOT_MONOTONIC", "GNSS t_mono_ns must strictly increase", rel, line)
            continue
        if prev_t is not None:
            max_gap = max(max_gap, t - prev_t)
            gaps += (t - prev_t) > cfg.max_gnss_gap_s * NS
        n += 1
        first = t if first is None else first
        prev_t = t
        first_utc_ms = r.utc_time_ms if first_utc_ms is None else first_utc_ms
        off = r.utc_time_ms * 1_000_000 - t
        off_min = off if off_min is None else min(off_min, off)
        off_max = off if off_max is None else max(off_max, off)
        mock += r.is_mock
        if r.h_acc_m is not None and r.h_acc_m <= cfg.good_h_acc_m:
            good += 1
            ll = (r.lat_deg, r.lon_deg)
            if prev_ll is not None:
                length_m += haversine_m(*prev_ll, *ll)
            prev_ll = ll
        if window and r.speed_mps is not None:
            if abs(t - window[0]) <= w:
                start_v.append(r.speed_mps)
            if abs(t - window[1]) <= w:
                stop_v.append(r.speed_mps)
    if n == 0:
        col.add("error", "GNSS_EMPTY", "no valid GNSS fixes", rel)
        return
    dur = (prev_t - first) / NS
    rate = (n - 1) / dur if dur > 0 else None
    spread = (off_max - off_min) / NS
    stats["gnss"] = {
        "fixes": n,
        "rate_hz": round(rate, 3) if rate else None,
        "max_gap_s": round(max_gap / NS, 3),
        "gaps_over_threshold": gaps,
        "fraction_h_acc_le_threshold": round(good / n, 4),
        "h_acc_threshold_m": cfg.good_h_acc_m,
        "mock_fixes": mock,
        "raw_track_length_m": round(length_m, 1),
        "raw_track_length_note": "QC only: haversine sum of raw fixes with h_acc <= threshold; NOT a surveyed length",
        "utc_offset_spread_s": round(spread, 3),
    }
    if mock and not synthetic:
        col.add(
            "error",
            "MOCK_LOCATION_IN_RECORDED",
            f"{mock} mock/emulated fixes in a 'recorded' package; emulator/mock GPS is not field data",
            rel,
        )
    if rate is not None and rate < cfg.min_gnss_rate_hz:
        col.add("warning", "GNSS_RATE_LOW", f"{rate:.2f} Hz < {cfg.min_gnss_rate_hz} Hz", rel)
    if gaps:
        col.add("warning", "GNSS_GAP", f"{gaps} gaps > {cfg.max_gnss_gap_s} s (max {max_gap / NS:.1f} s)", rel)
    if good / n < 0.8:
        col.add("warning", "GNSS_LOW_ACCURACY", f"only {good / n:.0%} of fixes have h_acc <= {cfg.good_h_acc_m} m", rel)
    if spread > cfg.max_utc_offset_spread_s:
        col.add("warning", "CLOCK_UTC_DRIFT", f"GNSS UTC minus monotonic time varies by {spread:.2f} s", rel)
    cap_ms = manifest.capture.started_utc.timestamp() * 1000
    if abs(first_utc_ms - cap_ms) / 1000 > cfg.max_capture_utc_mismatch_s:
        col.add(
            "warning",
            "CAPTURE_UTC_MISMATCH",
            f"first GNSS UTC is {(first_utc_ms - cap_ms) / 1000:+.0f} s from capture.started_utc",
            rel,
        )
    check_window(rel, first, prev_t)
    if window:
        for label, v in (("START", start_v), ("STOP", stop_v)):
            if not v:
                col.add(
                    "info",
                    f"SAFETY_{label}_UNVERIFIED",
                    f"no GNSS speed within ±{cfg.stationary_window_s} s of recording {label.lower()}",
                    rel,
                )
            elif max(v) > cfg.stationary_speed_mps:
                col.add(
                    "warning",
                    f"SAFETY_{label}_IN_MOTION",
                    f"recording {label.lower()} while moving ({max(v):.2f} m/s > {cfg.stationary_speed_mps} m/s); "
                    "protocol requires stationary start/stop",
                    rel,
                )


def _imu(i, cfg, col, stats, check_window):
    rel, path = i
    per: dict[str, list] = {}
    for line, r in iter_stream(path, FileRole.imu, rel, col):
        s = per.setdefault(r.sensor, [0, None, None, 0])
        t = r.t_mono_ns
        if s[2] is not None and t <= s[2]:
            if t < s[2]:
                col.add("error", "TIME_NOT_MONOTONIC", f"{r.sensor} timestamps decrease", rel, line)
                continue
            s[3] += 1
        s[0] += 1
        s[1] = t if s[1] is None else s[1]
        s[2] = t
    out = {}
    for name, (cnt, first, last, dup) in sorted(per.items()):
        rate = (cnt - 1) / ((last - first) / NS) if cnt > 1 and last > first else None
        out[name] = {"samples": cnt, "measured_rate_hz": round(rate, 2) if rate else None, "duplicate_timestamps": dup}
        if dup:
            col.add("warning", "IMU_DUPLICATE_TIMESTAMPS", f"{name}: {dup} repeated timestamps", rel)
        if rate is not None and rate < cfg.min_imu_rate_hz:
            col.add("warning", "IMU_RATE_LOW", f"{name} measured {rate:.1f} Hz < {cfg.min_imu_rate_hz} Hz", rel)
        check_window(rel, first, last)
    stats["imu"] = out
    for needed in ("accelerometer", "gyroscope"):
        if needed not in per:
            col.add("warning", "IMU_UNAVAILABLE", f"no {needed} samples: motion analysis unavailable", rel)


def _segment(seg, usable, cfg, col, stats, check_window, manifest):
    seg_stats: dict[str, object] = {"pts_mapping_method": seg.pts_mapping.method}
    stats.setdefault("video_segments", {})[seg.segment_id] = seg_stats
    if seg.pts_mapping.method in ("recording_event_only", "unknown"):
        col.add(
            "warning",
            "FRAME_TIME_ESTIMATED",
            f"segment {seg.segment_id}: PTS->monotonic mapping is '{seg.pts_mapping.method}'; "
            "per-frame times carry large uncertainty",
            seg.video_path,
        )
    unc = seg.pts_mapping.uncertainty_ns
    if unc is not None and unc > 2 * NS / seg.nominal_fps:
        col.add(
            "warning",
            "FRAME_TIME_UNCERTAIN",
            f"segment {seg.segment_id}: PTS->monotonic uncertainty {unc / 1e6:.0f} ms exceeds 2 frame intervals "
            f"({2000 / seg.nominal_fps:.0f} ms); frame-to-GNSS/IMU association must carry this uncertainty",
            seg.video_path,
        )
    if seg.camera_timestamps_path and seg.camera_timestamps_path in usable:
        rel, n, first, prev_t, prev_fn = seg.camera_timestamps_path, 0, None, None, None
        intervals: list[int] = []
        for line, r in iter_stream(usable[rel], FileRole.camera_timestamps, rel, col):
            if prev_t is not None and r.t_sensor_ns <= prev_t:
                col.add("error", "TIME_NOT_MONOTONIC", "camera sensor timestamps must strictly increase", rel, line)
                continue
            if prev_fn is not None and r.frame_number <= prev_fn:
                col.add("error", "FRAME_NUMBER_NOT_INCREASING", "frame_number must increase", rel, line)
                continue
            if prev_t is not None and len(intervals) < 20_000:
                intervals.append(r.t_sensor_ns - prev_t)
            n += 1
            first = r.t_sensor_ns if first is None else first
            prev_t, prev_fn = r.t_sensor_ns, r.frame_number
        if n:
            med = statistics.median(intervals) if intervals else None
            fps = NS / med if med else None
            dropped = sum(1 for d in intervals if d > 1.5 * NS / seg.nominal_fps)
            seg_stats.update(
                {
                    "camera_anchor_frames": n,
                    "measured_fps_median": round(fps, 3) if fps else None,
                    "intervals_over_1_5x_nominal": dropped,
                }
            )
            if fps and abs(fps - seg.nominal_fps) / seg.nominal_fps > cfg.fps_tolerance_ratio:
                col.add("warning", "FPS_MISMATCH", f"median {fps:.2f} fps vs nominal {seg.nominal_fps}", rel)
            if dropped:
                col.add("warning", "FRAMES_DROPPED", f"{dropped} gaps > 1.5x nominal frame interval", rel)
            check_window(rel, first, prev_t)
        else:
            col.add("error", "CAMERA_TIMESTAMPS_EMPTY", "no camera timestamp rows", rel)
    if seg.video_path in usable and cfg.probe_video:
        probe = _ffprobe(usable[seg.video_path], cfg.ffprobe_timeout_s)
        if probe is None:
            col.add("info", "VIDEO_NOT_PROBED", "ffprobe not installed; container not checked", seg.video_path)
        elif not probe:
            col.add("error", "VIDEO_UNREADABLE", "ffprobe could not read a video stream", seg.video_path)
        else:
            seg_stats["probe"] = {k: probe.get(k) for k in ("codec_name", "width", "height", "nb_read_packets")}
            dims = (probe.get("width"), probe.get("height"))
            ok = {(seg.width_px, seg.height_px)}
            if seg.rotation_deg in (90, 270):
                ok.add((seg.height_px, seg.width_px))
            if dims not in ok:
                col.add(
                    "error",
                    "VIDEO_RESOLUTION_MISMATCH",
                    f"segment says {seg.width_px}x{seg.height_px}, file is {dims[0]}x{dims[1]}",
                    seg.video_path,
                )
