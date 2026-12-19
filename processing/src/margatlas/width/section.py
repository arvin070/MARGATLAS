"""Carriageway boundaries, perpendicular cross-sections and per-frame width measurement with rejection.

Per frame (vehicle frame, metres):
1. IPM (ipm.py) and road segmentation (segment.py).
2. Boundary extraction: every BEV row is scanned outwards from the seed column; an edge is the last road cell
   before >= ``persistence_m`` of non-road. If the scan reaches the edge of the camera's ground footprint while
   still on road, that side is *censored* (edge out of view) for that row. Left/right boundaries are fitted with a
   robust (Tukey IRLS) polynomial y(x); the residual spread is the boundary-localisation uncertainty.
3. Edge lines (shoulder differentiation): continuous markings within 2.5 m inside a surface edge on >= 60 % of the
   fitted rows define the carriageway edge (outer edge of the line); paved surface beyond it >= 0.3 m is a paved
   shoulder. Without an edge line the carriageway edge is the surface boundary and the shoulder is undetermined
   (unpaved shoulders are not differentiated).
4. Geometry check and pitch refinement (pitch_check): with road heading theta and a pitch-like scale error k
   (y' = y (1 + k x)), edge slopes are theta + k y, so only rho = (dw/dx)/w is observable. rho is fused with the
   mount+IMU pitch prior and a prior on real width change; implausible rho (grade change, gross pitch error, real
   taper beyond the model) rejects the frame, otherwise the posterior pitch is used to re-measure.
5. Cross-sections at fixed stations ahead of the camera, perpendicular to the fitted road axis (mid-line of the two
   boundaries). Edges are re-measured on the raw mask along the cross-section (sub-cell refined) and compared with
   the fitted boundaries (irregular / occluded edges rejected); the reported edge is the robust boundary fit plus
   the median sub-cell offset of the refined samples (texture noise averaged over many rows). Width uncertainty = edge pixels + segmentation + static mount +
   dynamic attitude (ipm.width_uncertainty) in quadrature.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .ipm import Bev, BevGrid, CameraPose, PoseSigmas, make_bev, width_uncertainty
from .segment import SegConfig, Segmentation, segment_road


@dataclass(frozen=True)
class SectionConfig:
    stations_m: tuple[float, ...] = (5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0)
    persistence_m: float = 0.25
    max_scan_m: float = 9.0
    min_fit_span_m: float = 1.5
    max_extrapolation_m: float = 0.5
    irregular_tol_m: float = 0.25
    taper_sigma_per_m: float = 0.002  # prior spread of real relative width change (dw/dx)/w
    max_pitch_check_z: float = 3.0
    min_side_contrast: float = 1.2
    edge_line_band_m: float = 2.5
    edge_line_min_fraction: float = 0.6
    shoulder_min_m: float = 0.3
    max_sigma_m: float = 0.5
    min_lever_m: float = 1.0
    min_boundary_inlier_fraction: float = 0.85
    max_boundary_step_m: float = 0.3


@dataclass
class CrossSection:
    station_x_m: float
    status: str  # ok | rejected
    code: str | None = None
    reason: str | None = None
    centre_xy: tuple[float, float] | None = None
    normal: tuple[float, float] | None = None
    width_m: float | None = None
    surface_width_m: float | None = None
    shoulder_status: str | None = None
    shoulder_left_m: float | None = None
    shoulder_right_m: float | None = None
    edge_source_left: str | None = None
    edge_source_right: str | None = None
    sigma_m: float | None = None
    sigma_components: dict[str, float] | None = None
    confidence: float | None = None
    occluded: bool = False


@dataclass
class FrameResult:
    sections: list[CrossSection]
    code: str | None
    reason: str | None
    metrics: dict = field(default_factory=dict)
    bev: Bev | None = None
    seg: Segmentation | None = None
    pose_used: CameraPose | None = None
    refined: bool = False


def _scan(mask: np.ndarray, valid: np.ndarray, start: int, step: int, p: int) -> tuple[int | None, bool]:
    """Index of the last road cell before >= p non-road cells, scanning from start; (None, True) if censored."""
    n = len(mask)
    j, last = start, None
    while 0 <= j < n:
        if not valid[j]:
            return None, True
        if mask[j]:
            last = j
            j += step
            continue
        k, cnt = j, 0
        while 0 <= k < n and valid[k] and not mask[k] and cnt < p:
            cnt += 1
            k += step
        if cnt >= p:
            return last, False
        if not (0 <= k < n) or not valid[k]:
            return None, True
        j = k
    return None, True


def robust_poly(x: np.ndarray, y: np.ndarray, deg: int, iters: int = 8) -> tuple[np.ndarray, float, np.ndarray]:
    w = np.ones(len(x))
    coef = np.polyfit(x, y, deg)
    sig = 0.0
    for _ in range(iters):
        r = y - np.polyval(coef, x)
        sig = max(1.4826 * float(np.median(np.abs(r - np.median(r)))), 1e-3)
        u = r / (4.685 * sig)
        w = np.where(np.abs(u) < 1, (1 - u**2) ** 2, 0.0)
        if w.sum() < deg + 2:
            break
        coef = np.polyfit(x, y, deg, w=np.sqrt(w))
    r = y - np.polyval(coef, x)
    inl = np.abs(r) <= max(3 * sig, 0.1)  # >= 2 BEV cells: quantisation is not an outlier
    return coef, float(np.std(r[inl])) if inl.sum() > 2 else sig, inl


def _side_fit(xs: np.ndarray, ys: np.ndarray, cfg: SectionConfig):
    if len(xs) < 10 or xs.max() - xs.min() < cfg.min_fit_span_m:
        return None
    deg = 2 if (xs.max() - xs.min() >= 4.0 and len(xs) >= 40) else 1
    coef, sig, inl = robust_poly(xs, ys, deg)
    o = np.argsort(xs)
    xo_, yo_ = xs[o], ys[o]
    steps = []
    h = 7  # compare medians of the 7 rows before / after (single noisy rows are not steps)
    for k in range(h, len(o) - h):
        if xo_[k + h - 1] - xo_[k - h] <= 1.0:
            steps.append(abs(np.median(yo_[k : k + h]) - np.median(yo_[k - h : k])))
    return {
        "coef": coef,
        "sigma": sig,
        "x_lo": float(xs.min()),
        "x_hi": float(xs.max()),
        "n": int(len(xs)),
        "inlier_fraction": float(inl.mean()),
        "max_step_m": float(max(steps)) if steps else 0.0,
    }


def _sample_along(seg_mask, valid, grid: BevGrid, c: np.ndarray, n: np.ndarray, s: np.ndarray):
    pts = c[None, :] + s[:, None] * n[None, :]
    r = np.rint(grid.row_of_x(pts[:, 0])).astype(int)
    q = np.rint(grid.col_of_y(pts[:, 1])).astype(int)
    inside = (r >= 0) & (r < grid.rows) & (q >= 0) & (q < grid.cols)
    m = np.zeros(len(s), bool)
    v = np.zeros(len(s), bool)
    m[inside] = seg_mask[r[inside], q[inside]]
    v[inside] = valid[r[inside], q[inside]]
    return m, v, r, q, inside


def _bilinear(F: np.ndarray, grid: BevGrid, pts: np.ndarray) -> np.ndarray:
    import cv2

    mx = grid.col_of_y(pts[:, 1]).astype(np.float32).reshape(1, -1)
    my = grid.row_of_x(pts[:, 0]).astype(np.float32).reshape(1, -1)
    return cv2.remap(F.astype(np.float32), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).reshape(
        len(pts), -1
    )


def refine_edge(
    F: np.ndarray, grid: BevGrid, c: np.ndarray, d: np.ndarray, e: float, *, max_shift: float = 0.06
) -> float:
    """Sub-cell edge position along unit direction d from c: the 50 % crossing of the feature-space transition
    between the inside (e-0.10..e-0.03 m) and outside (e+0.03..e+0.10 m) appearance (narrow windows: an edge
    line beside the edge must not enter the inside window), averaged over 5 lines
    parallel to the cross-section (+-0.2 m along the road). Unbiased for symmetric blur; returns e unchanged when
    the transition is not clear."""
    t = np.array([d[1], -d[0]])
    s = np.arange(e - 0.12, e + 0.12 + 1e-9, 0.005)
    prof = np.mean([_bilinear(F, grid, c + o * t + s[:, None] * d) for o in (-0.2, -0.1, 0.0, 0.1, 0.2)], axis=0)
    fin = (s >= e - 0.10) & (s <= e - 0.03)
    fout = (s >= e + 0.03) & (s <= e + 0.10)
    a, b = prof[fin].mean(axis=0), prof[fout].mean(axis=0)
    dv = a - b
    nn = float(dv @ dv)
    if nn < 25.0:  # transition weaker than ~5 feature units
        return e
    q = (prof - b) @ dv / nn  # 1 inside, 0 outside
    win = np.where(np.abs(s - e) <= max_shift)[0]
    best = None
    for k in win[:-1]:
        if q[k] >= 0.5 > q[k + 1]:
            z = s[k] + (q[k] - 0.5) / (q[k] - q[k + 1]) * (s[k + 1] - s[k])
            if best is None or abs(z - e) < abs(best - e):
                best = z
    return float(best) if best is not None else e


def _reject_all(stations, code, reason, **kw) -> FrameResult:
    return FrameResult([CrossSection(x, "rejected", code, reason) for x in stations], code, reason, **kw)


@dataclass
class PitchCheck:
    rho_per_m: float  # observed relative width change rate (dw/dx)/w over the frame window
    sigma_rho_per_m: float
    j_rho_per_deg: float  # d rho / d pitch
    innovation_z: float  # |rho| / its predicted sigma (pitch prior + real taper prior + noise)
    delta_deg: float  # posterior pitch correction
    sigma_post_deg: float


def pitch_check(
    L: np.ndarray,
    R: np.ndarray,
    K: np.ndarray,
    dist: np.ndarray,
    pose: CameraPose,
    sigma_prior_deg: float,
    cfg: SectionConfig,
) -> PitchCheck | None:
    """Edge-parallelism test and pitch refinement.

    With the road heading theta relative to the vehicle and a pitch-like scale error k (y' = y (1 + k x)), the
    edge slopes are s_l = theta + k y_l and s_r = theta + k y_r, so only rho = (s_l - s_r) / (y_l - y_r) =
    (dw/dx) / w is observable; the heading cancels. rho also contains any real change of width (taper), so the
    pitch correction is a Bayesian fusion: prior delta ~ N(0, sigma_prior) (mount + IMU), measurement
    rho = J delta + rho_real + noise with rho_real ~ N(0, taper_sigma). A rho far outside its predicted spread
    (innovation_z > max) means a grade change, a real taper or a gross pitch error: the frame is rejected."""
    if len(L) < 20 or len(R) < 20:
        return None
    xo, xi = max(L[:, 0].min(), R[:, 0].min()), min(L[:, 0].max(), R[:, 0].max())
    if xi - xo < 3.0:
        return None
    L = L[(L[:, 0] >= xo) & (L[:, 0] <= xi)]
    R = R[(R[:, 0] >= xo) & (R[:, 0] <= xi)]
    if len(L) < 20 or len(R) < 20:
        return None
    from .ipm import ground_to_pixel, pixel_to_ground

    pl, okl = ground_to_pixel(L, K, dist, pose)
    pr, okr = ground_to_pixel(R, K, dist, pose)
    if not (okl.all() and okr.all()):
        return None
    xm = (xo + xi) / 2

    def rho(delta: float):
        p2 = pose.replace(pitch_deg=pose.pitch_deg + delta)
        fits = []
        for px in (pl, pr):
            g = pixel_to_ground(px, K, dist, p2)
            g = g[np.isfinite(g).all(axis=1)]
            if len(g) < 20:
                return None
            coef, sigma, inl = robust_poly(g[:, 0], g[:, 1], 1)
            xs = g[inl, 0]
            se = sigma / max(np.sqrt(np.sum((xs - xs.mean()) ** 2)), 1e-6)
            fits.append((coef, se))
        (cl_, sel), (cr_, ser) = fits
        w = float(np.polyval(cl_, xm) - np.polyval(cr_, xm))
        if w < cfg.min_lever_m:
            return None
        return (cl_[0] - cr_[0]) / w, float(np.hypot(sel, ser) / w)

    r0 = rho(0.0)
    rp, rm = rho(0.1), rho(-0.1)
    if r0 is None or rp is None or rm is None:
        return None
    J = (rp[0] - rm[0]) / 0.2
    obs, s_obs = r0
    s_meas2 = cfg.taper_sigma_per_m**2 + s_obs**2
    z = abs(obs) / np.sqrt(J * J * sigma_prior_deg**2 + s_meas2)
    info = 1 / sigma_prior_deg**2 + J * J / s_meas2
    delta = -(J * obs / s_meas2) / info  # correction that removes the pitch-explained part of rho
    return PitchCheck(float(obs), float(s_obs), float(J), float(z), float(delta), float(np.sqrt(1 / info)))


def survey_pitch_bias(
    deltas: list[float], min_frames: int = 10, max_abs_deg: float = 1.0
) -> tuple[float, float, int] | None:
    """Static (mount calibration) pitch bias for a whole survey: the median of the per-frame parallel-edge pitch
    corrections (shorth = mean of the shortest half). Robust to frames on real tapers / junctions as long as they
    are a minority; per-frame dynamic
    attitude errors average out. Returns (bias_deg, sigma_deg, n), or None with too few frames or an implausible
    bias (|bias| > max_abs_deg: the mount calibration itself is wrong or the survey is not on flat roads - recalibrate
    rather than correct)."""
    d = np.asarray([x for x in deltas if np.isfinite(x)], float)
    if len(d) < min_frames:
        return None
    d = np.sort(d)
    h = int(np.ceil(len(d) / 2))
    k = int(np.argmin(d[h - 1 :] - d[: len(d) - h + 1]))
    loc = float(np.mean(d[k : k + h]))  # shorth: mean of the shortest half (robust to a taper cluster)
    sd = 1.4826 * float(np.median(np.abs(d - loc))) * 1.2533 / np.sqrt(len(d))
    if abs(loc) > max_abs_deg:
        return None
    return loc, max(sd, 0.02), int(len(d))


def measure_frame(
    img: np.ndarray,
    K: np.ndarray,
    dist: np.ndarray,
    pose: CameraPose,
    sig: PoseSigmas = PoseSigmas(),
    *,
    grid: BevGrid = BevGrid(),
    seg_cfg: SegConfig = SegConfig(),
    cfg: SectionConfig = SectionConfig(),
    occluder_boxes: list[tuple[float, float, float, float]] = (),
    mask_override: np.ndarray | None = None,
    refine_pitch: bool = False,
) -> FrameResult:
    """Measure one frame: edge-parallelism test (pitch_check, rejects implausible divergence) and, if
    ``refine_pitch`` (off by default: a single frame cannot tell a real taper from a pitch error, so per-frame
    refinement biases tapers), a re-measurement with the Bayesian pitch refinement. The survey pipeline instead
    removes a static pitch bias estimated over all frames (survey_pitch_bias). Metrics record rho, z and the correction."""
    kw = dict(grid=grid, seg_cfg=seg_cfg, cfg=cfg, occluder_boxes=occluder_boxes, mask_override=mask_override)
    r0 = _measure_core(img, K, dist, pose, sig, **kw)
    r0.pose_used = pose
    pts = r0.metrics.pop("_boundary_points", None)
    if pts is None or r0.code == "boundary_discontinuity":
        return r0
    sp = float(np.hypot(sig.sigma_pitch_static_deg, sig.sigma_pitch_dynamic_deg))
    pc = pitch_check(pts[0], pts[1], K, dist, pose, max(sp, 0.05), cfg)
    if pc is None:
        r0.metrics["pitch_check"] = "not_possible (edges not seen over >= 3 m on both sides)"
        return r0
    m = {
        "relative_width_rate_per_m": round(pc.rho_per_m, 5),
        "pitch_check_z": round(pc.innovation_z, 2),
        "pitch_check_delta_deg": round(pc.delta_deg, 4),
        "pitch_check_sigma_post_deg": round(pc.sigma_post_deg, 4),
    }
    if pc.innovation_z > cfg.max_pitch_check_z:
        out = _reject_all(
            [c.station_x_m for c in r0.sections],
            "geometry_inconsistent",
            f"edges diverge at {pc.rho_per_m * 100:.2f} %/m (z = {pc.innovation_z:.1f}): change of road grade, "
            "uncorrected pitch error or a real taper beyond the flat-road model",
            bev=r0.bev,
            seg=r0.seg,
            metrics=r0.metrics | m,
        )
        out.pose_used = pose
        return out
    if not refine_pitch:
        r0.metrics |= m
        return r0
    p2 = pose.replace(pitch_deg=pose.pitch_deg + pc.delta_deg)
    s2 = PoseSigmas(
        sigma_px=sig.sigma_px,
        sigma_height_m=sig.sigma_height_m,
        sigma_pitch_static_deg=pc.sigma_post_deg,
        sigma_roll_static_deg=sig.sigma_roll_static_deg,
        sigma_yaw_deg=sig.sigma_yaw_deg,
        sigma_pitch_dynamic_deg=0.0,
        sigma_roll_dynamic_deg=sig.sigma_roll_dynamic_deg,
    )
    r1 = _measure_core(img, K, dist, p2, s2, **kw)
    r1.metrics.pop("_boundary_points", None)
    r1.pose_used = p2
    r1.refined = True
    r1.metrics |= m | {
        "pitch_refinement_deg": round(pc.delta_deg, 4),
        "pitch_sigma_prior_deg": round(sp, 4),
        "pitch_sigma_posterior_deg": round(pc.sigma_post_deg, 4),
    }
    return r1


def _measure_core(
    img: np.ndarray,
    K: np.ndarray,
    dist: np.ndarray,
    pose: CameraPose,
    sig: PoseSigmas,
    *,
    grid: BevGrid,
    seg_cfg: SegConfig,
    cfg: SectionConfig,
    occluder_boxes,
    mask_override,
) -> FrameResult:
    stations = [x for x in cfg.stations_m if grid.x_min_m < x < grid.x_max_m]
    bev = make_bev(img, K, dist, pose, grid)
    seg = segment_road(bev, seg_cfg)
    if mask_override is not None:
        seg.mask = mask_override & bev.valid
    if seg.code is not None:
        return _reject_all(stations, seg.code, seg.reason, bev=bev, seg=seg, metrics=_seg_metrics(seg))
    res = grid.res_m
    p = max(1, int(round(cfg.persistence_m / res)))
    j0 = int(round(float(grid.col_of_y(0.0))))
    xs_all = grid.x_of_row(np.arange(grid.rows))
    L, R, cl, cr = [], [], 0, 0
    for i in range(grid.rows):
        if not (bev.valid[i, j0] and seg.mask[i, j0]):
            continue
        jl, cen_l = _scan(seg.mask[i], bev.valid[i], j0, -1, p)
        jr, cen_r = _scan(seg.mask[i], bev.valid[i], j0, +1, p)
        cl += cen_l
        cr += cen_r
        if jl is not None:
            L.append((xs_all[i], float(grid.y_of_col(jl)) + res / 2))
        if jr is not None:
            R.append((xs_all[i], float(grid.y_of_col(jr)) - res / 2))
    L, R = np.array(L).reshape(-1, 2), np.array(R).reshape(-1, 2)
    fl = _side_fit(L[:, 0], L[:, 1], cfg) if len(L) else None
    fr = _side_fit(R[:, 0], R[:, 1], cfg) if len(R) else None
    met = _seg_metrics(seg) | {"rows_left": len(L), "rows_right": len(R), "censored_left": cl, "censored_right": cr}
    met["_boundary_points"] = (L, R)
    if fl is None or fr is None:
        side = "left" if fl is None else "right"
        cens = cl if fl is None else cr
        code = "edge_out_of_view" if cens > 0 else "no_boundary"
        return _reject_all(
            stations, code, f"{side} road edge not found in enough BEV rows ({code})", bev=bev, seg=seg, metrics=met
        )
    met |= {
        "boundary_inlier_left": round(fl["inlier_fraction"], 3),
        "boundary_inlier_right": round(fr["inlier_fraction"], 3),
        "boundary_step_left_m": round(fl["max_step_m"], 3),
        "boundary_step_right_m": round(fr["max_step_m"], 3),
    }
    broken = [
        side
        for side, f in (("left", fl), ("right", fr))
        if f["inlier_fraction"] < cfg.min_boundary_inlier_fraction or f["max_step_m"] > cfg.max_boundary_step_m
    ]
    if broken:
        return _reject_all(
            stations,
            "boundary_discontinuity",
            f"{' and '.join(broken)} boundary has steps or kinks (vehicle/object on the road, junction, driveway "
            "or occlusion): not a continuous carriageway edge",
            bev=bev,
            seg=seg,
            metrics=met,
        )
    yl = lambda x: np.polyval(fl["coef"], x)  # noqa: E731
    yr = lambda x: np.polyval(fr["coef"], x)  # noqa: E731
    dyl = np.polyder(fl["coef"])
    dyr = np.polyder(fr["coef"])
    # ---- per-side boundary contrast (outside band vs road model)
    contrast = {}
    for side, f, sgn in (("left", yl, +1), ("right", yr, -1)):
        xr = xs_all[
            (xs_all >= (fl if side == "left" else fr)["x_lo"]) & (xs_all <= (fl if side == "left" else fr)["x_hi"])
        ]
        vals = []
        for x in xr[:: max(1, len(xr) // 60)]:
            i = int(round(float(grid.row_of_x(x))))
            ys = f(x) + sgn * np.arange(0.15, 0.6, res)
            js = np.rint(grid.col_of_y(ys)).astype(int)
            ok = (js >= 0) & (js < grid.cols)
            js = js[ok]
            v = bev.valid[i, js]
            vals += list(np.sqrt(seg.d2[i, js[v]]))
        contrast[side] = float(np.median(vals) / np.sqrt(seg_cfg.d2_threshold)) if len(vals) >= 30 else None
    met |= {"contrast_left": contrast["left"], "contrast_right": contrast["right"]}
    weak = [s for s, c in contrast.items() if c is not None and c < cfg.min_side_contrast]
    if weak:
        return _reject_all(
            stations,
            "poor_segmentation",
            f"weak boundary contrast on the {' and '.join(weak)} side (road and outside look alike)",
            bev=bev,
            seg=seg,
            metrics=met,
        )
    # ---- edge lines (carriageway edge vs paved shoulder)
    lines = {}
    for side, f, fit, sgn in (("left", yl, fl, +1), ("right", yr, fr, -1)):
        rows_x = xs_all[(xs_all >= fit["x_lo"]) & (xs_all <= fit["x_hi"])]
        found = []
        for x in rows_x:
            i = int(round(float(grid.row_of_x(x))))
            e = float(f(x))
            lo, hi = (e - cfg.edge_line_band_m, e + 0.1) if sgn > 0 else (e - 0.1, e + cfg.edge_line_band_m)
            ys = grid.y_of_col(np.arange(grid.cols))
            sel = (ys >= lo) & (ys <= hi) & seg.marking[i] & (np.abs(ys) >= 1.0)
            if sel.any():
                found.append((x, float(ys[sel].max() + res / 2) if sgn > 0 else float(ys[sel].min() - res / 2)))
        if len(rows_x) and len(found) >= cfg.edge_line_min_fraction * len(rows_x):
            F = np.array(found)
            fit_m = _side_fit(F[:, 0], F[:, 1], cfg)
            if fit_m is not None:
                lines[side] = fit_m
    met |= {"edge_line_left": "left" in lines, "edge_line_right": "right" in lines}
    # ---- occluded cells (from detector boxes, e.g. vehicles)
    occ = np.zeros_like(bev.valid)
    for u0, v0, u1, v1 in occluder_boxes:
        occ |= (bev.map_u >= u0) & (bev.map_u <= u1) & (bev.map_v >= v0) & (bev.map_v <= v1)
    out: list[CrossSection] = []
    step = res / 2
    s = np.arange(0, cfg.max_scan_m, step)
    pp = max(1, int(round(cfg.persistence_m / step)))
    pre = []  # stations that passed the per-station checks
    for x in stations:
        cs = CrossSection(x, "rejected")
        out.append(cs)
        if not (
            fl["x_lo"] - cfg.max_extrapolation_m <= x <= fl["x_hi"] + cfg.max_extrapolation_m
            and fr["x_lo"] - cfg.max_extrapolation_m <= x <= fr["x_hi"] + cfg.max_extrapolation_m
        ):
            cs.code, cs.reason = "edge_out_of_view", "station outside the rows where both edges were seen"
            continue
        c = np.array([x, (yl(x) + yr(x)) / 2])
        slope = (np.polyval(dyl, x) + np.polyval(dyr, x)) / 2
        a = np.arctan(slope)
        nrm = np.array([-np.sin(a), np.cos(a)])  # left-pointing unit normal to the road axis
        cs.centre_xy, cs.normal = (float(c[0]), float(c[1])), (float(nrm[0]), float(nrm[1]))
        st = {"cs": cs, "c": c, "nrm": nrm}
        bad = None
        for side, sgn in (("left", +1), ("right", -1)):
            m, v, r, q, inside = _sample_along(seg.mask, bev.valid, grid, c, sgn * nrm, s)
            if not (v[0] and m[0]):
                bad = ("centre_not_road", "road centre at this station is not road surface (occlusion?)")
                break
            k, cen = _scan(m, v, 0, +1, pp)
            if cen or k is None:
                bad = ("edge_out_of_view", f"{side} edge leaves the camera's ground footprint")
                break
            e = float(s[k] + step / 2)
            if seg.feat is not None:
                e = refine_edge(seg.feat, grid, c, sgn * nrm, e)
            ks = min(len(s) - 1, k + pp)
            ins = inside[: ks + 1]
            if occ[r[: ks + 1][ins], q[: ks + 1][ins]].any():
                cs.occluded = True
                bad = ("occluded_by_object", f"{side} cross-section passes behind a detected object")
                break
            fitted = float((yl(x) - c[1]) if sgn > 0 else (c[1] - yr(x))) * np.cos(a)
            fs = (fl if sgn > 0 else fr)["sigma"]
            if abs(e - fitted) > max(cfg.irregular_tol_m, 3 * fs):
                cs.occluded = True
                bad = (
                    "edge_irregular_or_occluded",
                    f"{side} edge {e:.2f} m deviates {e - fitted:+.2f} m from the fitted boundary",
                )
                break
            st[side] = {"raw": e, "fit": fitted}
            if side in lines:
                lm = float(np.polyval(lines[side]["coef"], x))
                el = float((lm - c[1]) if sgn > 0 else (c[1] - lm)) * np.cos(a)
                if 0 < el <= fitted + 0.05:
                    er = refine_edge(seg.feat, grid, c, sgn * nrm, el) if seg.feat is not None else el
                    st[side] |= {"mark_fit": el, "mark_raw": er}
        if bad:
            cs.code, cs.reason = bad
            continue
        pre.append(st)
    # Edges = robust boundary fit (many BEV rows) + sub-cell offset = median(refined station sample - fit).
    # Per-station raw samples are noisy (texture); the fit averages them, the offset removes threshold bias.
    off, off_sd = {}, {}
    for side in ("left", "right"):
        for kind, (rk, fk) in (("surf", ("raw", "fit")), ("mark", ("mark_raw", "mark_fit"))):
            d = np.array([p[side][rk] - p[side][fk] for p in pre if fk in p[side]])
            if len(d):
                med = float(np.clip(np.median(d), -0.1, 0.1))
                off[(side, kind)] = med
                off_sd[(side, kind)] = (
                    1.4826 * float(np.median(np.abs(d - med))) / np.sqrt(len(d)) if len(d) > 2 else 0.05
                )
    floor = res / np.sqrt(12)
    for p in pre:
        cs, c, nrm = p["cs"], p["c"], p["nrm"]
        x = cs.station_x_m
        cw, src, sh, sd = {}, {}, {}, {}
        surf = 0.0
        for side in ("left", "right"):
            f = fl if side == "left" else fr
            ns = max(1.0, f["n"] / 10)  # neighbouring rows are correlated: ~10 rows per independent sample
            e = p[side]["fit"] + off[(side, "surf")]
            es = float(np.hypot(f["sigma"] / np.sqrt(ns), off_sd[(side, "surf")]))
            surf += e
            if "mark_fit" in p[side] and (side, "mark") in off:
                el = p[side]["mark_fit"] + off[(side, "mark")]
                ms = float(
                    np.hypot(lines[side]["sigma"] / np.sqrt(max(1.0, lines[side]["n"] / 10)), off_sd[(side, "mark")])
                )
                shoulder = e - el
                if shoulder >= cfg.shoulder_min_m:
                    cw[side], sd[side], src[side], sh[side] = el, ms, "edge_marking", shoulder
                else:
                    cw[side], sd[side], src[side], sh[side] = e, es, "edge_marking", 0.0
                continue
            cw[side], sd[side], src[side], sh[side] = e, es, "surface_boundary", None
        if any(src[sd_] == "edge_marking" and (sh[sd_] or 0) > 0 for sd_ in src) and "surface_boundary" in src.values():
            cs.code, cs.reason = (
                "shoulder_ambiguous",
                "paved shoulder beyond an edge line on one side, no edge line on the other: that side may include a "
                "paved shoulder",
            )
            continue
        width = cw["left"] + cw["right"]
        pl = c + cw["left"] * nrm
        pr = c - cw["right"] * nrm
        comp = width_uncertainty(pl, pr, nrm, K, dist, pose, sig)
        if comp is None:
            cs.code, cs.reason = "projection_failed", "edge points could not be re-projected"
            continue
        seg_sigma = float(np.hypot(max(sd["left"], floor), max(sd["right"], floor)))
        comps = {
            "edge_px": round(comp["edge_px"], 4),
            "segmentation": round(seg_sigma, 4),
            "mount_static": round(comp["mount_static"], 4),
            "attitude_dynamic": round(comp["attitude_dynamic"], 4),
        }
        total = float(np.sqrt(sum(v * v for v in comps.values())))
        cs.sigma_components, cs.sigma_m = comps, round(total, 4)
        if total > cfg.max_sigma_m:
            cs.code, cs.reason = "uncertainty_too_high", f"width sigma {total:.2f} m > {cfg.max_sigma_m} m"
            continue
        both_lines = "left" in lines and "right" in lines
        has_sh = any(v is not None and v > 0 for v in sh.values())
        cs.shoulder_status = (
            "paved_shoulder_detected" if has_sh else ("no_paved_shoulder" if both_lines else "not_determined")
        )
        if has_sh:
            cs.shoulder_left_m = round(sh["left"], 3) if sh["left"] is not None else None
            cs.shoulder_right_m = round(sh["right"], 3) if sh["right"] is not None else None
        cs.edge_source_left, cs.edge_source_right = src["left"], src["right"]
        cs.width_m, cs.surface_width_m = round(width, 4), round(max(surf, width), 4)
        cq = [v for v in contrast.values() if v is not None]
        seg_q = float(np.clip((seg.seed_inlier_fraction - 0.75) / 0.2, 0.2, 1.0)) * (
            float(np.clip((min(cq) - cfg.min_side_contrast) / 1.0, 0.2, 1.0)) if cq else 0.5
        )
        cs.confidence = round(seg_q * float(np.clip(1 - total / cfg.max_sigma_m, 0, 1)), 3)
        cs.status = "ok"
        del x
    met["valid_sections"] = sum(c.status == "ok" for c in out)
    return FrameResult(out, None, None, met, bev, seg)


def _seg_metrics(seg: Segmentation) -> dict:
    return {
        "seed_valid_fraction": round(seg.seed_valid_fraction, 4),
        "seed_inlier_fraction": round(seg.seed_inlier_fraction, 4),
    }
