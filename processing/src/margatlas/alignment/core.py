"""Alignment core on in-memory arrays (used by the package pipeline and the synthetic evaluation)."""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from .chainage import Path, Segment, build_path, segment_parts
from .geo import GEOD, Projector, geodesic_length, planar_length, utm_epsg_for
from .gnss import (
    H_ACC_68_TO_SIGMA,
    RawGnss,
    imu_stationary_at,
    reject_spikes,
    runs_of,
    stationary_mask,
    validate_samples,
)
from .smoother import SmootherConfig, heading_deg, smooth

NS = 1_000_000_000


@dataclass(frozen=True)
class AlignParams:
    max_h_acc_m: float = 25.0
    spike_v_max_mps: float = 45.0
    stationary_speed_mps: float = 0.5
    min_stop_s: float = 2.5
    max_gap_s: float = 10.0
    segment_length_m: float = 100.0
    accel_psd: float = 1.0
    min_heading_speed_mps: float = 1.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ImuInput:
    t_acc: np.ndarray
    acc_mag: np.ndarray
    t_gyr: np.ndarray
    gyr_mag: np.ndarray


@dataclass
class AlignResult:
    epsg: int
    status: np.ndarray  # per raw fix
    e: np.ndarray
    n: np.ndarray  # raw projected
    used: np.ndarray  # fixes that entered the smoother
    stationary: np.ndarray
    stops: list[dict]
    xs: np.ndarray  # smoothed state per used fix (full-length arrays with NaN for unused)
    sigma_pos: np.ndarray
    s_lon: np.ndarray
    s_lat: np.ndarray
    heading: np.ndarray
    heading_sigma: np.ndarray
    path: Path
    segments: list[Segment]
    lengths: dict
    imu_used: bool


def _true_heading(proj: Projector, e, n, ve, vn, grid_heading):
    """Convert the grid-frame velocity direction to a true (geodesic) azimuth, correcting meridian convergence."""
    ok = ~np.isnan(grid_heading)
    out = np.full(len(e), np.nan)
    if ok.any():
        sp = np.hypot(ve[ok], vn[ok])
        lo1, la1 = proj.to_wgs84(e[ok], n[ok])
        lo2, la2 = proj.to_wgs84(e[ok] + ve[ok] / sp, n[ok] + vn[ok] / sp)
        az, _, _ = GEOD.inv(lo1, la1, lo2, la2)
        out[ok] = (np.asarray(az) + 360) % 360
    return out


def align(
    g: RawGnss,
    imu: ImuInput | None,
    prm: AlignParams,
    window: tuple[int | None, int | None] = (None, None),
    epsg: int | None = None,
) -> AlignResult:
    status = validate_samples(g, prm.max_h_acc_m, window)
    ok0 = status == "ok"
    if ok0.sum() < 2:
        raise ValueError(f"fewer than 2 valid GNSS fixes ({int(ok0.sum())}); alignment impossible")
    if epsg is None:
        epsg = utm_epsg_for(float(np.median(g.lon[ok0])), float(np.median(g.lat[ok0])))
    proj = Projector(epsg)
    e, n = proj.to_local(g.lon, g.lat)
    spikes = reject_spikes(g.t, e, n, g.h_acc, ok0, prm.spike_v_max_mps)
    status[spikes] = "rejected:spike"
    # stationarity (GNSS speed + IMU)
    if imu is not None and len(imu.t_acc) >= 10:
        still_imu = imu_stationary_at(g.t, imu.t_acc, imu.acc_mag, imu.t_gyr, imu.gyr_mag)
        imu_used = True
    else:
        still_imu = np.full(len(g), -1, dtype=np.int8)
        imu_used = False
    st_raw = stationary_mask(g.speed, still_imu, prm.stationary_speed_mps)
    stationary = np.zeros(len(g), dtype=bool)
    usable = status == "ok"
    idx_u = np.flatnonzero(usable)
    stops = []
    for a, b in runs_of(st_raw[idx_u]):
        ia, ib = idx_u[a], idx_u[b]
        dur = (g.t[ib] - g.t[ia]) / NS
        if dur >= prm.min_stop_s:
            stationary[idx_u[a : b + 1]] = True
            ee, nn = e[idx_u[a : b + 1]], n[idx_u[a : b + 1]]
            stops.append(
                {
                    "start_ns": int(g.t[ia]),
                    "end_ns": int(g.t[ib]),
                    "duration_s": round(float(dur), 2),
                    "fixes": int(b - a + 1),
                    "raw_drift_radius_m": round(float(np.max(np.hypot(ee - ee.mean(), nn - nn.mean()))), 2),
                    "raw_drift_path_m": round(planar_length(ee, nn), 2),
                    "imu_confirmed": bool(np.all(still_imu[idx_u[a : b + 1]] == 1)),
                }
            )
    # smoothing on usable fixes
    u = idx_u
    t_s = (g.t[u] - g.t[u[0]]) / NS
    sig = np.nan_to_num(g.h_acc[u], nan=prm.max_h_acc_m) * H_ACC_68_TO_SIGMA
    res = smooth(
        t_s,
        e[u],
        n[u],
        sig,
        g.speed[u],
        g.speed_acc[u],
        g.bearing[u],
        g.bearing_acc[u],
        stationary[u],
        SmootherConfig(accel_psd=prm.accel_psd),
    )
    status[u[res.gated]] = "rejected:gate"
    used = status == "ok"
    xs = np.full((len(g), 4), np.nan)
    sigma = np.full(len(g), np.nan)
    xs[u] = res.x
    sigma[u] = np.sqrt(0.5 * (res.P[:, 0, 0] + res.P[:, 1, 1]))  # per-axis RMS sigma (m)
    s_lon = np.full(len(g), np.nan)
    s_lat = np.full(len(g), np.nan)
    s_lon[u], s_lat[u] = proj.to_wgs84(res.x[:, 0], res.x[:, 1])
    hd_grid = np.full(len(g), np.nan)
    hs = np.full(len(g), np.nan)
    hd_grid[u], hs[u] = heading_deg(res.x, res.P, prm.min_heading_speed_mps)
    hd = _true_heading(proj, xs[:, 0], xs[:, 1], xs[:, 2], xs[:, 3], hd_grid)
    # path over smoothed positions of used fixes (gated fixes still have a smoothed state; we keep the
    # estimate but path vertices use only fixes whose own measurement was accepted)
    path = build_path(g.t, xs[:, 0], xs[:, 1], s_lon, s_lat, used, stationary, prm.max_gap_s)
    segs = segment_parts(path, xs[:, 0], xs[:, 1], sigma, proj, prm.segment_length_m)
    # lengths
    valid = status != "rejected:mock"
    lengths = {
        "raw_all_fixes_geodesic_m": geodesic_length(g.lon, g.lat),
        "raw_valid_fixes_geodesic_m": geodesic_length(g.lon[ok0], g.lat[ok0]),
        "filtered_geodesic_m": geodesic_length(g.lon[used], g.lat[used]),
        "smoothed_geodesic_m": float(path.chainage[-1]) if len(path.chainage) else 0.0,
        "smoothed_parts_geodesic_m": float(sum(p.length_m for p in path.parts)),
        "smoothed_utm_planar_m": float(sum(planar_length(xs[p.idx, 0], xs[p.idx, 1]) for p in path.parts)),
        "gap_chords_m": float(sum(gp["chord_m"] for gp in path.gaps)),
        "non_mock_fixes": int(valid.sum()),
    }
    return AlignResult(
        epsg, status, e, n, used, stationary, stops, xs, sigma, s_lon, s_lat, hd, hs, path, segs, lengths, imu_used
    )
