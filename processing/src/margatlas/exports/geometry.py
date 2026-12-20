"""Geometry for the exports: WGS84 longitude/latitude everywhere (RFC 7946 / KML 2.2 order: lon, lat).

Hazard *regions* are produced only where the stored records hold a measured extent:

* narrow-road sections (M08 -> M12): chainage range and carriageway width from the supporting width samples ->
  Polygon corridor of the measured width, centred on the travelled path (the lateral edge positions are not stored,
  which the ``region_basis`` property states);
* rough-surface stretches (M11 -> M12): extent along the road from the vibration event duration x speed -> Polygon
  when a measured width overlaps the stretch, otherwise a LineString (extent measured, width not).

Every other hazard is a Point; its position uncertainty is a property (and an optional, clearly labelled
uncertainty circle), never a hazard extent.
"""

from __future__ import annotations

import math
import statistics

import numpy as np
import shapely
from pyproj import CRS, Transformer
from shapely import LineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import substring

from .collect import Item, SurveyData

DP = 8  # decimal places for degrees (~1 mm): never more precision than the data, never less than needed


def transform(fn, g):
    """Apply a pyproj ``Transformer.transform`` (always_xy) to every coordinate of a shapely geometry."""
    return shapely.transform(g, lambda a: np.column_stack(fn(a[:, 0], a[:, 1])))


def utm_epsg(lon: float, lat: float) -> int:
    zone = int((lon + 180) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


def rnd(coords):
    if isinstance(coords[0], (int, float)):
        return [round(float(coords[0]), DP), round(float(coords[1]), DP)]
    return [rnd(c) for c in coords]


class Linear:
    """Chainage -> geometry along the stored road segments (linear referencing in a local metric CRS)."""

    def __init__(self, data: SurveyData):
        self.ok = bool(data.segments)
        if not self.ok:
            return
        lon0, lat0 = data.segments[0]["coordinates"][0]
        epsg = (data.alignment or {}).get("epsg") or utm_epsg(lon0, lat0)
        crs = CRS.from_epsg(epsg)
        self.fwd = Transformer.from_crs(4326, crs, always_xy=True).transform
        self.inv = Transformer.from_crs(crs, 4326, always_xy=True).transform
        self.segs = []
        for sg in data.segments:
            if len(sg["coordinates"]) >= 2 and sg["chainage_end_m"] > sg["chainage_start_m"]:
                self.segs.append(
                    (sg["chainage_start_m"], sg["chainage_end_m"], transform(self.fwd, LineString(sg["coordinates"])))
                )
        self.ok = bool(self.segs)

    def subline_xy(self, c0: float, c1: float) -> LineString | None:
        pts: list[tuple[float, float]] = []
        for a, b, line in self.segs:
            lo, hi = max(a, c0), min(b, c1)
            if hi <= lo:
                continue
            part = substring(line, (lo - a) / (b - a), (hi - a) / (b - a), normalized=True)
            coords = list(part.coords) if part.geom_type == "LineString" else [part.coords[0]]
            if pts and math.dist(pts[-1], coords[0]) < 1e-6:
                coords = coords[1:]
            pts.extend(coords)
        return LineString(pts) if len(pts) >= 2 else None

    def to_lonlat(self, g):
        return transform(self.inv, g)


def _median_width(data: SurveyData, ids: set[str] | None, c0: float, c1: float) -> tuple[float | None, list[str]]:
    rows = [
        w
        for w in data.width
        if w.width_m is not None and (w.id in ids if ids else (w.chainage_m is not None and c0 <= w.chainage_m <= c1))
    ]
    return (statistics.median(w.width_m for w in rows), [w.id for w in rows]) if rows else (None, [])


def hazard_region(data: SurveyData, lin: Linear, h: Item) -> dict | None:
    """GeoJSON geometry + basis for a hazard with a measured extent, or None (Point only)."""
    if not lin.ok:
        return None
    t = h.category
    c0 = c1 = None
    ids: set[str] | None = None
    if t in ("narrow_road_section", "local_road_constriction"):
        ids = {x for x in h.source_record_ids if x.startswith("wid_")}
        ch = [w.chainage_m for w in data.width if w.id in ids and w.chainage_m is not None]
        if len(ch) >= 2:
            c0, c1 = min(ch), max(ch)
    elif "rough" in t:
        for m in data.motion:
            if m.id in h.source_record_ids and m.chainage_m is not None:
                rec = m.record
                sp, du = rec.get("speed_mps"), rec.get("duration_s")
                if sp and du:
                    half = sp * du / 2
                    c0, c1 = max(0.0, m.chainage_m - half), m.chainage_m + half
                break
    if c0 is None or c1 is None or c1 - c0 < 0.5:
        return None
    line = lin.subline_xy(c0, c1)
    if line is None:
        return None
    width, used = _median_width(data, ids, c0, c1)
    base = {"chainage_start_m": round(c0, 2), "chainage_end_m": round(c1, 2), "width_sample_ids": used}
    if width is None:
        g = lin.to_lonlat(line)
        return base | {
            "geometry": {"type": "LineString", "coordinates": rnd(list(g.coords))},
            "region_basis": "measured_extent_along_road_width_unmeasured",
            "region_width_m": None,
        }
    poly = orient(line.buffer(width / 2, cap_style="flat", join_style="round", quad_segs=4), sign=1.0)
    if not isinstance(poly, Polygon) or not poly.is_valid or poly.is_empty:
        return None
    g = lin.to_lonlat(poly)
    ring = rnd(list(g.exterior.coords))
    return base | {
        "geometry": {"type": "Polygon", "coordinates": [ring]},
        "region_basis": "measured_width_corridor_centred_on_travelled_path",
        "region_width_m": round(width, 3),
    }


def uncertainty_circle(it: Item, n: int = 32) -> dict | None:
    """95 % position-uncertainty circle (geodesic, in the local UTM zone) - an uncertainty, not an extent."""
    if it.lon is None or it.lat is None or not it.radius_95_m:
        return None
    crs = CRS.from_epsg(utm_epsg(it.lon, it.lat))
    fwd = Transformer.from_crs(4326, crs, always_xy=True).transform
    inv = Transformer.from_crs(crs, 4326, always_xy=True).transform
    c = transform(fwd, Point(it.lon, it.lat)).buffer(it.radius_95_m, quad_segs=max(4, n // 4))
    ring = rnd(list(transform(inv, orient(c, sign=1.0)).exterior.coords))
    return {"type": "Polygon", "coordinates": [ring]}
