"""Timestamp synchronisation.

Video: estimate ``t_mono = t0 + (1 + d) * pts`` from encoded-frame PTS and camera-HAL anchors.
------------------------------------------------------------------------------------------------
The encoder keeps a subset of camera frames, so each encoded frame should coincide (within exposure jitter)
with one anchor. For each candidate offset (first frame = anchor k) we score how well *all* predicted frame
times land on anchors. With perfectly regular frame intervals every whole-frame shift fits equally well –
the offset is then **ambiguous**, and we say so: the chosen offset is the one nearest the prior (first anchor
at/after the recording-start event) and the uncertainty covers every indistinguishable shift. Irregular gaps
(dropped frames) present in both sequences make the match unique (``anchor_verified``).

Drift ``d`` (ppm) is fitted with the Theil–Sen estimator on matched pairs (robust to mismatches).

GNSS clock: fit UTC (from fixes) vs monotonic time the same way, giving offset + drift between clocks.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import stats

NS = 1_000_000_000
THEIL_SEN_MAX_POINTS = 1000  # ~1M pairwise slopes, tens of MB; more points add memory, not accuracy


@dataclass
class VideoSync:
    status: str
    t0_ns: int | None
    drift_ppm: float | None
    drift_ppm_uncertainty: float | None
    uncertainty_ns: int | None
    residual_p95_ns: int | None
    matched_frames: int
    indistinguishable_offsets: int
    method: str
    notes: list[str] = field(default_factory=list)

    def frame_times(self, pts_ns: np.ndarray) -> np.ndarray | None:
        if self.t0_ns is None:
            return None
        d = (self.drift_ppm or 0.0) * 1e-6
        return (self.t0_ns + np.round(pts_ns * (1.0 + d))).astype(np.int64)


def _nearest_residuals(pred: np.ndarray, anchors: np.ndarray) -> np.ndarray:
    """|pred - nearest anchor| for each prediction (anchors sorted)."""
    idx = np.searchsorted(anchors, pred)
    lo = np.clip(idx - 1, 0, len(anchors) - 1)
    hi = np.clip(idx, 0, len(anchors) - 1)
    return np.minimum(np.abs(pred - anchors[lo]), np.abs(anchors[hi] - pred))


def estimate_video_sync(
    pts_ns: np.ndarray,
    anchors_ns: np.ndarray | None,
    start_event_ns: int | None,
    manifest_t0_ns: int | None,
    manifest_uncertainty_ns: int | None,
    nominal_fps: float,
    *,
    search_window_s: float = 2.0,
    max_scoring_frames: int = 3000,
) -> VideoSync:
    interval = NS / nominal_fps
    notes: list[str] = []
    n = len(pts_ns)
    if anchors_ns is not None and len(anchors_ns) >= 10 and n >= 10:
        anchors = np.sort(anchors_ns.astype(np.int64))
        prior = start_event_ns if start_event_ns is not None else manifest_t0_ns
        if prior is None:
            prior = int(anchors[0])
        # candidate window: the manifest's stated bound if given (prior information), else search_window_s
        win = int(max(manifest_uncertainty_ns, 2 * interval)) if manifest_uncertainty_ns else int(search_window_s * NS)
        lo = np.searchsorted(anchors, prior - win)
        hi = np.searchsorted(anchors, prior + win, side="right")
        cands = anchors[lo:hi]
        if len(cands) == 0:
            notes.append("no camera anchors within the search window around the recording start")
        else:
            # score on an evenly spread subset of frames (bounded cost for long videos)
            sel = np.linspace(0, n - 1, min(n, max_scoring_frames)).astype(np.int64)
            # always score the frames bordering PTS gaps: they are what discriminates whole-frame offsets
            d = np.diff(pts_ns)
            g = np.flatnonzero(d > 1.5 * np.median(d))
            sel = np.unique(np.concatenate([sel, g, g + 1, np.clip(g - 1, 0, None), np.clip(g + 2, None, n - 1)]))
            sub = pts_ns[sel]
            half = interval / 2
            # Score = number of frames predicted into an anchor gap (> half an interval from any anchor).
            # Anchors are a superset of encoded frames, so only camera-level gaps discriminate offsets.
            misses = np.empty(len(cands), dtype=np.int64)
            for i, a in enumerate(cands):
                misses[i] = int(np.count_nonzero(_nearest_residuals(sub + (a - pts_ns[0]), anchors) > half))
            best = int(misses.min())
            # ties: exact when the best offset explains every frame; small slack only if the best already misses some
            tol = 0 if best == 0 else max(1, int(np.ceil(0.05 * best)))
            equal = np.flatnonzero(misses <= best + tol)
            # among equally good offsets choose the one closest to (and preferably after) the prior
            first_after = [j for j in equal if cands[j] >= prior]
            chosen = first_after[0] if first_after else equal[np.argmin(np.abs(cands[equal] - prior))]
            t0 = int(cands[chosen] - pts_ns[0])
            # refine with all frames: match -> Theil-Sen fit -> re-match with the drift model -> refit
            slope = 1.0
            drift = drift_unc = None
            resid = np.array([], dtype=np.float64)
            m = 0
            for _ in range(2):
                pred = t0 + slope * pts_ns.astype(np.float64)
                idx = np.searchsorted(anchors, pred)
                lo_i = np.clip(idx - 1, 0, len(anchors) - 1)
                hi_i = np.clip(idx, 0, len(anchors) - 1)
                near = np.where(
                    np.abs(pred - anchors[lo_i]) <= np.abs(anchors[hi_i] - pred), anchors[lo_i], anchors[hi_i]
                )
                ok = np.abs(near - pred) <= half
                m = int(ok.sum())
                if m < 10:
                    resid = np.abs(near[ok] - pred[ok])
                    notes.append("too few matched frames for drift estimation")
                    break
                x = pts_ns[ok].astype(np.float64)
                y = (near[ok] - t0).astype(np.float64)
                step = -(-m // THEIL_SEN_MAX_POINTS)  # theilslopes memory is O(n^2): cap points
                res = stats.theilslopes(y[::step], x[::step], alpha=0.95)
                slope = float(res.slope)
                drift = (slope - 1.0) * 1e6
                drift_unc = float(max(abs(res.high_slope - slope), abs(slope - res.low_slope)) * 1e6)
                t0 = int(round(t0 + float(np.median(y - slope * x))))
                resid = np.abs(near[ok] - (t0 + slope * x))
            p95 = int(np.percentile(resid, 95)) if len(resid) else int(interval)
            span = int(np.max(np.abs(cands[equal] - cands[chosen]))) if len(equal) > 1 else 0
            unc = max(p95, 1_000_000) + span + int(half if len(equal) > 1 else 0)  # >= 1 ms floor
            status = "anchor_verified" if len(equal) == 1 else "anchor_ambiguous"
            if status == "anchor_ambiguous":
                notes.append(
                    f"{len(equal)} whole-frame offsets fit equally well (regular frame intervals); "
                    f"offset chosen nearest the recording-start prior; uncertainty spans {span / 1e6:.1f} ms"
                )
            if m < 0.8 * n:
                notes.append(f"only {m}/{n} encoded frames matched an anchor within half a frame interval")
                unc = max(unc, int(interval))
            return VideoSync(
                status, t0, drift, drift_unc, unc, p95, m, len(equal), "camera_anchor_matching_theil_sen", notes
            )
    # fallback: recording event / manifest
    if manifest_t0_ns is not None and manifest_uncertainty_ns is not None:
        notes.append("camera anchors unusable: using manifest pts_mapping")
        return VideoSync(
            "event_only", manifest_t0_ns, None, None, manifest_uncertainty_ns, None, 0, 0, "manifest_pts_mapping", notes
        )
    if start_event_ns is not None:
        notes.append("no anchors or manifest mapping: start event used with a 1 s bound")
        return VideoSync("event_only", start_event_ns, None, None, NS, None, 0, 0, "recording_start_event", notes)
    notes.append("no timing information: per-frame monotonic times unavailable")
    return VideoSync("unknown", None, None, None, None, None, 0, 0, "none", notes)


@dataclass
class ClockFit:
    status: str
    ref_mono_ns: int | None
    offset_ns: int | None
    drift_ppm: float | None
    drift_ppm_uncertainty: float | None
    residual_p95_ns: int | None
    used: int
    notes: list[str] = field(default_factory=list)


def estimate_gnss_clock(t_mono_ns: np.ndarray, utc_ms: np.ndarray, min_fixes: int = 10) -> ClockFit:
    """Robust fit of GNSS UTC against monotonic time (offset + drift between the two clocks)."""
    if len(t_mono_ns) < min_fixes:
        return ClockFit(
            "insufficient_data", None, None, None, None, None, len(t_mono_ns), [f"fewer than {min_fixes} fixes"]
        )
    ref = int(t_mono_ns[0])
    x = (t_mono_ns - ref).astype(np.float64)
    y = utc_ms.astype(np.float64) * 1e6
    if np.ptp(x) < 5 * NS:
        return ClockFit("insufficient_data", ref, None, None, None, None, len(x), ["span < 5 s: drift not observable"])
    step = -(-len(x) // THEIL_SEN_MAX_POINTS)
    res = stats.theilslopes(y[::step], x[::step], alpha=0.95)
    slope = float(res.slope)
    off = float(np.median(y - slope * x))
    resid = np.abs(y - (off + slope * x))
    return ClockFit(
        "estimated",
        ref,
        int(round(off)),
        (slope - 1.0) * 1e6,
        float(max(abs(res.high_slope - slope), abs(slope - res.low_slope)) * 1e6),
        int(np.percentile(resid, 95)),
        len(x),
        ["GNSS utc_time_ms has 1 ms resolution; drift below ~1 ppm over short surveys is not resolvable"],
    )
