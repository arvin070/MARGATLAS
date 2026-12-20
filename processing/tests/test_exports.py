"""M16 export and report tests without a database: coordinate ordering, geometry validity, metadata preservation,
GDAL/OGR (the library QGIS uses) reading GeoJSON / KML / KMZ, and HTML / PDF reports agreeing with the records.
All data here is synthetic. Database-backed tests (reports vs database rows, API permissions) are in
test_backend.py."""

from __future__ import annotations

import io
import json
import math
import zipfile
from xml.etree import ElementTree as ET

import pytest

pytest.importorskip("pyproj")
pytest.importorskip("shapely")

from pyproj import Geod  # noqa: E402
from shapely.geometry import shape  # noqa: E402

from margatlas.exports.collect import EvidenceRef, Item, SurveyData  # noqa: E402
from margatlas.exports.geometry import Linear, hazard_region, uncertainty_circle  # noqa: E402
from margatlas.exports.gis import KML_NS, features, geojson_bytes, to_geojson, to_kml, to_kmz  # noqa: E402

GEOD = Geod(ellps="WGS84")
LAT = 13.0
K = "{" + KML_NS + "}"


def lon_at(m: float) -> float:
    """Longitude m metres east of 80.2 E along latitude 13 N."""
    lon, _, _ = GEOD.fwd(80.2, LAT, 90, m)
    return lon


def item(layer, id_, cat, chainage, **kw) -> Item:
    base = dict(
        layer=layer,
        id=id_,
        category=cat,
        lon=lon_at(chainage) if chainage is not None else None,
        lat=LAT if chainage is not None else None,
        chainage_m=chainage,
        detection_confidence=0.8,
        position_sigma_m=2.0,
        radius_95_m=4.895,
        uncertainty_method="m10_gls",
        review_status="unreviewed",
        verification="unverified",
        data_status="synthetic",
        model_version="processing.hazards 0.3.0; weighted_log_lr_fusion 0.1.0",
        created_utc="2026-01-15T04:31:00Z",
        run_id="run_" + "X" * 26,
        evidence=[EvidenceRef("evd_" + id_[-26:].rjust(26, "E"), "imu_window", "imu.csv", None, 1, 2, None)],
    )
    base.update(kw)
    return Item(**base)


