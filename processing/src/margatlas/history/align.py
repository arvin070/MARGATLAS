"""Repeated-survey alignment: express a later survey on the reference survey's chainage.

The reference road is the reference survey's stored segments (WGS84 -> local UTM). Points of the other survey are
projected onto it, giving a reference chainage and a lateral offset. The other survey's path is sampled every few
metres; samples within ``corridor_m`` of the reference are "overlapping". From those samples:

* overlap fraction and the overlapping reference chainage range;
* direction (same / opposite) and a linear chainage map ``ref = a + b * own`` (least squares, |b| close to 1);
* lateral offset statistics; ``registration_sigma_m`` = robust spread (1.4826 x MAD) of the lateral offsets, a
  measure of how well the two GNSS tracks agree, used as an extra term in every cross-survey match.

status: ``aligned`` (overlap >= 0.8), ``partial`` (>= 0.2), ``not_comparable`` (less, or no geometry). Nothing is
matched across surveys that are not at least partially aligned.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field

import numpy as np
from pyproj import CRS, Transformer
from shapely import LineString, Point

from ..exports.collect import SurveyData
from ..exports.geometry import transform, utm_epsg

CORRIDOR_M = 15.0
SAMPLE_M = 5.0


class RefLine:
    """Projection onto the reference survey's road segments (linear referencing)."""

    def __init__(self, ref: SurveyData):
        segs = [s for s in ref.segments if len(s["coordinates"]) >= 2 and s["chainage_end_m"] > s["chainage_start_m"]]
        self.ok = bool(segs)
        if not self.ok:
            return
        lon0, lat0 = segs[0]["coordinates"][0]
        epsg = (ref.alignment or {}).get("epsg") or utm_epsg(lon0, lat0)
        crs = CRS.from_epsg(epsg)
        self.fwd = Transformer.from_crs(4326, crs, always_xy=True).transform
        self.segs = [
            (s["chainage_start_m"], s["chainage_end_m"], transform(self.fwd, LineString(s["coordinates"])))
            for s in segs
        ]
        self.length_m = max(s[1] for s in self.segs)

    def xy(self, lon: float, lat: float) -> tuple[float, float]:
        x, y = self.fwd(lon, lat)
        return float(x), float(y)

    def project_xy(self, x: float, y: float) -> tuple[float, float]:
        """(reference chainage, lateral distance) of a local-metric point."""
        p = Point(x, y)
        best = None
        for c0, c1, line in self.segs:
            d = line.distance(p)
            if best is None or d < best[1]:
                s = line.project(p)
                best = (c0 + (s / line.length if line.length else 0) * (c1 - c0), d)
        return best

    def project(self, lon: float, lat: float) -> tuple[float, float] | None:
        if not self.ok or lon is None or lat is None:
            return None
        return self.project_xy(*self.xy(lon, lat))


