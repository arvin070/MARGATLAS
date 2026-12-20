"""Redaction of faces and number plates in evidence frames before they leave the evidence store.

Two layers, applied together:

1. **focus** (when the evidence has the detection's bounding box): everything outside the box, enlarged by
   ``FOCUS_MARGIN`` on each side, is pixelated beyond recognition. People and vehicles are almost always outside a
   road-defect box, so this does not depend on any detector working. It is the default for camera detections.
2. **detector**: OpenCV Haar cascades for frontal / profile faces and number plates; detected regions (with a margin)
   are pixelated and blurred everywhere, including inside the focus box.
3. Without a box, frames get the detector layer plus **road_band**: everything above the horizon band and the outer
   sides of the frame is pixelated, keeping the road surface ahead.

Limits (measured evidence missing): the Haar cascades are generic, old detectors; their recall on Indian roads, on
two-wheeler riders with helmets and on Indian plate formats has NOT been measured (no labelled data). That is why
the detector is never the only layer, why unredacted imagery is restricted to administrators (every access audited)
and why exports and reports contain only redacted frames.

Cascade files are looked up in ``MARGATLAS_HAAR_DIR``, ``cv2.data``, then the system OpenCV data directories.
**In the pinned environment (opencv-python-headless 5.1) ``cv2.CascadeClassifier`` no longer exists**, so the
detector layer is unavailable and reported as such (``X-Redaction: ...; detector=unavailable``); focus / road_band
still apply. A maintained detector (e.g. a licensed face / plate model) is a documented follow-up.
"""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

FOCUS_MARGIN = 0.25
CASCADES = {
    "face": ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"),
    "plate": ("haarcascade_russian_plate_number.xml", "haarcascade_license_plate_rus_16stages.xml"),
}


@dataclass
class RedactionReport:
    mode: str  # focus+detector | road_band+detector | focus | road_band (detector unavailable)
    faces: int = 0
    plates: int = 0
    detector_available: bool = False
    boxes: list[tuple[int, int, int, int, str]] = field(default_factory=list)

    def header(self) -> str:
        return (
            f"{self.mode}; faces={self.faces}; plates={self.plates}; "
            f"detector={'available' if self.detector_available else 'unavailable'}"
        )


def _dirs() -> list[Path]:
    out = []
    if os.environ.get("MARGATLAS_HAAR_DIR"):
        out.append(Path(os.environ["MARGATLAS_HAAR_DIR"]))
    data = getattr(getattr(cv2, "data", None), "haarcascades", None)
    if data:
        out.append(Path(data))
    out += [
        Path(p)
        for p in sorted(glob.glob("/usr/share/opencv*/haarcascades"))
        + sorted(glob.glob("/usr/local/share/opencv*/haarcascades"))
    ]
    return out


@lru_cache(maxsize=1)
def cascades() -> dict[str, list]:
    found: dict[str, list] = {"face": [], "plate": []}
    if not hasattr(cv2, "CascadeClassifier"):  # OpenCV 5 moved Haar cascades out of the main module
        return found
    for kind, names in CASCADES.items():
        for n in names:
            for d in _dirs():
                f = d / n
                if f.is_file():
                    c = cv2.CascadeClassifier(str(f))
                    if not c.empty():
                        found[kind].append(c)
                        break
    return found


def detect(img: np.ndarray) -> list[tuple[int, int, int, int, str]]:
    """(x0, y0, x1, y1, kind) of faces and plates found by the cascades (empty when unavailable)."""
    cs = cascades()
    if not (cs["face"] or cs["plate"]):
        return []
    gray = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img)
    h, w = gray.shape
    min_side = max(12, int(min(h, w) * 0.02))
    out = []
    for kind, cl in cs.items():
        for c in cl:
            for x, y, bw, bh in c.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(min_side, min_side)):
                out.append((int(x), int(y), int(x + bw), int(y + bh), kind))
            if kind == "face":  # profile cascade only sees left profiles: also run on the mirrored image
                for x, y, bw, bh in c.detectMultiScale(
                    cv2.flip(gray, 1), scaleFactor=1.1, minNeighbors=4, minSize=(min_side, min_side)
                ):
                    out.append((int(w - x - bw), int(y), int(w - x), int(y + bh), kind))
    return out


def _pixelate(region: np.ndarray, block: int) -> np.ndarray:
    h, w = region.shape[:2]
    if h == 0 or w == 0:
        return region
    small = cv2.resize(region, (max(1, w // block), max(1, h // block)), interpolation=cv2.INTER_LINEAR)
    return cv2.GaussianBlur(cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST), (0, 0), sigmaX=block / 2)


def redact(
    img: np.ndarray, keep_box: tuple[float, float, float, float] | None = None, detector=detect
) -> tuple[np.ndarray, RedactionReport]:
    """Return a redacted copy. ``keep_box``: (x0, y0, x1, y1) of the evidence detection in pixels, if known."""
    if img is None or img.size == 0:
        raise ValueError("empty image")
    out = img.copy()
    h, w = out.shape[:2]
    block = max(8, min(h, w) // 20)
    mask_keep = np.zeros((h, w), bool)
    if keep_box is not None:
        x0, y0, x1, y1 = keep_box
        if not (0 <= x0 < x1 and 0 <= y0 < y1):
            raise ValueError("keep_box must be (x0, y0, x1, y1) with x0 < x1 and y0 < y1")
        mx, my = (x1 - x0) * FOCUS_MARGIN, (y1 - y0) * FOCUS_MARGIN
        a, b = int(max(0, x0 - mx)), int(max(0, y0 - my))
        c, d = int(min(w, x1 + mx)), int(min(h, y1 + my))
        mask_keep[b:d, a:c] = True
        mode = "focus"
    else:
        # road band: lower 55 % of the frame, central 80 % of the width
        mask_keep[int(h * 0.45) :, int(w * 0.1) : int(w * 0.9)] = True
        mode = "road_band"
    coarse = _pixelate(out, block * 2)
    out[~mask_keep] = coarse[~mask_keep]
    boxes = detector(img)
    available = bool(cascades()["face"] or cascades()["plate"]) if detector is detect else True
    for x0, y0, x1, y1, _k in boxes:
        mx, my = int((x1 - x0) * 0.2), int((y1 - y0) * 0.2)
        a, b, c, d = max(0, x0 - mx), max(0, y0 - my), min(w, x1 + mx), min(h, y1 + my)
        out[b:d, a:c] = _pixelate(out[b:d, a:c], max(4, (c - a) // 6))
    rep = RedactionReport(
        mode=f"{mode}+detector" if available else mode,
        faces=sum(1 for b in boxes if b[4] == "face"),
        plates=sum(1 for b in boxes if b[4] == "plate"),
        detector_available=available,
        boxes=boxes,
    )
    return out, rep


def redact_jpeg(data: bytes, keep_box=None, quality: int = 88) -> tuple[bytes, RedactionReport]:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("not a decodable image")
    out, rep = redact(img, keep_box)
    ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return buf.tobytes(), rep