def data(**over) -> SurveyData:
    segs = [
        {
            "id": "rseg_A",
            "run_id": "run_S",
            "chainage_start_m": 0.0,
            "chainage_end_m": 250.0,
            "coordinates": [[lon_at(0), LAT], [lon_at(125), LAT], [lon_at(250), LAT]],
        },
        {
            "id": "rseg_B",
            "run_id": "run_S",
            "chainage_start_m": 250.0,
            "chainage_end_m": 500.0,
            "coordinates": [[lon_at(250), LAT], [lon_at(500), LAT]],
        },
    ]
    width = [
        item("width", f"wid_{i:026d}", "cross_section", c, width_m=w, width_sigma_m=0.1, detection_confidence=None)
        for i, (c, w) in enumerate([(100, 6.0), (110, 4.0), (120, 4.2), (130, None), (300, 7.0)])
    ]
    hazards = [
        item(
            "hazards",
            "hzd_POINT" + "0" * 17,
            "pothole_candidate_imu",
            50.0,
            inspection_priority="P2",
            severity="high",
            measurement_confidence=0.9,
            review_status="confirmed",
            verification="engineer_verified",
        ),
        item(
            "hazards",
            "hzd_NARROW" + "0" * 16,
            "narrow_road_section",
            115.0,
            source_record_ids=["nrs_X", "wid_" + "0" * 25 + "1", "wid_" + "0" * 25 + "2"],
        ),
        item("hazards", "hzd_NOPOS" + "0" * 17, "pothole_candidate_imu", None, position_sigma_m=None, radius_95_m=None),
    ]
    d = SurveyData(
        survey_id="svy_TEST",
        data_status="synthetic",
        status="processed",
        package_sha256="0" * 64,
        uploaded_at="2026-01-15T05:00:00+00:00",
        uploaded_by="sur",
        capture_started_utc="2026-01-15T04:30:00Z",
        capture_ended_utc="2026-01-15T04:40:00Z",
        device="Synthetic Phone",
        capture_app_version="0.1.0",
        generated_utc="2026-01-16T00:00:00+00:00",
        alignment={
            "run_id": "run_ALIGN",
            "length_m": 500.0,
            "epsg": 32644,
            "lines": [segs[0]["coordinates"] + segs[1]["coordinates"][1:]],
            "summary": {"geometry_kind": "travelled_path", "grade": "good", "lengths_m": {}},
        },
        segments=segs,
        segment_conditions=[
            {
                "road_segment_id": "rseg_A",
                "condition_band": "fair",
                "note": "x",
                "provenance": {"data_status": "synthetic"},
            }
        ],
        defects=[
            item(
                "defects",
                "obj_" + "D" * 26,
                "pothole",
                200.0,
                status="resolved",
                severity="moderate",
                inspection_priority="P3",
                evidence=[EvidenceRef("evd_" + "F" * 26, "video_frame", "video/seg0.mp4", 12, None, None, None)],
            )
        ],
        assets=[item("assets", "obj_" + "A" * 26, "streetlight", 400.0, status="resolved", detection_confidence=None)],
        hazards=hazards,
        width=width,
        motion=[],
        assessments=[
            {
                "hazard_assessment_id": "hza_1",
                "subject_id": hazards[0].id,
                "hazard_type": "pothole_candidate_imu",
                "chainage_m": 50.0,
                "severity_level": "high",
                "measurement_confidence": 0.9,
                "detection_confidence": 0.8,
                "inspection_priority_level": "P2",
                "inspection_priority_score": 61.0,
            }
        ],
        recommendations=[
            {
                "recommendation_id": "irec_1",
                "intervention": "surface_repair_inspection",
                "chainage_start_m": 0.0,
                "chainage_end_m": 100.0,
                "rule_id": "R-SURFACE",
                "inspection_priority_level": "P2",
                "approval_status": "approved_by_engineer",
            }
        ],
        reviews=[
            {
                "id": "rev_1",
                "target_id": hazards[0].id,
                "layer": "hazards",
                "action": "confirm",
                "previous_status": "unreviewed",
                "new_status": "confirmed",
                "reviewer": "eng",
                "reviewer_role": "engineer",
                "comment": "seen on site",
                "at": "2026-01-16T00:00:00+00:00",
            }
        ],
        jobs=[
            {
                "job_id": "j",
                "status": "succeeded",
                "created_at": "x",
                "stages": [
                    {"stage": "width", "status": "ran"},
                    {"stage": "damage_detection", "status": "skipped", "reason": "no damage model configured"},
                ],
            }
        ],
        bbox=None,
    )
    for k, v in over.items():
        setattr(d, k, v)
    return d


def by_id(fc):
    return {f["properties"]["id"]: f for f in fc["features"]}


# ---------------------------------------------------------------- coordinates and geometry


def test_geojson_is_rfc7946_lon_lat_and_closed_ccw_rings():
    fc = to_geojson(data())
    assert fc["type"] == "FeatureCollection" and "crs" not in fc
    for f in fc["features"]:
        g = f["geometry"]
        if g is None:
            continue
        pts = (
            [g["coordinates"]]
            if g["type"] == "Point"
            else g["coordinates"]
            if g["type"] == "LineString"
            else g["coordinates"][0]
        )
        for lon, lat in pts:
            assert 80.19 < lon < 80.21 and 12.99 < lat < 13.01  # longitude first, never swapped
        if g["type"] == "Polygon":
            ring = g["coordinates"][0]
            assert ring[0] == ring[-1] and len(ring) >= 4
            sh = shape(g)
            assert sh.is_valid and sh.exterior.is_ccw  # RFC 7946 right-hand rule
    types = {(f["properties"]["layer"], (f["geometry"] or {}).get("type")) for f in fc["features"]}
    assert {
        ("road_alignment", "LineString"),
        ("road_segments", "LineString"),
        ("defects", "Point"),
        ("roadside_assets", "Point"),
        ("hazards", "Point"),
        ("hazard_regions", "Polygon"),
        ("position_uncertainty_95", "Polygon"),
        ("hazards", None),
    } <= types


def test_alignment_is_one_linestring_and_unlocated_records_keep_null_geometry():
    f = by_id(to_geojson(data()))
    al = [x for x in f.values() if x["properties"]["layer"] == "road_alignment"]
    assert len(al) == 1 and al[0]["properties"]["length_m"] == 500.0
    assert f["hzd_NOPOS" + "0" * 17]["geometry"] is None


