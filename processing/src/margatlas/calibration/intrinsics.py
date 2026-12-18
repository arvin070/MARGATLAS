"""Checkerboard intrinsic calibration (OpenCV), distortion correction and resolution-specific profiles.

Calibrate from frames of a calibration VIDEO recorded by the capture app at the survey resolution whenever
possible: still photos use a different sensor crop/processing and their intrinsics do not transfer to video.
Video stabilisation (EIS) must be off: it changes the effective intrinsics frame by frame.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np


@dataclass(frozen=True)
class Board:
    cols: int  # inner corners per row
    rows: int  # inner corners per column
    square_m: float

    def object_points(self) -> np.ndarray:
        g = np.zeros((self.rows * self.cols, 3), np.float32)
        g[:, :2] = np.mgrid[0 : self.cols, 0 : self.rows].T.reshape(-1, 2) * self.square_m
        return g

    @staticmethod
    def parse(spec: str, square_m: float) -> Board:
        c, r = spec.lower().split("x")
        return Board(int(c), int(r), square_m)


def detect(gray: np.ndarray, board: Board) -> np.ndarray | None:
    """Sub-pixel corners (N,1,2) or None. Tries the robust SB detector first, then the classic one."""
    ok, corners = cv2.findChessboardCornersSB(
        gray, (board.cols, board.rows), flags=cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_ACCURACY
    )
    if ok:
        return corners.reshape(-1, 1, 2).astype(np.float32)  # OpenCV 5 returns (N, 2)
    ok, corners = cv2.findChessboardCorners(
        gray, (board.cols, board.rows), flags=cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE
    )
    if not ok:
        return None
    c = cv2.cornerSubPix(
        gray, corners, (5, 5), (-1, -1), (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 1e-3)
    )
    return c.reshape(-1, 1, 2).astype(np.float32)


def frames_from_images(paths: list[Path]):
    for p in sorted(paths):
        img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if img is not None:
            yield p.name, img


def frames_from_video(path: Path, every_s: float = 0.5):
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(every_s * fps)))
    i = 0
    try:
        while True:
            if i % step == 0:
                ok, f = cap.read()
                if not ok:
                    break
                yield f"frame_{i:06d}", cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
            elif not cap.grab():
                break
            i += 1
    finally:
        cap.release()


@dataclass
class IntrinsicResult:
    width_px: int
    height_px: int
    K: np.ndarray
    dist: np.ndarray  # k1 k2 p1 p2 k3
    rms_px: float
    per_view_rms_px: dict[str, float]
    views_used: int
    views_rejected: list[str]
    coverage_fraction: float
    std_intrinsics: dict[str, float]
    grade: str
    grade_reasons: list[str] = field(default_factory=list)


def calibrate(frames, board: Board, *, min_views: int = 10, coverage_grid: int = 8) -> IntrinsicResult:
    objp = board.object_points()
    obj, img, names, rejected = [], [], [], []
    size = None
    cover = None
    for name, gray in frames:
        if size is None:
            size = (gray.shape[1], gray.shape[0])
            cover = np.zeros((coverage_grid, coverage_grid), bool)
        elif (gray.shape[1], gray.shape[0]) != size:
            rejected.append(f"{name}: resolution differs")
            continue
        c = detect(gray, board)
        if c is None:
            rejected.append(f"{name}: board not found")
            continue
        obj.append(objp)
        img.append(c)
        names.append(name)
        gx = np.clip((c[:, 0, 0] / size[0] * coverage_grid).astype(int), 0, coverage_grid - 1)
        gy = np.clip((c[:, 0, 1] / size[1] * coverage_grid).astype(int), 0, coverage_grid - 1)
        cover[gy, gx] = True
    if size is None or len(obj) < 3:
        raise ValueError(f"need at least 3 views with a detected board (got {len(obj)}); rejected: {rejected[:5]}")
    flags = cv2.CALIB_FIX_K3 if len(obj) < 15 else 0  # k3 poorly constrained with few views
    rms, K, dist, rvecs, tvecs, std_in, _, per_view = cv2.calibrateCameraExtended(
        obj, img, size, None, None, flags=flags
    )
    dist = dist.ravel()[:5]
    std_in = std_in.ravel()
    per = {n: float(e) for n, e in zip(names, per_view.ravel(), strict=True)}
    cov = float(cover.mean())
    reasons, grade = [], "good"

    def lower(to, why):
        nonlocal grade
        order = ["good", "acceptable", "poor"]
        grade = to if order.index(to) > order.index(grade) else grade
        reasons.append(f"[{to}] {why}")

    if len(obj) < min_views:
        lower("poor", f"only {len(obj)} usable views (< {min_views})")
    if rms > 1.0:
        lower("poor", f"reprojection RMS {rms:.2f} px > 1.0")
    elif rms > 0.5:
        lower("acceptable", f"reprojection RMS {rms:.2f} px > 0.5")
    if cov < 0.5:
        lower("poor", f"board covered only {cov:.0%} of the image grid (corners/edges unconstrained)")
    elif cov < 0.75:
        lower("acceptable", f"board covered {cov:.0%} of the image grid")
    if abs(K[0, 0] / K[1, 1] - 1) > 0.02:
        lower("acceptable", f"fx/fy = {K[0, 0] / K[1, 1]:.3f} (square pixels expected)")
    if abs(K[0, 2] - size[0] / 2) > 0.1 * size[0] or abs(K[1, 2] - size[1] / 2) > 0.1 * size[1]:
        lower("acceptable", "principal point far from the image centre")
    bad_views = [n for n, e in per.items() if e > 2 * rms and e > 0.5]
    if bad_views:
        reasons.append(f"[note] views with high error (consider removing): {bad_views[:10]}")
    if not reasons:
        reasons.append("no issue detected")
    return IntrinsicResult(
        size[0],
        size[1],
        K,
        dist,
        float(rms),
        per,
        len(obj),
        rejected,
        cov,
        {
            "fx_px": float(std_in[0]),
            "fy_px": float(std_in[1]),
            "cx_px": float(std_in[2]),
            "cy_px": float(std_in[3]),
            "k1": float(std_in[4]),
            "k2": float(std_in[5]),
        },
        grade,
        reasons,
    )


def undistort_points(px: np.ndarray, K: np.ndarray, dist: np.ndarray) -> np.ndarray:
    """Pixel (N,2) -> normalised image coordinates (N,2) on the z = 1 plane."""
    return cv2.undistortPoints(np.asarray(px, np.float64).reshape(-1, 1, 2), K, dist).reshape(-1, 2)


def undistort_image(
    img: np.ndarray, K: np.ndarray, dist: np.ndarray, alpha: float = 0.0
) -> tuple[np.ndarray, np.ndarray]:
    h, w = img.shape[:2]
    newK, _ = cv2.getOptimalNewCameraMatrix(K, dist, (w, h), alpha)
    return cv2.undistort(img, K, dist, None, newK), newK


def scale_profile(K: np.ndarray, from_size: tuple[int, int], to_size: tuple[int, int]) -> np.ndarray:
    """Intrinsics for another resolution of the SAME stream geometry (pure scaling). Refuses aspect changes,
    which imply a different sensor crop that scaling cannot represent. Distortion coefficients (normalised
    coordinates) are unchanged by scaling."""
    sx, sy = to_size[0] / from_size[0], to_size[1] / from_size[1]
    if abs(sx / sy - 1) > 1e-3:
        raise ValueError(f"aspect ratio differs ({from_size} -> {to_size}): recalibrate at the target resolution")
    S = np.diag([sx, sy, 1.0])
    K2 = S @ K
    # pixel-centre convention: (c + 0.5) * s - 0.5
    K2[0, 2] = (K[0, 2] + 0.5) * sx - 0.5
    K2[1, 2] = (K[1, 2] + 0.5) * sy - 0.5
    return K2
