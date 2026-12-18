"""Optional comparison of the travelled path with an authorised reference centreline.

The reference is user-supplied (GeoJSON / GeoPackage readable by GeoPandas) together with a metadata JSON
stating its source, licence and authorisation. Without that metadata nothing is matched. No map data is
downloaded. Matching = projecting smoothed positions onto the merged reference line (Shapely) in UTM.
The result is a comparison, not a correction of the travelled path.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, MultiLineString, Point
from shapely.ops import linemerge

REQUIRED_META = ("source", "licence", "authorised", "verified", "date")


class ReferenceError_(ValueError):  # noqa: N801
    pass


@dataclass
class ReferenceMatch:
    meta: dict
    matched_fraction: float
    offset_median_m: float
    offset_p95_m: float
    reference_length_between_ends_m: float | None
    travelled_length_m: float
    difference_pct: float | None
    status: str
    notes: list[str]

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def load_reference(path: Path, meta_path: Path, epsg: int) -> tuple[LineString, dict]:
    meta = json.loads(Path(meta_path).read_text())
    missing = [k for k in REQUIRED_META if k not in meta]
    if missing:
        raise ReferenceError_(f"reference metadata missing {missing}")
    if meta["authorised"] is not True:
        raise ReferenceError_("reference not marked authorised: refusing to use it")
    gdf = gpd.read_file(path)
    if gdf.crs is None:
        raise ReferenceError_("reference has no CRS")
    gdf = gdf.to_crs(epsg=epsg)
    lines = [g for g in gdf.geometry if g is not None and g.geom_type in ("LineString", "MultiLineString")]
    if not lines:
        raise ReferenceError_("reference contains no line geometry")
    merged = linemerge(
        MultiLineString([ls for g in lines for ls in (g.geoms if g.geom_type == "MultiLineString" else [g])])
    )
    if merged.geom_type != "LineString":
        raise ReferenceError_("reference lines do not merge into one continuous line; supply a single route")
    return merged, meta


def compare(
    line: LineString, meta: dict, e: np.ndarray, n: np.ndarray, travelled_length_m: float, tol_m: float = 15.0
) -> ReferenceMatch:
    pts = [Point(x, y) for x, y in zip(e, n, strict=True)]
    d = np.array([line.distance(p) for p in pts])
    frac = float(np.mean(d <= tol_m))
    notes = [f"tolerance {tol_m} m; reference: {meta['source']} ({meta['licence']}, {meta['date']})"]
    if frac < 0.9:
        return ReferenceMatch(
            meta,
            frac,
            float(np.median(d)),
            float(np.percentile(d, 95)),
            None,
            travelled_length_m,
            None,
            "not_matched",
            notes + ["fewer than 90 % of positions within tolerance"],
        )
    s = np.array([line.project(p) for p, ok in zip(pts, d <= tol_m, strict=True) if ok])
    ref_len = float(abs(s[-1] - s[0]))
    if np.any(np.diff(s) < -tol_m):
        notes.append("travel direction reverses along the reference (U-turn or loop): reference length unreliable")
    diff = (travelled_length_m - ref_len) / ref_len * 100 if ref_len > 0 else None
    status = "matched_verified_reference" if meta.get("verified") is True else "matched_unverified_reference"
    notes.append("reference length is planar length in the local UTM CRS")
    return ReferenceMatch(
        meta, frac, float(np.median(d)), float(np.percentile(d, 95)), ref_len, travelled_length_m, diff, status, notes
    )
