"""GeoJSON (RFC 7946), KML 2.2 and KMZ writers built from one feature list.

* Coordinates: WGS84 (EPSG:4326), always longitude then latitude (GeoJSON positions [lon, lat]; KML ``lon,lat,0``).
  GeoJSON has no ``crs`` member (RFC 7946 fixes WGS84). Polygon exterior rings are closed and counter-clockwise.
* Layers: ``road_alignment`` (LineString per part), ``road_segments`` (LineString), ``defects`` / ``roadside_assets``
  / ``hazards`` / ``width_samples`` (Point; records without a position keep a null geometry in GeoJSON and are
  listed without geometry in KML), ``hazard_regions`` (Polygon / LineString only where an extent was measured, see
  geometry.py), ``position_uncertainty_95`` (Polygon circles; an uncertainty, not an extent).
* Every feature carries: id, layer, category, survey, chainage, detection / measurement confidence, severity,
  inspection priority, position uncertainty (1-sigma and 95 % radius, method), verification and review status,
  data status, model version, record timestamp, run id and evidence references.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from xml.etree import ElementTree as ET

from .collect import Item, SurveyData
from .geometry import Linear, hazard_region, rnd, uncertainty_circle

KML_NS = "http://www.opengis.net/kml/2.2"
LAYER_TITLE = {
    "road_alignment": "Road alignment (travelled path)",
    "road_segments": "Road segments",
    "defects": "Road defects",
    "roadside_assets": "Roadside assets",
    "hazards": "Road safety hazards",
    "hazard_regions": "Hazard regions (measured extent)",
    "width_samples": "Carriageway width samples",
    "position_uncertainty_95": "Position uncertainty (95 % circles)",
}
ITEM_LAYER = {"defects": "defects", "assets": "roadside_assets", "hazards": "hazards", "width": "width_samples"}


def _item_props(d: SurveyData, it: Item) -> dict:
    return {
        "id": it.id,
        "layer": ITEM_LAYER[it.layer],
        "category": it.category,
        "survey_id": d.survey_id,
        "chainage_m": it.chainage_m,
        "detection_confidence": it.detection_confidence,
        "measurement_confidence": it.measurement_confidence,
        "severity": it.severity,
        "inspection_priority": it.inspection_priority,
        "inspection_priority_score": it.inspection_priority_score,
        "position_sigma_m": it.position_sigma_m,
        "radius_95_m": it.radius_95_m,
        "uncertainty_method": it.uncertainty_method,
        "width_m": it.width_m,
        "width_sigma_m": it.width_sigma_m,
        "rejection_code": it.rejection_code,
        "object_status": it.status,
        "verification": it.verification,
        "review_status": it.review_status,
        "data_status": it.data_status,
        "model_version": it.model_version,
        "timestamp_utc": it.created_utc,
        "run_id": it.run_id,
        "evidence_ids": [e.id for e in it.evidence],
        "evidence_kinds": sorted({e.kind for e in it.evidence}),
        "quality_flags": it.quality_flags,
    }


def features(d: SurveyData, uncertainty_circles: bool = True) -> list[dict]:
    out: list[dict] = []
    al = d.alignment
    if al:
        summ = al.get("summary") or {}
        for n, line in enumerate(al["lines"]):
            if len(line) < 2:
                continue
            out.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": rnd(line)},
                    "properties": {
                        "id": f"{al['run_id']}#part{n}",
                        "layer": "road_alignment",
                        "category": summ.get("geometry_kind") or "travelled_path",
                        "survey_id": d.survey_id,
                        "part": n,
                        "length_m": al["length_m"],
                        "length_basis": "M04 smoothed geodesic length of the travelled path (all parts)",
                        "local_crs_epsg": al["epsg"],
                        "grade": summ.get("grade"),
                        "data_status": summ.get("data_status") or d.data_status,
                        "model_version": f"processing.alignment run {al['run_id']}",
                        "timestamp_utc": d.capture_started_utc,
                        "timestamp_end_utc": d.capture_ended_utc,
                        "run_id": al["run_id"],
                        "verification": "not_applicable",
                    },
                }
            )
    band = {c["road_segment_id"]: c for c in d.segment_conditions}
    for sg in d.segments:
        if len(sg["coordinates"]) < 2:
            continue
        c = band.get(sg["id"], {})
        out.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": rnd(sg["coordinates"])},
                "properties": {
                    "id": sg["id"],
                    "layer": "road_segments",
                    "category": "road_segment",
                    "survey_id": d.survey_id,
                    "chainage_start_m": sg["chainage_start_m"],
                    "chainage_end_m": sg["chainage_end_m"],
                    "condition_band": c.get("condition_band"),
                    "condition_note": c.get("note"),
                    "data_status": (c.get("provenance") or {}).get("data_status") or d.data_status,
                    "run_id": sg["run_id"],
                    "verification": "not_applicable",
                },
            }
        )
    lin = Linear(d)
    for it in (*d.defects, *d.assets, *d.hazards, *d.width):
        geom = (
            {"type": "Point", "coordinates": rnd([it.lon, it.lat])}
            if it.lon is not None and it.lat is not None
            else None
        )
        out.append({"type": "Feature", "geometry": geom, "properties": _item_props(d, it)})
    for h in d.hazards:
        reg = hazard_region(d, lin, h)
        if reg is None:
            continue
        props = _item_props(d, h) | {
            "id": f"{h.id}#region",
            "layer": "hazard_regions",
            "hazard_id": h.id,
            "region_basis": reg["region_basis"],
            "region_width_m": reg["region_width_m"],
            "chainage_start_m": reg["chainage_start_m"],
            "chainage_end_m": reg["chainage_end_m"],
            "width_sample_ids": reg["width_sample_ids"],
        }
        out.append({"type": "Feature", "geometry": reg["geometry"], "properties": props})
    if uncertainty_circles:
        for it in (*d.defects, *d.assets, *d.hazards):
            g = uncertainty_circle(it)
            if g:
                out.append(
                    {
                        "type": "Feature",
                        "geometry": g,
                        "properties": {
                            "id": f"{it.id}#r95",
                            "layer": "position_uncertainty_95",
                            "category": "position_uncertainty_95",
                            "record_id": it.id,
                            "record_layer": ITEM_LAYER[it.layer],
                            "radius_95_m": it.radius_95_m,
                            "position_sigma_m": it.position_sigma_m,
                            "uncertainty_method": it.uncertainty_method,
                            "note": "95 % position-uncertainty circle of the record, not the extent of the object",
                            "survey_id": d.survey_id,
                            "data_status": it.data_status,
                        },
                    }
                )
    return out


def export_meta(d: SurveyData) -> dict:
    return {
        "survey_id": d.survey_id,
        "survey_data_status": d.data_status,
        "generated_utc": d.generated_utc,
        "capture_started_utc": d.capture_started_utc,
        "capture_ended_utc": d.capture_ended_utc,
        "package_sha256": d.package_sha256,
        "record_fingerprint_sha256": d.fingerprint(),
        "coordinate_reference_system": "WGS84 (EPSG:4326), longitude, latitude",
        "note": (
            "SYNTHETIC DATA generated by software - not a field result."
            if d.data_status == "synthetic"
            else "Machine-derived records; 'verification' says whether an engineer has verified each one."
        ),
        "producer": "margatlas.exports (M16)",
    }


# ---------------------------------------------------------------- GeoJSON


def to_geojson(d: SurveyData, uncertainty_circles: bool = True) -> dict:
    return {
        "type": "FeatureCollection",
        "name": f"margatlas_{d.survey_id}",
        "margatlas_export": export_meta(d),  # foreign member (RFC 7946 section 6.1)
        "features": features(d, uncertainty_circles),
    }


def geojson_bytes(d: SurveyData, uncertainty_circles: bool = True) -> bytes:
    return json.dumps(to_geojson(d, uncertainty_circles), ensure_ascii=False, separators=(",", ":")).encode()


# ---------------------------------------------------------------- KML

PRIORITY_COLOUR = {"P1": "ff1823b4", "P2": "ff0b67d9", "P3": "ff009ac5", "P4": "ff83705b"}  # aabbggrr


def _sub(parent, tag, text=None, **attrs):
    e = ET.SubElement(parent, f"{{{KML_NS}}}{tag}", attrs)
    if text is not None:
        e.text = str(text)
    return e


def _coords(c) -> str:
    return " ".join(f"{x[0]:.{8}f},{x[1]:.{8}f},0" for x in c)


def _geom(pm, g: dict):
    t = g["type"]
    if t == "Point":
        p = _sub(pm, "Point")
        _sub(p, "coordinates", _coords([g["coordinates"]]))
    elif t == "LineString":
        ls = _sub(pm, "LineString")
        _sub(ls, "tessellate", 1)
        _sub(ls, "coordinates", _coords(g["coordinates"]))
    elif t == "Polygon":
        pg = _sub(pm, "Polygon")
        _sub(pg, "tessellate", 1)
        for n, ring in enumerate(g["coordinates"]):
            b = _sub(pg, "outerBoundaryIs" if n == 0 else "innerBoundaryIs")
            lr = _sub(b, "LinearRing")
            _sub(lr, "coordinates", _coords(ring))
    else:  # pragma: no cover - the feature builder only makes the three types above
        raise ValueError(t)


def _value(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _style_url(p: dict) -> str:
    layer = p["layer"]
    if layer in ("road_alignment", "road_segments"):
        return f"#{layer}"
    if layer in ("hazard_regions", "position_uncertainty_95"):
        return f"#{layer}"
    if p.get("verification") == "engineer_verified":
        return "#verified"
    return f"#{p.get('inspection_priority') or 'none'}"


def _description(p: dict, evidence_href: dict[str, str]) -> str:
    rows = "".join(
        f"<tr><th align='left'>{k}</th><td>{_esc(_value(v))}</td></tr>"
        for k, v in p.items()
        if v not in (None, [], "") and k not in ("evidence_ids",)
    )
    ev = ""
    for eid in p.get("evidence_ids") or []:
        href = evidence_href.get(eid)
        if href and href.endswith(".jpg"):
            ev += f"<p><img src='{href}' width='480' alt='evidence {eid}'/><br/>{eid}</p>"
        elif href:
            ev += f"<p><a href='{href}'>{eid}</a></p>"
        else:
            ev += f"<p>{eid} (not bundled)</p>"
    return f"<table>{rows}</table>{ev}"


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_kml(d: SurveyData, evidence_href: dict[str, str] | None = None, uncertainty_circles: bool = True) -> bytes:
    evidence_href = evidence_href or {}
    ET.register_namespace("", KML_NS)
    root = ET.Element(f"{{{KML_NS}}}kml")
    doc = _sub(root, "Document")
    meta = export_meta(d)
    _sub(doc, "name", f"MARGATLAS survey {d.survey_id}" + (" (SYNTHETIC)" if d.data_status == "synthetic" else ""))
    _sub(doc, "description", "\n".join(f"{k}: {v}" for k, v in meta.items()))
    ed = _sub(doc, "ExtendedData")
    for k, v in meta.items():
        dd = _sub(ed, "Data", name=k)
        _sub(dd, "value", _value(v))
    styles = {
        "road_alignment": ("ff2f2a1e", 4, None),
        "road_segments": ("ff4e6b0a", 2, None),
        "hazard_regions": ("ff1823b4", 2, "661823b4"),
        "position_uncertainty_95": ("aa2f2a1e", 1, "222f2a1e"),
    }
    for sid, (lc, w, pc) in styles.items():
        st = _sub(doc, "Style", id=sid)
        ls = _sub(st, "LineStyle")
        _sub(ls, "color", lc)
        _sub(ls, "width", w)
        ps = _sub(st, "PolyStyle")
        _sub(ps, "color", pc or "00000000")
        _sub(ps, "fill", 1 if pc else 0)
    for sid, colour in {**PRIORITY_COLOUR, "none": "ff8a9893", "verified": "ff2f2a1e"}.items():
        st = _sub(doc, "Style", id=sid)
        ic = _sub(st, "IconStyle")
        _sub(ic, "color", colour)
        _sub(ic, "scale", 0.9)  # viewer's default icon: no external icon URL (opening the file contacts no server)
    folders: dict[str, ET.Element] = {}
    for f in features(d, uncertainty_circles):
        p = f["properties"]
        layer = p["layer"]
        if layer not in folders:
            folders[layer] = _sub(doc, "Folder")
            _sub(folders[layer], "name", LAYER_TITLE[layer])
        pm = _sub(folders[layer], "Placemark", id=_xml_id(p["id"]))
        _sub(pm, "name", f"{p.get('category') or layer} {p['id']}")
        if p.get("timestamp_utc"):
            ts = _sub(pm, "TimeStamp")
            _sub(ts, "when", p["timestamp_utc"])
        _sub(pm, "styleUrl", _style_url(p))
        desc = _sub(pm, "description")
        desc.text = _description(p, evidence_href)
        ed = _sub(pm, "ExtendedData")
        for k, v in p.items():
            dd = _sub(ed, "Data", name=k)
            _sub(dd, "value", _value(v))
        if evidence_href and p.get("evidence_ids"):
            bundled = [evidence_href[e] for e in p["evidence_ids"] if e in evidence_href]
            dd = _sub(ed, "Data", name="evidence_files")
            _sub(dd, "value", _value(bundled))
        if f["geometry"] is not None:
            _geom(pm, f["geometry"])
    ET.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


def _xml_id(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "_-." else "_" for ch in s)


# ---------------------------------------------------------------- KMZ

EvidenceLoader = Callable[[Item, object], tuple[bytes, str] | None]


def to_kmz(d: SurveyData, load: EvidenceLoader | None = None, uncertainty_circles: bool = True) -> tuple[bytes, dict]:
    """KMZ = doc.kml (first entry, as KMZ readers expect) + ``files/`` with bundled evidence.

    ``load(item, evidence_ref)`` returns (bytes, extension) for evidence the caller is authorised to include, or
    None. Pass ``load=None`` to bundle nothing (the KML still lists every evidence id)."""
    files: dict[str, bytes] = {}
    href: dict[str, str] = {}
    skipped: list[str] = []
    if load is not None:
        for it in (*d.defects, *d.assets, *d.hazards):
            for e in it.evidence:
                if e.id in href:
                    continue
                got = load(it, e)
                if got is None:
                    skipped.append(e.id)
                    continue
                data, ext = got
                name = f"files/{_xml_id(e.id)}.{ext}"
                files[name] = data
                href[e.id] = name
    kml = to_kml(d, href, uncertainty_circles)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", kml)
        for name, data in sorted(files.items()):
            z.writestr(name, data)
    return buf.getvalue(), {"bundled": sorted(href), "not_bundled": sorted(set(skipped))}
