# M16 — GIS export and automated reporting

Code: `processing/src/margatlas/exports/` (`collect` database snapshot, `geometry`, `gis` GeoJSON / KML / KMZ,
`evidence`, `report` HTML / PDF, `service`) · extra `reports` (Jinja2, ReportLab 5.1.3, BSD) · API
`GET /surveys/{id}/export/{geojson|kml|kmz|html|pdf}` · CLI `margatlas backend export` · dashboard *Downloads*.

**Status: implemented and tested on synthetic data only, against a real PostgreSQL 18 database. The files are read
back with GDAL/OGR 3.12 (through pyogrio), the library QGIS uses for KML, KMZ and GeoJSON. QGIS itself is not
installed on this machine and was not run, so "QGIS compatible" here means "opens and reads correctly with QGIS's
GDAL drivers". No export has been checked against an independent survey.**

## Use

```bash
# API (any role that can read the survey; evidence only for admin / engineer / analyst)
curl -H "Authorization: Bearer $T" -OJ http://127.0.0.1:8000/surveys/$SID/export/kmz
curl -H "Authorization: Bearer $T" -OJ "http://127.0.0.1:8000/surveys/$SID/export/pdf?evidence=false"
# operator CLI (MARGATLAS_DATABASE_URL / MARGATLAS_STORAGE_ROOT); --evidence bundles evidence (imagery redacted, M18)
uv run --extra backend --extra reports margatlas backend export $SID --format kmz --out exports/ --evidence
```

Responses carry `X-Margatlas-Fingerprint` (see below) and `X-Margatlas-Evidence-Included`; every export is
audited (`export.create`, with format and fingerprint).

## Coordinates and geometry

* WGS84 (EPSG:4326), **longitude then latitude** everywhere: GeoJSON positions `[lon, lat]` (RFC 7946; no `crs`
  member), KML `lon,lat,0` (KML 2.2). 8 decimal places (about 1 mm), which is never more precision than the data.
* Road alignment: **LineString**, built by joining the stored road segments end to start; a new part starts only
  where segments do not touch (a GNSS gap is never bridged). Road segments: one LineString each, with chainage and
  the M13 condition band.
* Defects and roadside assets: **Point** at the M10 object position. Hazards: **Point** (records without a position
  keep `geometry: null` in GeoJSON and appear without geometry in KML).
* Hazard regions (**Polygon**) only where the stored records hold a measured extent:
  * narrow-road sections: chainage range and median width of the supporting M08 width samples, drawn as a corridor
    of that width centred on the travelled path (`region_basis = measured_width_corridor_centred_on_travelled_path`;
    lateral edge positions are not stored, which the basis states);
  * rough-surface stretches: extent = M11 event duration x speed; Polygon when a measured width overlaps, otherwise
    a LineString (`measured_extent_along_road_width_unmeasured`).
  Point hazards never get an invented area.
* Position uncertainty: a separate layer `position_uncertainty_95` with geodesic circles of the 95 % radius
  (2.4477 x 1-sigma), labelled as uncertainty, not object extent.
* Polygons: closed, counter-clockwise exterior (RFC 7946 right-hand rule), valid (checked with Shapely and after
  reading back with GDAL).

## Metadata on every feature

`id, layer, category, survey_id, chainage_m, detection_confidence, measurement_confidence, severity,
inspection_priority, inspection_priority_score, position_sigma_m, radius_95_m, uncertainty_method, width_m,
width_sigma_m, rejection_code, object_status, verification, review_status, data_status, model_version,
timestamp_utc, run_id, evidence_ids, evidence_kinds, quality_flags` (null where the database holds no value).
`model_version` is the producer module, algorithm and model from the record's provenance. KML stores the same keys
as `ExtendedData/Data` (lists as JSON), puts `timestamp_utc` in `TimeStamp/when`, and has an HTML description.
The file itself carries survey id, data status, capture times, package SHA-256 and the record fingerprint
(GeoJSON foreign member `margatlas_export`; KML `Document/ExtendedData`). Synthetic surveys say so in the
document name, the metadata note and the file name (`_SYNTHETIC`). The KML has no external icon URLs, so opening it
contacts no server.

## KMZ evidence

`doc.kml` is the first entry (as KMZ readers expect); `files/` holds evidence the caller may see: decoded video
frames as redacted JPEG (shown in the placemark balloon) and IMU / GNSS windows as CSV. Evidence is bundled only for roles
with the `evidence` permission (`?evidence=true` from other roles → 403; `?evidence=false` opts out). Evidence
outside the stored package (path traversal) is never read. The KML lists every evidence id either way.

## Reports (HTML and PDF)

Sections: survey summary · road length · width variation profile (chart with ± 2σ band, gaps not bridged,
rejected samples marked; min / median / max, 5th / 95th percentile) · defect inventory · asset inventory · road
safety hazards · inspection priorities (recommendations with engineer approval status, assessments by score) ·
supporting photographs (authorised roles only; up to 24, highest priority first) · measurement uncertainty ·
verification status (counts per layer and the review decision log) · technical limitations (fixed statements, the
synthetic notice, stages skipped in the latest job with reasons, quality flags). Unavailable values print as
"not available" with the reason. The HTML is one self-contained file (inline CSS, embedded images); the PDF is A4
landscape with a footer on every page.

### Agreement with the database

All five formats are produced from one `SurveyData` snapshot read in a single session. Its **record fingerprint**
(SHA-256 over every exported record id with its review / approval status) is printed in both reports, embedded in
the GIS files and returned in the response header; any review decision changes it. Tests compare the reports and
exports with direct database queries (ids, review statuses, counts, width statistics, review decisions).

## Tests

| Where | What |
|---|---|
| `processing/tests/test_exports.py` (19) | lon/lat order and ranges, RFC 7946 structure, closed CCW valid rings, one alignment LineString, null geometry for unlocated records, narrow-section polygon area = length x measured width, no region without a measured extent, rough stretch as LineString when width is unmeasured (across a segment joint), 95 % circle radius, metadata in GeoJSON and KML (incl. TimeStamp, evidence ids), no external URLs, KMZ bundling only authorised evidence, GDAL/OGR reading GeoJSON / KML / KMZ with WGS84, valid geometry and preserved attributes, full feature round trip, HTML and PDF sections / ids / fingerprint / width statistics / photographs, unavailable width and alignment, fingerprint sensitivity, invalid format |
| `processing/tests/test_backend.py` (3) | a synthetic package with real video uploaded through the API; exports vs database (ids, review statuses, region width, evidence ids, fingerprint header), KMZ evidence by role (viewer none / 403, engineer decoded JPEG + CSV, traversal never bundled), GDAL reads the downloaded KML / KMZ, 422 / 404 / 401, audit entries; HTML and PDF reports vs database (counts, ids, review decisions, width statistics, photographs only for authorised roles); CLI export |
| `frontend/tests/integration` (1) | dashboard client against the live stack: GeoJSON fingerprint and ids vs layers, lon/lat order, KMZ evidence by role, PDF signature and fingerprint, HTML content |

## Limitations

* Synthetic data only; QGIS itself not run (GDAL/OGR used instead); not checked in Google Earth.
* Hazard region corridors are centred on the travelled path, not on measured road edges.
* Photographs are redacted since M18 (focus / road-band pixelation; the face / plate detector layer is not active in the pinned OpenCV), and still restricted to evidence roles.
* Reports of very large surveys put every record in tables (no pagination limits beyond the PDF page flow); at most
  24 photographs are embedded.
