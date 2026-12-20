"""Evaluation metrics (known-answer tested in tests/test_evaluation.py).

Detection metrics reuse the M06 matcher (IoU >= 0.5 greedy by score, VOC-style all-point AP; mAP@[.5:.95] as the
mean over IoU 0.50..0.95). Geolocation errors are geodesic (WGS84). Uncertainty calibration compares observed
coverage of circular radii k*sigma with the nominal coverage of a circular bivariate normal, P(r <= k sigma) =
1 - exp(-k^2 / 2) (k = 1: 39.3 %, k = 2.4477: 95 %).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

K95 = 2.4477


# ---------------------------------------------------------------- detection / classification


def precision_recall_f1(tp: int, fp: int, fn: int) -> dict:
    if min(tp, fp, fn) < 0:
        raise ValueError("counts must be non-negative")
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * p * r / (p + r) if p is not None and r is not None and (p + r) > 0 else (0.0 if p == 0 or r == 0 else None)
    return {"precision": p, "recall": r, "f1": f, "tp": tp, "fp": fp, "fn": fn}


def detection_metrics(
    preds: list[list[dict]], gts: list[list[dict]], classes: Sequence[str], thresholds: dict[str, float] | None = None
) -> dict:
    """Per-class AP50, AP50:95, P/R/F1 and mAP over per-image box lists {label, x0, y0, x1, y1[, score]}."""
    from ..damage.evaluate import evaluate

    if len(preds) != len(gts):
        raise ValueError("preds and gts must have one entry per image")
    return evaluate(preds, gts, tuple(classes), thresholds)


def segmentation_iou(pred: np.ndarray, gt: np.ndarray, classes: Sequence[int]) -> dict:
    """Per-class IoU and mean IoU over classes present in prediction or ground truth (integer label masks)."""
    pred, gt = np.asarray(pred), np.asarray(gt)
    if pred.shape != gt.shape:
        raise ValueError(f"mask shapes differ: {pred.shape} vs {gt.shape}")
    per = {}
    for c in classes:
        p, g = pred == c, gt == c
        union = int(np.logical_or(p, g).sum())
        per[int(c)] = None if union == 0 else int(np.logical_and(p, g).sum()) / union
    vals = [v for v in per.values() if v is not None]
    return {"per_class": per, "mean_iou": float(np.mean(vals)) if vals else None}


# ---------------------------------------------------------------- regression / geometry


def mae_rmse(estimates: Sequence[float], truths: Sequence[float]) -> dict:
    e, t = np.asarray(estimates, float), np.asarray(truths, float)
    if e.shape != t.shape:
        raise ValueError("estimates and truths must have the same length")
    if e.size == 0:
        return {"mae": None, "rmse": None, "bias": None, "n": 0}
    d = e - t
    return {
        "mae": float(np.mean(np.abs(d))),
        "rmse": float(np.sqrt(np.mean(d**2))),
        "bias": float(np.mean(d)),
        "n": int(d.size),
    }


def coverage(valid: int, attempted: int) -> float | None:
    if valid < 0 or attempted < 0 or valid > attempted:
        raise ValueError("need 0 <= valid <= attempted")
    return valid / attempted if attempted else None


def length_pct_error(estimate_m: float, truth_m: float) -> float:
    if truth_m <= 0:
        raise ValueError("true length must be positive")
    return 100.0 * (estimate_m / truth_m - 1.0)


# ---------------------------------------------------------------- geolocation


def geodesic_errors(est: Sequence[tuple[float, float]], truth: Sequence[tuple[float, float]]) -> np.ndarray:
    """Distances in metres between (lon, lat) pairs."""
    from pyproj import Geod

    if len(est) != len(truth):
        raise ValueError("need one truth position per estimate")
    if not est:
        return np.zeros(0)
    g = Geod(ellps="WGS84")
    a, b = np.asarray(est, float), np.asarray(truth, float)
    if np.any(np.abs(a[:, 1]) > 90) or np.any(np.abs(b[:, 1]) > 90):
        raise ValueError("latitude out of range: positions must be (lon, lat)")
    _, _, d = g.inv(a[:, 0], a[:, 1], b[:, 0], b[:, 1])
    return np.asarray(d)


def error_summary(errors: Sequence[float]) -> dict:
    e = np.asarray(errors, float)
    if e.size == 0:
        return {"median_m": None, "p95_m": None, "mean_m": None, "n": 0}
    return {
        "median_m": float(np.median(e)),
        "p95_m": float(np.percentile(e, 95)),
        "mean_m": float(np.mean(e)),
        "n": int(e.size),
    }


def uncertainty_calibration(errors: Sequence[float], sigmas: Sequence[float]) -> dict:
    """Observed vs nominal coverage of 1-sigma and 95 % circles; ``ratio_95`` > 1 means conservative, < 1 overconfident."""
    e, s = np.asarray(errors, float), np.asarray(sigmas, float)
    if e.shape != s.shape:
        raise ValueError("one sigma per error")
    if np.any(s <= 0):
        raise ValueError("sigmas must be positive")
    if e.size == 0:
        return {"n": 0, "coverage_1sigma": None, "nominal_1sigma": 0.3935, "coverage_95": None, "nominal_95": 0.95}
    c1 = float(np.mean(e <= s))
    c95 = float(np.mean(e <= K95 * s))
    return {
        "n": int(e.size),
        "coverage_1sigma": c1,
        "nominal_1sigma": round(1 - math.exp(-0.5), 4),
        "coverage_95": c95,
        "nominal_95": 0.95,
        "ratio_95": c95 / 0.95,
        "median_normalised_error": float(np.median(e / s)),
    }


def duplicate_and_merge_rates(
    objects_detected: int, extra_tracks: int, tracks_with_true_owner: int, mixed_tracks: int
) -> dict:
    if min(objects_detected, extra_tracks, tracks_with_true_owner, mixed_tracks) < 0:
        raise ValueError("counts must be non-negative")
    return {
        "duplicate_rate": extra_tracks / objects_detected if objects_detected else None,
        "incorrect_merge_rate": mixed_tracks / tracks_with_true_owner if tracks_with_true_owner else None,
    }