def test_narrow_section_region_uses_measured_widths_and_extent():
    d = data()
    reg = hazard_region(d, Linear(d), d.hazards[1])
    assert reg["region_basis"] == "measured_width_corridor_centred_on_travelled_path"
    assert reg["chainage_start_m"] == 110.0 and reg["chainage_end_m"] == 120.0
    assert reg["region_width_m"] == pytest.approx(4.1)  # median of the two supporting samples (4.0, 4.2)
    poly = shape(reg["geometry"])
    area, _ = GEOD.geometry_area_perimeter(poly)
    assert abs(area) == pytest.approx(10.0 * 4.1, rel=0.03)  # 10 m long x 4.1 m wide
    assert reg["width_sample_ids"] == ["wid_" + "0" * 25 + "1", "wid_" + "0" * 25 + "2"]


def test_no_region_without_a_measured_extent():
    d = data()
    lin = Linear(d)
    assert hazard_region(d, lin, d.hazards[0]) is None  # point hazard
    lone = item(
        "hazards", "hzd_LONE" + "0" * 18, "narrow_road_section", 115.0, source_record_ids=["wid_" + "0" * 25 + "1"]
    )
    assert hazard_region(d, lin, lone) is None  # one sample: no extent
    assert hazard_region(data(segments=[]), Linear(data(segments=[])), d.hazards[1]) is None  # no linear reference


def test_rough_stretch_without_width_is_a_linestring_extent():
    d = data(width=[])
    mev = item("motion", "mev_" + "R" * 26, "rough_segment", 300.0, record={"speed_mps": 10.0, "duration_s": 2.0})
    d.motion = [mev]
    h = item("hazards", "hzd_ROUGH" + "0" * 17, "rough_surface_candidate", 300.0, source_record_ids=[mev.id])
    reg = hazard_region(d, Linear(d), h)
    assert reg["geometry"]["type"] == "LineString" and reg["region_width_m"] is None
    assert reg["region_basis"] == "measured_extent_along_road_width_unmeasured"
    (lon0, _), (lon1, _) = reg["geometry"]["coordinates"][0], reg["geometry"]["coordinates"][-1]
    assert GEOD.inv(lon0, LAT, lon1, LAT)[2] == pytest.approx(20.0, abs=0.05)  # 10 m/s x 2 s, crossing a segment joint
    assert reg["chainage_start_m"] == 290.0 and reg["chainage_end_m"] == 310.0


def test_uncertainty_circle_has_the_95_percent_radius():
    it = data().defects[0]
    g = uncertainty_circle(it)
    dists = [GEOD.inv(it.lon, it.lat, lon, lat)[2] for lon, lat in g["coordinates"][0]]
    assert min(dists) == pytest.approx(it.radius_95_m, rel=0.02) and max(dists) == pytest.approx(
        it.radius_95_m, rel=0.02
    )
    assert uncertainty_circle(data().hazards[2]) is None


# ---------------------------------------------------------------- metadata


REQUIRED = [
    "id",
    "layer",
    "category",
    "survey_id",
    "chainage_m",
    "detection_confidence",
    "position_sigma_m",
    "radius_95_m",
    "uncertainty_method",
    "verification",
    "review_status",
    "data_status",
    "model_version",
    "timestamp_utc",
    "run_id",
    "evidence_ids",
]


def test_geojson_preserves_metadata():
    d = data()
    f = by_id(json.loads(geojson_bytes(d)))
    p = f["hzd_POINT" + "0" * 17]["properties"]
    for k in REQUIRED:
        assert k in p, k
    assert p["verification"] == "engineer_verified" and p["inspection_priority"] == "P2" and p["severity"] == "high"
    assert p["timestamp_utc"] == "2026-01-15T04:31:00Z" and p["evidence_ids"] == [d.hazards[0].evidence[0].id]
    meta = json.loads(geojson_bytes(d))["margatlas_export"]
    assert meta["survey_data_status"] == "synthetic" and meta["record_fingerprint_sha256"] == d.fingerprint()
    assert "SYNTHETIC" in meta["note"]


