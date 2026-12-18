"""SYNTHETIC GNSS track simulator with known ground truth, for tests and length-error evaluation only.

Error model per axis: time-correlated first-order Gauss-Markov component (tau, sigma_gm) + white noise
(sigma_w); reported h_acc = 1.515 x sqrt(sigma_gm^2 + sigma_w^2) (68 % radius). Doppler speed/bearing
with small white noise. Outliers and dropouts can be injected. Nothing here represents a real receiver;
real errors (multipath bias, urban canyons) can be larger and less well-behaved.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from shapely.geometry import LineString

NS = 1_000_000_000


@dataclass
class SimTrack:
    t_ns: np.ndarray
    e: np.ndarray
    n: np.ndarray
    h_acc: np.ndarray
    speed: np.ndarray
    bearing: np.ndarray
    true_e: np.ndarray
    true_n: np.ndarray
    true_s: np.ndarray  # true distance along the path at each fix
    true_length_m: float


def straight(length_m: float, heading_deg: float = 30.0) -> LineString:
    h = np.radians(heading_deg)
    return LineString([(0, 0), (length_m * np.sin(h), length_m * np.cos(h))])


def arc(radius_m: float, angle_deg: float, n: int = 2000) -> LineString:
    a = np.radians(np.linspace(0, angle_deg, n))
    return LineString(np.column_stack([radius_m * np.sin(a), radius_m * (1 - np.cos(a))]))


def s_curve(radius_m: float, angle_deg: float) -> LineString:
    a = arc(radius_m, angle_deg, 1500)
    c = np.asarray(a.coords)
    end = c[-1]
    d = c[-1] - c[-2]
    h = np.arctan2(d[0], d[1])
    b = np.radians(np.linspace(0, angle_deg, 1500))
    # mirrored arc continuing from the end
    local = np.column_stack([radius_m * np.sin(b), -radius_m * (1 - np.cos(b))])
    rot = np.array([[np.cos(np.pi / 2 - h), -np.sin(np.pi / 2 - h)], [np.sin(np.pi / 2 - h), np.cos(np.pi / 2 - h)]])
    second = local @ rot.T + end
    return LineString(np.vstack([c, second[1:]]))


def simulate(
    path: LineString,
    *,
    speed_mps: float = 10.0,
    rate_hz: float = 1.0,
    sigma_gm_m: float = 1.5,
    tau_s: float = 30.0,
    sigma_w_m: float = 1.0,
    stop_start_s: float = 0.0,
    stop_end_s: float = 0.0,
    stops_mid: tuple[tuple[float, float], ...] = (),
    dropouts: tuple[tuple[float, float], ...] = (),
    outliers: int = 0,
    outlier_m: float = 80.0,
    seed: int = 0,
) -> SimTrack:
    """stops_mid: (distance_m, duration_s) stops along the path. Times include start/end stationary periods."""
    rng = np.random.default_rng(seed)
    L = path.length
    dt = 1.0 / rate_hz
    # build time -> distance with stops
    events = sorted(stops_mid)
    t_list, s_list = [], []
    t, s = 0.0, 0.0
    while t < stop_start_s:
        t_list.append(t)
        s_list.append(0.0)
        t += dt
    pending = list(events)
    while s < L:
        if pending and s >= pending[0][0]:
            end = t + pending[0][1]
            while t < end:
                t_list.append(t)
                s_list.append(s)
                t += dt
            pending.pop(0)
            continue
        t_list.append(t)
        s_list.append(s)
        s = min(L, s + speed_mps * dt)
        t += dt
    end = t + stop_end_s
    while t <= end:
        t_list.append(t)
        s_list.append(L)
        t += dt
    ts = np.array(t_list)
    ss = np.array(s_list)
    pts = np.array([path.interpolate(x).coords[0] for x in ss])
    # heading from path tangent
    ahead = np.array([path.interpolate(min(L, x + 0.5)).coords[0] for x in ss])
    behind = np.array([path.interpolate(max(0, x - 0.5)).coords[0] for x in ss])
    d = ahead - behind
    bearing = (np.degrees(np.arctan2(d[:, 0], d[:, 1])) + 360) % 360
    moving = np.concatenate([np.diff(ss) > 0, [False]]) | np.concatenate([[False], np.diff(ss) > 0])
    speed = np.where(moving, speed_mps, 0.0)
    # correlated error
    phi = np.exp(-dt / tau_s)
    gm = np.zeros((len(ts), 2))
    gm[0] = rng.normal(0, sigma_gm_m, 2)
    for k in range(1, len(ts)):
        gm[k] = phi * gm[k - 1] + rng.normal(0, sigma_gm_m * np.sqrt(1 - phi**2), 2)
    err = gm + rng.normal(0, sigma_w_m, (len(ts), 2))
    e = pts[:, 0] + err[:, 0]
    n = pts[:, 1] + err[:, 1]
    keep = np.ones(len(ts), dtype=bool)
    for a, b in dropouts:
        keep &= ~((ts >= a) & (ts < b))
    if outliers:
        cand = np.flatnonzero(keep)[5:-5]
        for i in rng.choice(cand, outliers, replace=False):
            ang = rng.uniform(0, 2 * np.pi)
            e[i] += outlier_m * np.sin(ang)
            n[i] += outlier_m * np.cos(ang)
    h_acc = np.full(len(ts), 1.515 * np.hypot(sigma_gm_m, sigma_w_m))
    sp_noise = speed + np.where(speed > 0, rng.normal(0, 0.1, len(ts)), 0)
    br_noise = (bearing + rng.normal(0, 2.0, len(ts))) % 360
    return SimTrack(
        (ts[keep] * NS).astype(np.int64),
        e[keep],
        n[keep],
        h_acc[keep],
        np.maximum(sp_noise[keep], 0),
        np.where(speed[keep] > 0, br_noise[keep], np.nan),
        pts[keep, 0],
        pts[keep, 1],
        ss[keep],
        float(L),
    )
