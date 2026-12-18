"""CRS helpers: WGS84 <-> local UTM (pyproj) and WGS84 geodesic lengths (Karney, pyproj.Geod)."""

from __future__ import annotations

import math

import numpy as np
from pyproj import CRS, Geod, Transformer

GEOD = Geod(ellps="WGS84")


def utm_epsg_for(lon_deg: float, lat_deg: float) -> int:
    """WGS84 / UTM zone EPSG code for a point (standard zones; Norway/Svalbard exceptions not applied)."""
    zone = int(math.floor((lon_deg + 180.0) / 6.0)) % 60 + 1
    return (32600 if lat_deg >= 0 else 32700) + zone


class Projector:
    def __init__(self, epsg: int):
        self.epsg = epsg
        crs = CRS.from_epsg(epsg)
        self._fwd = Transformer.from_crs(CRS.from_epsg(4326), crs, always_xy=True)
        self._inv = Transformer.from_crs(crs, CRS.from_epsg(4326), always_xy=True)

    def to_local(self, lon: np.ndarray, lat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        e, n = self._fwd.transform(np.asarray(lon, float), np.asarray(lat, float))
        return np.asarray(e), np.asarray(n)

    def to_wgs84(self, e: np.ndarray, n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        lon, lat = self._inv.transform(np.asarray(e, float), np.asarray(n, float))
        return np.asarray(lon), np.asarray(lat)


def geodesic_steps(lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """Ellipsoidal distance (m) between consecutive points."""
    if len(lon) < 2:
        return np.zeros(0)
    _, _, d = GEOD.inv(lon[:-1], lat[:-1], lon[1:], lat[1:])
    return np.asarray(d, float)


def geodesic_length(lon: np.ndarray, lat: np.ndarray) -> float:
    return float(geodesic_steps(np.asarray(lon, float), np.asarray(lat, float)).sum())


def planar_length(e: np.ndarray, n: np.ndarray) -> float:
    return float(np.hypot(np.diff(e), np.diff(n)).sum()) if len(e) > 1 else 0.0