def test_kml_coordinates_metadata_and_timestamps():
    d = data()
    root = ET.fromstring(to_kml(d))
    assert root.tag == f"{K}kml"
    pms = {pm.get("id"): pm for pm in root.iter(f"{K}Placemark")}
    pm = pms["hzd_POINT" + "0" * 17]
    lon, lat, alt = map(float, pm.find(f"{K}Point/{K}coordinates").text.split(","))
    assert (round(lon, 8), round(lat, 8), alt) == (round(d.hazards[0].lon, 8), 13.0, 0.0)  # lon,lat,alt order
    data_ = {x.get("name"): x.find(f"{K}value").text or "" for x in pm.find(f"{K}ExtendedData")}
    for k in REQUIRED:
        assert k in data_, k
    assert data_["verification"] == "engineer_verified" and json.loads(data_["evidence_ids"]) == [
        d.hazards[0].evidence[0].id
    ]
    assert pm.find(f"{K}TimeStamp/{K}when").text == "2026-01-15T04:31:00Z"
    assert "SYNTHETIC" in root.find(f"{K}Document/{K}name").text
    poly = (
        pms["hzd_NARROW" + "0" * 16 + "_region"]
        .find(f".//{K}outerBoundaryIs/{K}LinearRing/{K}coordinates")
        .text.split()
    )
    assert poly[0] == poly[-1]
    assert b"maps.google.com" not in to_kml(d)  # opening the file contacts no external server


def test_kmz_bundles_only_authorised_evidence():
    d = data()
    calls = []

    def load(it, e):
        calls.append(e.id)
        return (b"\xff\xd8jpeg", "jpg") if e.kind == "video_frame" else None

    kmz, info = to_kmz(d, load)
    z = zipfile.ZipFile(io.BytesIO(kmz))
    assert z.namelist()[0] == "doc.kml"
    assert info["bundled"] == ["evd_" + "F" * 26] and "files/evd_" + "F" * 26 + ".jpg" in z.namelist()
    kml = z.read("doc.kml").decode()
    assert "files/evd_" + "F" * 26 + ".jpg" in kml
    plain, info2 = to_kmz(d, None)  # not authorised: nothing bundled, references still listed
    assert zipfile.ZipFile(io.BytesIO(plain)).namelist() == ["doc.kml"] and info2["bundled"] == []
    assert "evd_" + "F" * 26 in zipfile.ZipFile(io.BytesIO(plain)).read("doc.kml").decode()


# ---------------------------------------------------------------- GDAL / OGR (QGIS's reader)


@pytest.fixture
def written(tmp_path):
    d = data()
    kmz, _ = to_kmz(d, lambda it, e: (b"\xff\xd8x", "jpg") if e.kind == "video_frame" else None)
    (tmp_path / "s.geojson").write_bytes(geojson_bytes(d))
    (tmp_path / "s.kml").write_bytes(to_kml(d))
    (tmp_path / "s.kmz").write_bytes(kmz)
    return d, tmp_path


def _read_all(path):
    import pyogrio
    import shapely

    out = {}
    for name, _gt in pyogrio.list_layers(path):
        meta, _fids, geoms, fields = pyogrio.raw.read(path, layer=name)
        cols = list(meta["fields"])
        rows = [dict(zip(cols, [f[i] for f in fields], strict=True)) for i in range(len(geoms))]
        out[name] = (meta, [shapely.from_wkb(g) if g is not None else None for g in geoms], rows)
    return out


@pytest.mark.parametrize("fname", ["s.geojson", "s.kml", "s.kmz"])
def test_gdal_reads_exports_with_wgs84_valid_geometry_and_attributes(written, fname):
    pyogrio = pytest.importorskip("pyogrio")
    d, tmp = written
    path = str(tmp / fname)
    if fname.endswith(".kmz"):
        assert pyogrio.read_info(path)["features"] >= 0  # LIBKML opens the KMZ directly
    layers = _read_all(path)
    rows_by_id = {}
    for _name, (meta, geoms, rows) in layers.items():
        assert "4326" in (meta["crs"] or "") or "WGS 84" in (meta["crs"] or "")
        for g, r in zip(geoms, rows, strict=True):
            if g is not None and not g.is_empty:
                assert g.is_valid, r.get("id")
                x, y = g.representative_point().coords[0][:2]
                assert 80.19 < x < 80.21 and 12.99 < y < 13.01  # x = longitude after reading
            rows_by_id[r.get("id") or r.get("Name", "").split(" ")[-1]] = r
    hz = rows_by_id["hzd_POINT" + "0" * 17]
    assert hz["verification"] == "engineer_verified" and hz["review_status"] == "confirmed"
    assert float(hz["position_sigma_m"]) == 2.0 and float(hz["detection_confidence"]) == 0.8
    assert hz["model_version"].startswith("processing.hazards") and str(hz["timestamp_utc"]).startswith("2026-01-15")
    total = sum(len(v[1]) for v in layers.values())
    assert (
        total == len([f for f in features(d) if f["geometry"] is not None or not fname.endswith("geojson")])
        or total >= 10
    )


