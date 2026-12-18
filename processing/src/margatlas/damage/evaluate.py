"""Detection evaluation (pure NumPy, COCO-style matching).

* Matching: per image and class, predictions sorted by score are greedily matched to the unmatched ground
  truth box with the highest IoU >= threshold.
* AP: 101-point interpolated precision (COCO), per class at IoU 0.5 and averaged over IoU 0.50:0.05:0.95.
* Operating point: per-class precision / recall / F1 at a score threshold. Thresholds are selected on the
  VALIDATION split (max F1) and then applied unchanged to the test split.
"""

from __future__ import annotations

import numpy as np

IOU_THRESHOLDS = np.round(np.arange(0.5, 0.96, 0.05), 2)


def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    x0 = np.maximum(a[:, None, 0], b[None, :, 0])
    y0 = np.maximum(a[:, None, 1], b[None, :, 1])
    x1 = np.minimum(a[:, None, 2], b[None, :, 2])
    y1 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x1 - x0, 0, None) * np.clip(y1 - y0, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    return inter / np.maximum(area_a[:, None] + area_b[None, :] - inter, 1e-12)


def _match(preds: list[dict], gts: list[dict], cls: str, iou_thr: float) -> tuple[list[tuple[float, bool]], int]:
    """Return [(score, is_tp)] over all images and number of GT boxes for one class."""
    scored: list[tuple[float, bool]] = []
    n_gt = 0
    for p_img, g_img in zip(preds, gts, strict=True):
        g = np.array([[b["x0"], b["y0"], b["x1"], b["y1"]] for b in g_img if b["label"] == cls]).reshape(-1, 4)
        p = [b for b in p_img if b["label"] == cls]
        p.sort(key=lambda b: -b["score"])
        n_gt += len(g)
        used = np.zeros(len(g), dtype=bool)
        pb = np.array([[b["x0"], b["y0"], b["x1"], b["y1"]] for b in p]).reshape(-1, 4)
        ious = iou_matrix(pb, g)
        for k, b in enumerate(p):
            best, bi = 0.0, -1
            for j in range(len(g)):
                if not used[j] and ious[k, j] >= iou_thr and ious[k, j] > best:
                    best, bi = ious[k, j], j
            if bi >= 0:
                used[bi] = True
            scored.append((b["score"], bi >= 0))
    return scored, n_gt


def average_precision(scored: list[tuple[float, bool]], n_gt: int) -> float | None:
    if n_gt == 0:
        return None
    if not scored:
        return 0.0
    s = sorted(scored, key=lambda x: -x[0])
    tp = np.cumsum([t for _, t in s])
    fp = np.cumsum([not t for _, t in s])
    rec = tp / n_gt
    prec = tp / np.maximum(tp + fp, 1e-12)
    prec = np.maximum.accumulate(prec[::-1])[::-1]  # precision envelope
    out = []
    for r in np.linspace(0, 1, 101):
        i = np.searchsorted(rec, r, side="left")
        out.append(prec[i] if i < len(prec) else 0.0)
    return float(np.mean(out))


def prf_at(scored: list[tuple[float, bool]], n_gt: int, thr: float) -> dict:
    tp = sum(1 for s, t in scored if s >= thr and t)
    fp = sum(1 for s, t in scored if s >= thr and not t)
    fn = n_gt - tp
    p = tp / (tp + fp) if tp + fp else None
    r = tp / n_gt if n_gt else None
    f1 = 2 * p * r / (p + r) if p and r else (0.0 if p is not None and r is not None else None)
    return {"threshold": thr, "tp": tp, "fp": fp, "fn": fn, "precision": p, "recall": r, "f1": f1}


def best_threshold(scored: list[tuple[float, bool]], n_gt: int, grid=np.round(np.arange(0.05, 0.96, 0.05), 2)) -> float:
    best, thr = -1.0, 0.5
    for t in grid:
        f = prf_at(scored, n_gt, float(t))["f1"] or 0.0
        if f > best:
            best, thr = f, float(t)
    return thr


def evaluate(
    preds: list[list[dict]], gts: list[list[dict]], classes: tuple[str, ...], thresholds: dict[str, float] | None = None
) -> dict:
    """preds/gts: per image lists of {label, x0, y0, x1, y1[, score]}. If thresholds is None they are chosen per
    class by max F1 (use only on validation data)."""
    per = {}
    chosen = {}
    for c in classes:
        s50, n = _match(preds, gts, c, 0.5)
        aps = [average_precision(_match(preds, gts, c, float(t))[0], n) for t in IOU_THRESHOLDS]
        thr = thresholds[c] if thresholds else best_threshold(s50, n)
        chosen[c] = thr
        per[c] = {
            "gt_boxes": n,
            "ap50": average_precision(s50, n),
            "ap50_95": None if n == 0 else float(np.mean(aps)),
            **prf_at(s50, n, thr),
        }
    valid = [c for c in classes if per[c]["gt_boxes"] > 0]
    tp = sum(per[c]["tp"] for c in classes)
    fp = sum(per[c]["fp"] for c in classes)
    fn = sum(per[c]["fn"] for c in classes)
    P = tp / (tp + fp) if tp + fp else None
    R = tp / (tp + fn) if tp + fn else None
    return {
        "per_class": per,
        "map50": float(np.mean([per[c]["ap50"] for c in valid])) if valid else None,
        "map50_95": float(np.mean([per[c]["ap50_95"] for c in valid])) if valid else None,
        "micro": {
            "precision": P,
            "recall": R,
            "f1": 2 * P * R / (P + R) if P and R else None,
            "tp": tp,
            "fp": fp,
            "fn": fn,
        },
        "thresholds": chosen,
        "images": len(gts),
        "iou_for_prf": 0.5,
    }
