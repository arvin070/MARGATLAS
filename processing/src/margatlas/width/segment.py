"""Road-surface segmentation and lane-marking detection in the metric bird's-eye view.

Classical, explainable and training-free (no labelled road-segmentation data exists for MARGATLAS yet):

1. Features per BEV cell: CIE Lab (L down-weighted through a large variance floor, for shadow tolerance) and
   local texture (standard deviation of L over ~0.25 m).
2. Seed = the surface directly ahead of the vehicle (x_min + 0.3 .. + 3.3 m, |y| <= 0.8 m): the vehicle is assumed
   to drive on the carriageway. Bright marking pixels are excluded from the seed.
3. Robust road appearance model (median + trimmed covariance with variance floors); Mahalanobis d^2 per cell.
4. Road mask = (d^2 < threshold) OR marking, opened/closed (0.1 / 0.3 m), the connected component holding the
   seed, holes filled (potholes, patches and markings fully inside the road stay road).
5. Markings: white/yellow top-hat ridges, thin across and elongated along the road (>= 0.8 m).

Segmentation quality is reported (seed visibility, seed homogeneity) and used to reject frames; boundary contrast
is assessed per side in section.py. The method is replaceable: any segmenter producing a BEV mask of the same
shape can be passed to ``section.measure_frame`` (``mask_override``).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .ipm import Bev


@dataclass(frozen=True)
class SegConfig:
    seed_x0_m: float = 0.3
    seed_len_m: float = 3.0
    seed_half_width_m: float = 0.8
    d2_threshold: float = 16.0
    l_var_floor: float = 12.0**2
    ab_var_floor: float = 2.0**2
    tex_var_floor: float = 1.5**2
    tex_window_m: float = 0.25
    open_m: float = 0.10
    close_m: float = 0.30
    min_seed_valid: float = 0.7
    min_seed_inlier: float = 0.75
    marking_tophat_m: float = 0.6
    marking_min_contrast: float = 22.0
    marking_min_length_m: float = 0.8


@dataclass
class Segmentation:
    mask: np.ndarray  # bool road surface (incl. markings and enclosed holes)
    d2: np.ndarray  # float Mahalanobis distance^2 to the road model (inf where invalid)
    marking: np.ndarray  # bool marking pixels
    seed_valid_fraction: float
    seed_inlier_fraction: float
    code: str | None
    reason: str | None
    feat: np.ndarray | None = None  # (rows, cols, 4) features (for sub-cell edge refinement)


def _odd(n: float) -> int:
    k = max(1, int(round(n)))
    return k if k % 2 else k + 1


def _fill_holes(mask: np.ndarray) -> np.ndarray:
    inv = (~mask).astype(np.uint8)
    h, w = inv.shape
    ff = np.pad(inv, 1, constant_values=1)
    m2 = np.zeros((h + 4, w + 4), np.uint8)
    cv2.floodFill(ff, m2, (0, 0), 2)
    outside = ff[1:-1, 1:-1] == 2
    return mask | (~outside & (inv == 1))


def features(bev: Bev, cfg: SegConfig) -> np.ndarray:
    lab = cv2.cvtColor(bev.image, cv2.COLOR_BGR2LAB).astype(np.float32)
    L = lab[..., 0]
    k = _odd(cfg.tex_window_m / bev.grid.res_m)
    m = cv2.blur(L, (k, k))
    m2 = cv2.blur(L * L, (k, k))
    tex = np.sqrt(np.maximum(m2 - m * m, 0))
    return np.dstack([L, lab[..., 1], lab[..., 2], tex])


def detect_markings(bev: Bev, cfg: SegConfig) -> np.ndarray:
    lab = cv2.cvtColor(bev.image, cv2.COLOR_BGR2LAB)
    res = bev.grid.res_m
    kw = _odd(cfg.marking_tophat_m / res)
    kern = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1))  # wide across the road (columns), thin along
    th_l = cv2.morphologyEx(lab[..., 0], cv2.MORPH_TOPHAT, kern).astype(np.float32)
    th_b = cv2.morphologyEx(lab[..., 2], cv2.MORPH_TOPHAT, kern).astype(np.float32)  # yellow: high b*
    cand = ((th_l > cfg.marking_min_contrast) | (th_b > cfg.marking_min_contrast * 0.6)) & bev.valid
    n, lab_cc, st, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8), connectivity=8)
    keep = np.zeros(n, bool)
    min_rows = cfg.marking_min_length_m / res
    for c in range(1, n):
        hgt, wid = st[c, cv2.CC_STAT_HEIGHT], st[c, cv2.CC_STAT_WIDTH]
        keep[c] = hgt >= min_rows and wid * res <= 0.6 + 0.15 * hgt * res  # elongated along x, thin in y
    return keep[lab_cc] & cand


def segment_road(bev: Bev, cfg: SegConfig = SegConfig()) -> Segmentation:
    g = bev.grid
    rows = np.arange(g.rows)
    cols = np.arange(g.cols)
    xr = g.x_of_row(rows)
    yc = g.y_of_col(cols)
    sr = (xr >= g.x_min_m + cfg.seed_x0_m) & (xr <= g.x_min_m + cfg.seed_x0_m + cfg.seed_len_m)
    sc = np.abs(yc) <= cfg.seed_half_width_m
    seed = np.zeros((g.rows, g.cols), bool)
    seed[np.ix_(sr, sc)] = True
    inf = np.full((g.rows, g.cols), np.inf, np.float32)
    empty = np.zeros((g.rows, g.cols), bool)
    sv = float((seed & bev.valid).sum() / max(1, seed.sum()))
    if sv < cfg.min_seed_valid:
        return Segmentation(
            empty, inf, empty, sv, 0.0, "seed_not_visible", f"only {sv:.0%} of the road seed ahead is in view"
        )
    F = features(bev, cfg)
    marking = detect_markings(bev, cfg)
    s_mask = seed & bev.valid & ~marking
    S = F[s_mask].astype(np.float64)
    if len(S) < 50:
        return Segmentation(empty, inf, marking, sv, 0.0, "seed_not_visible", "too few seed pixels")
    med = np.median(S, axis=0)
    floors = np.array([cfg.l_var_floor, cfg.ab_var_floor, cfg.ab_var_floor, cfg.tex_var_floor])
    cov = np.cov(S.T) + np.diag(floors) * 1e-3
    for _ in range(2):  # trimmed re-estimate (drops shadows edges, debris, stray markings in the seed)
        ic = np.linalg.inv(cov)
        dd = np.einsum("ij,jk,ik->i", S - med, ic, S - med)
        keep = dd <= np.quantile(dd, 0.9)
        med = np.median(S[keep], axis=0)
        cov = np.cov(S[keep].T)
    cov = cov + np.diag(np.maximum(floors - np.diag(cov), 0))
    ic = np.linalg.inv(cov)
    D = F.reshape(-1, 4).astype(np.float64) - med
    d2 = np.einsum("ij,jk,ik->i", D, ic, D).reshape(g.rows, g.cols).astype(np.float32)
    d2[~bev.valid] = np.inf
    inl = float((d2[s_mask] < cfg.d2_threshold).mean())
    road = ((d2 < cfg.d2_threshold) | marking) & bev.valid
    ko, kc = _odd(cfg.open_m / g.res_m), _odd(cfg.close_m / g.res_m)
    road = cv2.morphologyEx(
        road.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ko, ko))
    )
    road = cv2.morphologyEx(road, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kc, kc)))
    n, lab_cc = cv2.connectedComponents(road, connectivity=4)
    if n <= 1:
        return Segmentation(empty, d2, marking, sv, inl, "poor_segmentation", "no road component")
    counts = np.bincount(lab_cc[seed & bev.valid], minlength=n)
    counts[0] = 0
    comp = int(np.argmax(counts))
    mask = _fill_holes(lab_cc == comp) & bev.valid
    if inl < cfg.min_seed_inlier:
        return Segmentation(
            mask,
            d2,
            marking,
            sv,
            inl,
            "poor_segmentation",
            f"road seed not homogeneous ({inl:.0%} of seed pixels fit the road model)",
            F,
        )
    return Segmentation(mask, d2, marking, sv, inl, None, None, F)
