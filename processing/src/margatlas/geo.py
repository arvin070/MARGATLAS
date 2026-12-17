"""Small geodesy helpers (WGS84). Kept dependency-free for the validator."""

from __future__ import annotations

import math

WGS84_A_M = 6_378_137.0
WGS84_F = 1 / 298.257223563
# Mean Earth radius (IUGG) used for haversine; adequate (<0.5 %) for QC statistics only.
# Survey lengths in later modules use projected/ellipsoidal computation instead.
MEAN_EARTH_RADIUS_M = 6_371_008.8


def haversine_m(lat1_deg: float, lon1_deg: float, lat2_deg: float, lon2_deg: float) -> float:
    p1, p2 = math.radians(lat1_deg), math.radians(lat2_deg)
    dp = p2 - p1
    dl = math.radians(lon2_deg - lon1_deg)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * MEAN_EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def destination(lat_deg: float, lon_deg: float, bearing_deg: float, distance_m: float) -> tuple[float, float]:
    """Spherical forward problem; used only by the synthetic generator."""
    d = distance_m / MEAN_EARTH_RADIUS_M
    b = math.radians(bearing_deg)
    p1, l1 = math.radians(lat_deg), math.radians(lon_deg)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180