def path_samples(d: SurveyData, step: float = SAMPLE_M) -> list[tuple[float, float, float]]:
    """(lon, lat, own chainage) every ``step`` metres along a survey's segments."""
    out = []
    for s in d.segments:
        c = s["coordinates"]
        if len(c) < 2:
            continue
        crs = CRS.from_epsg(utm_epsg(*c[0]))
        fwd = Transformer.from_crs(4326, crs, always_xy=True).transform
        inv = Transformer.from_crs(crs, 4326, always_xy=True).transform
        line = transform(fwd, LineString(c))
        n = max(2, int(line.length // step) + 1)
        for k in range(n):
            f = k / (n - 1)
            px, py = line.interpolate(f, normalized=True).coords[0]
            lon, lat = inv(px, py)
            out.append(
                (float(lon), float(lat), s["chainage_start_m"] + f * (s["chainage_end_m"] - s["chainage_start_m"]))
            )
    return out


@dataclass
class SurveyAlignment:
    reference_survey_id: str
    survey_id: str
    status: str  # aligned | partial | not_comparable
    overlap_fraction: float | None
    reference_overlap_m: list[float] | None  # [c0, c1] on the reference chainage
    direction: str | None  # same | opposite
    chainage_map: list[float] | None  # [a, b]: reference chainage = a + b * own chainage
    chainage_map_rms_m: float | None
    lateral_offset_median_m: float | None
    registration_sigma_m: float | None
    corridor_m: float
    samples: int
    notes: list[str] = field(default_factory=list)

    def to_reference(self, own_chainage: float | None) -> float | None:
        if own_chainage is None or self.chainage_map is None:
            return None
        a, b = self.chainage_map
        return a + b * own_chainage

    def to_json(self) -> dict:
        return asdict(self)


def align(ref: SurveyData, new: SurveyData, corridor_m: float = CORRIDOR_M) -> tuple[SurveyAlignment, RefLine]:
    line = RefLine(ref)
    base = dict(reference_survey_id=ref.survey_id, survey_id=new.survey_id, corridor_m=corridor_m)
    if not line.ok or not new.segments:
        missing = "reference" if not line.ok else "compared"
        return (
            SurveyAlignment(
                **base,
                status="not_comparable",
                overlap_fraction=None,
                reference_overlap_m=None,
                direction=None,
                chainage_map=None,
                chainage_map_rms_m=None,
                lateral_offset_median_m=None,
                registration_sigma_m=None,
                samples=0,
                notes=[f"the {missing} survey has no stored road segments (not processed?)"],
            ),
            line,
        )
    pts = path_samples(new)
    proj = [(line.project(lon, lat), own) for lon, lat, own in pts]
    inside = [(rc, lat_d, own) for (rc, lat_d), own in proj if lat_d <= corridor_m]
    frac = len(inside) / len(proj) if proj else 0.0
    notes: list[str] = []
    if len(inside) < 3:
        return (
            SurveyAlignment(
                **base,
                status="not_comparable",
                overlap_fraction=round(frac, 3),
                reference_overlap_m=None,
                direction=None,
                chainage_map=None,
                chainage_map_rms_m=None,
                lateral_offset_median_m=None,
                registration_sigma_m=None,
                samples=len(proj),
                notes=[f"less than 3 path samples within {corridor_m} m of the reference road"],
            ),
            line,
        )
    rc = np.array([x[0] for x in inside])
    own = np.array([x[2] for x in inside])
    lat_off = np.array([x[1] for x in inside])
    b, a = np.polyfit(own, rc, 1)
    resid = rc - (a + b * own)
    rms = float(np.sqrt(np.mean(resid**2)))
    if abs(abs(b) - 1) > 0.1:
        notes.append(f"chainage scale between surveys is {b:.3f} (expected about +/-1): check the alignment")
    med = float(np.median(lat_off))
    mad = float(np.median(np.abs(lat_off - med)))
    status = "aligned" if frac >= 0.8 else "partial" if frac >= 0.2 else "not_comparable"
    if status == "partial":
        notes.append(
            "only part of the compared survey follows the reference road; changes are reported inside the overlap only"
        )
    return (
        SurveyAlignment(
            **base,
            status=status,
            overlap_fraction=round(frac, 3),
            reference_overlap_m=[round(float(rc.min()), 2), round(float(rc.max()), 2)],
            direction="same" if b > 0 else "opposite",
            chainage_map=[round(float(a), 3), round(float(b), 5)],
            chainage_map_rms_m=round(rms, 3),
            lateral_offset_median_m=round(med, 3),
            registration_sigma_m=round(max(0.5, 1.4826 * mad), 3),
            samples=len(proj),
            notes=notes,
        ),
        line,
    )


def covered(
    line: RefLine,
    al: SurveyAlignment,
    new: SurveyData,
    lon: float | None,
    lat: float | None,
    corridor_m: float = CORRIDOR_M,
) -> bool:
    """Did the compared survey travel past this reference location (within the corridor)?"""
    if lon is None or lat is None or al.status == "not_comparable":
        return False
    x, y = line.xy(lon, lat)
    p = Point(x, y)
    for s in new.segments:
        c = s["coordinates"]
        if len(c) >= 2 and transform(line.fwd, LineString(c)).distance(p) <= corridor_m:
            return True
    return False


def median_or_none(v):
    v = [x for x in v if x is not None]
    return statistics.median(v) if v else None