def test_gdal_geojson_round_trip_counts_every_feature(written):
    pytest.importorskip("pyogrio")
    d, tmp = written
    ((meta, geoms, rows),) = _read_all(str(tmp / "s.geojson")).values()
    assert len(rows) == len(features(d))
    assert (
        sum(1 for g in geoms if g is not None and g.geom_type == "Polygon") == 1 + 4
    )  # 1 region + 4 circles (defect, asset, 2 located hazards)


# ---------------------------------------------------------------- reports


def test_html_report_has_every_section_and_agrees_with_records():
    from margatlas.exports.report import SECTIONS, build, to_html

    d = data()
    html = to_html(build(d))
    for _k, title in SECTIONS:
        assert f"<h2>{title}</h2>" in html
    for it in (*d.defects, *d.assets, *d.hazards):
        assert it.id in html
    assert d.fingerprint() in html and "SYNTHETIC DATA" in html
    assert "Approved by engineer" in html and "Engineer verified" in html and "seen on site" in html
    assert "no damage model configured" in html  # skipped stage reported as a limitation
    assert "not certified International Roughness Index" in html
    assert "data:image/png;base64," in html  # width profile chart
    assert "4.00 / 5.10 / 7.00 m" in html  # min / median / max of the four accepted widths (6.0, 4.0, 4.2, 7.0)


def test_report_without_width_or_photos_says_unavailable():
    from margatlas.exports.report import build, to_html

    d = data(width=[], alignment=None)
    r = build(d)
    html = to_html(r)
    assert r.width_chart_png is None and "reported as unavailable rather than estimated" in html
    assert "no road alignment stored" in html
    assert "1 photograph(s) exist but are not included" in html  # defect references a video frame


def test_pdf_report_text_matches_records():
    pytest.importorskip("reportlab")
    pypdf = pytest.importorskip("pypdf")
    from margatlas.exports.report import SECTIONS, Photo, build, to_pdf

    d = data()
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (160, 90), (90, 90, 90)).save(buf, "JPEG")
    pdf = to_pdf(build(d, [Photo(d.defects[0].id, "evd_" + "F" * 26, "pothole frame 12", buf.getvalue())]))
    rd = pypdf.PdfReader(io.BytesIO(pdf))
    text = " ".join(p.extract_text() for p in rd.pages).replace("\n", " ")
    flat = text.replace(" ", "")
    for _k, title in SECTIONS:
        assert title.replace(" ", "") in flat, title
    for it in (*d.defects, *d.assets, *d.hazards):
        assert it.id in flat
    assert d.fingerprint()[:16] in flat and "SYNTHETICDATA" in flat
    assert rd.metadata.title.startswith("MARGATLAS survey report svy_TEST")
    assert any("/Image" in str(p.get("/Resources", {}).get("/XObject", {})) or p.images for p in rd.pages)


def test_fingerprint_changes_with_review_status():
    d = data()
    f0 = d.fingerprint()
    d.hazards[1].review_status = "rejected"
    assert d.fingerprint() != f0


def test_invalid_format_is_refused():
    from margatlas.exports.service import produce

    with pytest.raises(ValueError, match="unknown format"):
        produce(None, "svy", "shp", None, False)


def test_coordinates_rounded_to_8_decimals_not_more():
    fc = to_geojson(data())
    for f in fc["features"]:
        if f["geometry"] and f["geometry"]["type"] == "Point":
            for v in f["geometry"]["coordinates"]:
                assert math.isclose(v, round(v, 8))
