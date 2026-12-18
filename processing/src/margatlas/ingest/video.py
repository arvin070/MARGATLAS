"""Video metadata, presentation timestamps and memory-bounded frame access.

* Metadata and PTS come from ffprobe (container truth), not from OpenCV properties (which are estimates).
* Frames are decoded sequentially with OpenCV; only one decoded frame is held in memory at a time.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np


class VideoError(RuntimeError):
    pass


@dataclass(frozen=True)
class VideoMeta:
    codec: str
    width_px: int
    height_px: int
    rotation_deg: int
    avg_frame_rate: float | None
    time_base: str
    packets: int
    duration_s: float | None
    bit_rate: int | None
    pix_fmt: str | None

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _ffprobe() -> str:
    exe = shutil.which("ffprobe")
    if not exe:
        raise VideoError("ffprobe not found (install ffmpeg)")
    return exe


def _rate(s: str | None) -> float | None:
    try:
        f = Fraction(s)
        return float(f) if f > 0 else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def probe(path: Path, timeout_s: float = 120) -> VideoMeta:
    cmd = [
        _ffprobe(),
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        str(path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=True)
        data = json.loads(out.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError) as e:
        raise VideoError(f"ffprobe failed on {path.name}: {e}") from e
    streams = data.get("streams") or []
    if not streams:
        raise VideoError(f"no video stream in {path.name}")
    st = streams[0]
    rot = 0
    for sd in st.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(round(float(sd["rotation"])))
    if "rotate" in (st.get("tags") or {}):
        rot = int(st["tags"]["rotate"])
    rot %= 360
    fmt = data.get("format", {})
    dur = st.get("duration") or fmt.get("duration")
    br = st.get("bit_rate") or fmt.get("bit_rate")
    return VideoMeta(
        codec=st.get("codec_name", "unknown"),
        width_px=int(st["width"]),
        height_px=int(st["height"]),
        rotation_deg=rot,
        avg_frame_rate=_rate(st.get("avg_frame_rate")),
        time_base=st.get("time_base", "1/1"),
        packets=-1,
        duration_s=float(dur) if dur else None,
        bit_rate=int(br) if br and str(br).isdigit() else None,
        pix_fmt=st.get("pix_fmt"),
    )


def packet_pts_ns(path: Path, timeout_s: float = 600) -> np.ndarray:
    """Presentation timestamps of all video packets, in ns relative to the first (sorted, presentation order).

    Uses exact rational arithmetic with the stream time base. Packets without PTS are an error.
    """
    exe = _ffprobe()
    tb = subprocess.run(
        [
            exe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=time_base",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.strip()
    try:
        base = Fraction(tb.split(",")[0])
    except (ValueError, ZeroDivisionError) as e:
        raise VideoError(f"bad time_base {tb!r}") from e
    proc = subprocess.Popen(
        [exe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts", "-of", "csv=p=0", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    vals: list[int] = []
    missing = 0
    assert proc.stdout is not None
    for line in proc.stdout:
        v = line.strip().split(",")[0]
        if v in ("", "N/A"):
            missing += 1
            continue
        vals.append(int(v))
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as e:
        proc.kill()
        raise VideoError("ffprobe timed out reading packets") from e
    if proc.returncode != 0:
        raise VideoError(f"ffprobe packet read failed: {proc.stderr.read()[:300] if proc.stderr else ''}")
    if missing:
        raise VideoError(f"{missing} packets without PTS")
    if not vals:
        raise VideoError("no video packets")
    pts = np.sort(np.asarray(vals, dtype=np.int64))
    if np.any(np.diff(pts) <= 0):
        raise VideoError("duplicate presentation timestamps")
    rel = pts - pts[0]
    # exact conversion to ns: rel * num * 1e9 / den (rounded)
    return (rel * (base.numerator * 1_000_000_000) + base.denominator // 2) // base.denominator


def iter_frames(path: Path, wanted: set[int] | None, every_n: int | None = None) -> Iterator[tuple[int, np.ndarray]]:
    """Yield (presentation_index, BGR frame) sequentially; only one frame is held at a time.

    Frames not wanted are grabbed (demuxed/decoded by the backend) but not converted/returned.
    """
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise VideoError(f"OpenCV cannot open {path.name}")
    try:
        i = 0
        while True:
            take = (wanted is not None and i in wanted) or (every_n is not None and i % every_n == 0)
            if take:
                ok, frame = cap.read()
                if not ok:
                    break
                yield i, frame
            elif not cap.grab():
                break
            i += 1
    finally:
        cap.release()


@dataclass(frozen=True)
class ImageMetrics:
    laplacian_var: float
    sharpness_ratio: (
        float  # var(Laplacian) / var(intensity): contrast-normalised, so darkening alone does not read as blur
    )
    grey_std: float
    mean_luma: float
    dark_fraction: float
    bright_fraction: float


def image_metrics(
    frame_bgr: np.ndarray, analysis_width: int = 640, dark_luma: int = 40, bright_luma: int = 245
) -> ImageMetrics:
    """Blur (variance of Laplacian) and exposure metrics on a down-scaled grey image (scale-normalised)."""
    h, w = frame_bgr.shape[:2]
    if w > analysis_width:
        frame_bgr = cv2.resize(
            frame_bgr, (analysis_width, max(1, round(h * analysis_width / w))), interpolation=cv2.INTER_AREA
        )
    grey = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    lap = cv2.Laplacian(grey, cv2.CV_64F)
    n = grey.size
    gv = float(grey.astype(np.float64).var())
    return ImageMetrics(
        laplacian_var=float(lap.var()),
        sharpness_ratio=float(lap.var() / gv) if gv > 0 else 0.0,
        grey_std=float(np.sqrt(gv)),
        mean_luma=float(grey.mean()),
        dark_fraction=float(np.count_nonzero(grey < dark_luma) / n),
        bright_fraction=float(np.count_nonzero(grey > bright_luma) / n),
    )
