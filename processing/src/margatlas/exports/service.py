"""Produce an M16 output for one survey: GeoJSON, KML, KMZ, HTML or PDF.

``include_evidence`` must only be True for users authorised to see evidence (role permission ``evidence``);
otherwise KMZ bundles no files and reports include no photographs (both say so). Imagery is always redacted
(margatlas.privacy.redact) before it is bundled: unredacted frames never leave the evidence store in an export.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from ..privacy.redact import redact_jpeg
from .collect import EvidenceRef, Item, SurveyData, collect
from .evidence import EvidenceUnavailable, read_evidence
from .gis import geojson_bytes, to_kml, to_kmz
from .report import Photo, build, to_html, to_pdf

FORMATS = {
    "geojson": ("application/geo+json", "geojson"),
    "kml": ("application/vnd.google-earth.kml+xml", "kml"),
    "kmz": ("application/vnd.google-earth.kmz", "kmz"),
    "html": ("text/html; charset=utf-8", "html"),
    "pdf": ("application/pdf", "pdf"),
}
MAX_REPORT_PHOTOS = 24


@dataclass
class Output:
    data: bytes
    media_type: str
    filename: str
    fingerprint: str
    details: dict


def _loader(pkg: Path | None):
    def load(_it: Item, e: EvidenceRef):
        if pkg is None:
            return None
        try:
            b = read_evidence(pkg, e.kind, e.package_path, e.frame_index, e.t_start_ns, e.t_end_ns)
        except EvidenceUnavailable:
            return None
        if b.media_type.startswith("image/"):  # exports leave the system: imagery is always redacted
            data, _ = redact_jpeg(b.data, tuple(e.bbox_px) if e.bbox_px else None)
            return data, b.extension
        return b.data, b.extension

    return load


def photos(d: SurveyData, pkg: Path | None, limit: int = MAX_REPORT_PHOTOS) -> list[Photo]:
    out: list[Photo] = []
    if pkg is None:
        return out
    for it in sorted((*d.hazards, *d.defects, *d.assets), key=lambda x: (x.inspection_priority or "P9", x.id)):
        for e in it.evidence:
            if e.kind != "video_frame" or len(out) >= limit:
                continue
            try:
                b = read_evidence(pkg, e.kind, e.package_path, e.frame_index, e.t_start_ns, e.t_end_ns, jpeg_quality=80)
            except EvidenceUnavailable:
                continue
            jpeg, rep = redact_jpeg(b.data, tuple(e.bbox_px) if e.bbox_px else None)
            out.append(
                Photo(
                    it.id,
                    e.id,
                    f"{it.category} {it.id}, frame {e.frame_index} ({e.package_path}), evidence {e.id}; redacted ({rep.mode})",
                    jpeg,
                )
            )
    return out


def produce(s: Session, survey_id: str, fmt: str, package_dir: Path | None, include_evidence: bool) -> Output:
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt}")
    d = collect(s, survey_id)
    pkg = package_dir if include_evidence else None
    media, ext = FORMATS[fmt]
    synth = "_SYNTHETIC" if d.data_status == "synthetic" else ""
    name = (
        f"margatlas_{d.survey_id}{synth}.{ext}"
        if fmt in ("geojson", "kml", "kmz")
        else f"margatlas_report_{d.survey_id}{synth}.{ext}"
    )
    details: dict = {"evidence_included": bool(include_evidence)}
    if fmt == "geojson":
        data = geojson_bytes(d)
    elif fmt == "kml":
        data = to_kml(d)
    elif fmt == "kmz":
        data, info = to_kmz(d, _loader(pkg) if pkg else None)
        details |= info
    else:
        ph = photos(d, pkg)
        note = None
        if not include_evidence:
            n = sum(1 for i in (*d.defects, *d.assets, *d.hazards) for e in i.evidence if e.kind == "video_frame")
            note = (
                f"{n} photograph(s) exist but are not included: this copy was produced for a role that may not see "
                "evidence."
                if n
                else "No supporting photographs: the records of this survey reference no video frames."
            )
        r = build(d, ph, note)
        details["photos"] = len(ph)
        data = to_html(r).encode() if fmt == "html" else to_pdf(r)
    return Output(data, media, name, d.fingerprint(), details)
