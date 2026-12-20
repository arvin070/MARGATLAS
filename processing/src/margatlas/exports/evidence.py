"""Read supporting evidence from a stored survey package (shared by the API evidence endpoint, KMZ and reports).

Only files inside the stored package are read (path traversal refused). Video frames are decoded on demand to JPEG;
IMU / GNSS windows are CSV slices of the stored stream. Evidence imagery is unredacted: callers must check that the
user may see it (role permission ``evidence``) before including it anywhere.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from pathlib import Path


@dataclass
class EvidenceBlob:
    data: bytes
    media_type: str
    extension: str


class EvidenceUnavailable(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def read_evidence(
    pkg: Path,
    kind: str,
    package_path: str | None,
    frame_index: int | None,
    t_start_ns: int | None,
    t_end_ns: int | None,
    jpeg_quality: int = 90,
) -> EvidenceBlob:
    if not package_path:
        raise EvidenceUnavailable(404, "evidence has no stored file")
    p = (pkg / package_path).resolve()
    if pkg.resolve() not in p.parents or not p.is_file():
        raise EvidenceUnavailable(404, "evidence file not in the stored package")
    if kind == "video_frame" and frame_index is not None:
        import cv2

        cap = cv2.VideoCapture(str(p))
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            raise EvidenceUnavailable(404, "frame could not be decoded")
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])
        return EvidenceBlob(buf.tobytes(), "image/jpeg", "jpg")
    if kind in ("imu_window", "gnss_window"):
        out = io.StringIO()
        with p.open(newline="") as fh:
            rd = csv.DictReader(fh)
            w = csv.DictWriter(out, fieldnames=rd.fieldnames, lineterminator="\n")
            w.writeheader()
            for r in rd:
                t = int(r["t_mono_ns"])
                if (t_start_ns is None or t >= t_start_ns) and (t_end_ns is None or t <= t_end_ns):
                    w.writerow(r)
        return EvidenceBlob(out.getvalue().encode(), "text/csv", "csv")
    raise EvidenceUnavailable(415, f"evidence kind {kind} cannot be served")
