"""Automated survey reports (HTML and PDF) from one :class:`SurveyData` snapshot.

Both formats render the same :class:`Report` model, built only from database records, so they agree with each other
and with the database (the record fingerprint is printed in both). Values the database does not hold are printed as
"not available" with the reason; nothing is estimated for the report.
"""

from __future__ import annotations

import base64
import io
import statistics
from collections import Counter
from dataclasses import dataclass, field
from html import escape

from .collect import Item, SurveyData

NA = "not available"

LIMITATIONS = [
    "Positions come from a smartphone GNSS receiver (metre-level, not survey grade); every located record states its "
    "1-sigma position uncertainty and 95 % radius.",
    "Carriageway width is a monocular camera measurement scaled by the calibrated mount height; samples that could "
    "not be measured are kept as rejected, never interpolated.",
    "Vibration indicators are smartphone accelerometer statistics, not certified International Roughness Index (IRI) "
    "values; a vibration peak alone is a candidate, not a confirmed pothole.",
    "Detection confidence (does it exist?), measurement confidence (how reliable is the severity?) and position "
    "uncertainty (where is it?) are separate quantities and are not combined into one score.",
    "Inspection priority is a screening order for site visits computed by documented rules. It is not a crash "
    "probability, a certified safety score, an official speed limit or an approved repair.",
    "Recommendations are pending until a qualified engineer approves them; only engineer decisions recorded in the "
    "database count as verification.",
    "Supporting photographs are redacted before inclusion (everything outside the defect box pixelated; faces and "
    "number plates blurred by detectors whose recall has not been measured); they are included only for users "
    "authorised to see evidence.",
]


@dataclass
class Photo:
    record_id: str
    evidence_id: str
    caption: str
    jpeg: bytes


@dataclass
class Report:
    title: str
    data: SurveyData
    summary: list[tuple[str, str]]
    length: list[tuple[str, str]]
    width_stats: list[tuple[str, str]]
    width_chart_png: bytes | None
    width_note: str
    defects: list[list[str]]
    assets: list[list[str]]
    hazards: list[list[str]]
    priorities: list[list[str]]
    recommendations: list[list[str]]
    photos: list[Photo]
    photo_note: str
    uncertainty: list[list[str]]
    verification: list[list[str]]
    reviews: list[list[str]]
    limitations: list[str]
    skipped_stages: list[list[str]] = field(default_factory=list)


def _f(v, digits=2, unit="") -> str:
    if v is None:
        return NA
    return f"{v:.{digits}f}{(' ' + unit) if unit else ''}"


def _pct(v) -> str:
    return NA if v is None else f"{round(v * 100)} %"


def _ch(m) -> str:
    if m is None:
        return NA
    km = int(m // 1000)
    rest = round(m - km * 1000)
    if rest == 1000:
        km, rest = km + 1, 0
    return f"km {km}+{rest:03d}"


VER = {
    "engineer_verified": "Engineer verified",
    "rejected_by_engineer": "Rejected by engineer",
    "more_evidence_requested": "More evidence requested",
    "unverified": "Unverified",
}
APPROVAL = {
    "pending_engineer_review": "Awaiting engineer review",
    "approved_by_engineer": "Approved by engineer",
    "rejected_by_engineer": "Rejected by engineer",
    "needs_more_evidence": "More evidence requested",
}


def _quantiles(v: list[float]) -> tuple[float, float]:
    if len(v) < 2:
        return v[0], v[0]
    q = statistics.quantiles(v, n=20, method="inclusive")
    return q[0], q[-1]


def width_chart(d: SurveyData, w: int = 1000, h: int = 260) -> bytes | None:
    """Width profile PNG (Pillow): accepted samples with a +/- 2 sigma band; gaps not bridged."""
    ok = [x for x in d.width if x.width_m is not None and x.chainage_m is not None]
    if not ok:
        return None
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (w, h), "white")
    dr = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=13)
    L, R, T, B = 56, 30, 12, 34
    cmax = max(
        [d.alignment["length_m"] if d.alignment and d.alignment["length_m"] else 0] + [x.chainage_m for x in d.width]
    )
    hi = max(4.0, max(x.width_m + 2 * (x.width_sigma_m or 0) for x in ok))
    hi = float(int(hi) + 1)

    def X(c):
        return L + (c / cmax if cmax else 0) * (w - L - R)

    def Y(v):
        return h - B - (v / hi) * (h - B - T)

    for v in range(0, int(hi) + 1, 1 if hi <= 8 else 2):
        dr.line([(L, Y(v)), (w - R, Y(v))], fill=(211, 219, 216))
        dr.text((L - 8, Y(v)), f"{v} m", fill=(74, 90, 95), font=font, anchor="rm")
    step = next((s for s in (50, 100, 200, 500, 1000, 2000, 5000) if cmax / s <= 10), 10000)
    c = 0.0
    while c <= cmax + 1e-6:
        dr.text((X(c), h - B + 16), _ch(c).replace("km ", ""), fill=(74, 90, 95), font=font, anchor="mm")
        c += step
    gaps = sorted(b.chainage_m - a.chainage_m for a, b in zip(ok, ok[1:], strict=False))
    med = gaps[len(gaps) // 2] if gaps else 0
    runs: list[list[Item]] = []
    for i, x in enumerate(ok):
        if i == 0 or x.chainage_m - ok[i - 1].chainage_m > max(3 * med, 1):
            runs.append([])
        runs[-1].append(x)
    for r in runs:
        up = [(X(x.chainage_m), Y(x.width_m + 2 * (x.width_sigma_m or 0))) for x in r]
        lo = [(X(x.chainage_m), Y(max(0, x.width_m - 2 * (x.width_sigma_m or 0)))) for x in reversed(r)]
        if len(r) > 1:
            dr.polygon(up + lo, fill=(207, 228, 219))
            dr.line([(X(x.chainage_m), Y(x.width_m)) for x in r], fill=(10, 107, 78), width=2)
        else:
            dr.ellipse(
                [X(r[0].chainage_m) - 2, Y(r[0].width_m) - 2, X(r[0].chainage_m) + 2, Y(r[0].width_m) + 2],
                fill=(10, 107, 78),
            )
    for x in d.width:
        if x.width_m is None and x.chainage_m is not None:
            dr.line([(X(x.chainage_m), h - B), (X(x.chainage_m), h - B - 6)], fill=(138, 152, 147), width=2)
    dr.line([(L, h - B), (w - R, h - B)], fill=(30, 42, 47))
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def build(d: SurveyData, photos: list[Photo] | None = None, photo_note: str | None = None) -> Report:
    c = d.counts()
    synth = d.data_status == "synthetic"
    summary = [
        ("Survey", d.survey_id),
        ("Data status", "SYNTHETIC - generated by software, not a field result" if synth else d.data_status),
        ("Processing status", d.status),
        ("Capture", f"{d.capture_started_utc or NA} to {d.capture_ended_utc or NA} (UTC)"),
        ("Device", f"{d.device or NA}, capture app {d.capture_app_version or NA}"),
        ("Uploaded", f"{d.uploaded_at} by {d.uploaded_by or 'unknown'}"),
        ("Package SHA-256", d.package_sha256),
        ("Report generated", f"{d.generated_utc} (UTC)"),
        ("Record fingerprint", d.fingerprint()),
        (
            "Records",
            f"{c['segments']} road segments, {c['width_samples']} width samples ({c['width_samples_accepted']} accepted), "
            f"{c['defects']} defects, {c['assets']} roadside assets, {c['hazards']} hazards, "
            f"{c['assessments']} assessments, {c['recommendations']} recommendations, "
            f"{c['review_decisions']} review decisions",
        ),
    ]
    al = d.alignment
    if al:
        summ = al.get("summary") or {}
        lengths = summ.get("lengths_m") or {}
        length = [
            ("Road length (travelled path)", _f(al["length_m"], 1, "m")),
            ("Basis", "M04 smoothed geodesic length of the travelled path"),
            ("Raw GNSS path length", _f(lengths.get("raw_valid_fixes_geodesic_m"), 1, "m")),
            ("Chord length across GNSS gaps", _f(lengths.get("gap_chords_m"), 1, "m")),
            ("Alignment parts", str(len(al["lines"]))),
            ("Road segments", str(len(d.segments))),
            ("Alignment quality grade", str(summ.get("grade") or NA)),
            ("Length note", str(summ.get("length_note") or NA)),
        ]
    else:
        length = [
            ("Road length", f"{NA} (no road alignment stored: survey not processed or the alignment stage skipped)")
        ]

    ok = [x for x in d.width if x.width_m is not None]
    if ok:
        ws = [x.width_m for x in ok]
        p5, p95 = _quantiles(ws)
        sig = [x.width_sigma_m for x in ok if x.width_sigma_m is not None]
        width_stats = [
            ("Accepted / rejected samples", f"{len(ok)} / {len(d.width) - len(ok)}"),
            ("Minimum / median / maximum", f"{min(ws):.2f} / {statistics.median(ws):.2f} / {max(ws):.2f} m"),
            ("5th / 95th percentile", f"{p5:.2f} / {p95:.2f} m"),
            ("Median standard uncertainty", _f(statistics.median(sig), 2, "m") if sig else NA),
        ]
        width_note = (
            "Accepted samples with a band of plus or minus two standard uncertainties; grey marks are rejected samples."
        )
    else:
        width_stats = [("Width samples", f"{len(d.width)} stored, none accepted")]
        width_note = (
            "No carriageway width is available for this survey. Width needs the forward camera video with device and "
            "mount calibrations; it is reported as unavailable rather than estimated."
        )

    def pos(it: Item) -> str:
        return (
            f"{_f(it.position_sigma_m, 1, 'm')} / {_f(it.radius_95_m, 1, 'm')}"
            if it.position_sigma_m is not None
            else NA
        )

    defects = [
        [
            i.id,
            i.category,
            _ch(i.chainage_m),
            _pct(i.detection_confidence),
            i.severity or NA,
            i.inspection_priority or NA,
            pos(i),
            i.status or NA,
            VER[i.verification],
        ]
        for i in sorted(d.defects, key=lambda x: (x.chainage_m is None, x.chainage_m or 0))
    ]
    assets = [
        [i.id, i.category, _ch(i.chainage_m), pos(i), i.status or NA, VER[i.verification]]
        for i in sorted(d.assets, key=lambda x: (x.chainage_m is None, x.chainage_m or 0))
    ]
    hazards = [
        [
            i.id,
            i.category,
            _ch(i.chainage_m),
            _pct(i.detection_confidence),
            str(i.record.get("evidence_status") or NA),
            i.severity or NA,
            i.inspection_priority or i.record.get("review_priority_level") or NA,
            pos(i),
            VER[i.verification],
        ]
        for i in sorted(d.hazards, key=lambda x: (x.chainage_m is None, x.chainage_m or 0))
    ]
    priorities = [
        [
            a.get("inspection_priority_level", NA),
            _f(a.get("inspection_priority_score"), 1),
            a.get("hazard_type", NA),
            _ch(a.get("chainage_m")),
            a.get("severity_level", NA),
            _pct(a.get("measurement_confidence")),
            _pct(a.get("detection_confidence")),
            a.get("subject_id", NA),
        ]
        for a in sorted(d.assessments, key=lambda a: -(a.get("inspection_priority_score") or 0))
    ]
    recommendations = [
        [
            r.get("inspection_priority_level", NA),
            str(r.get("intervention", NA)).replace("_", " "),
            f"{_ch(r.get('chainage_start_m'))} to {_ch(r.get('chainage_end_m'))}"
            if r.get("chainage_start_m") is not None
            else NA,
            r.get("rule_id", NA),
            APPROVAL.get(r["approval_status"], r["approval_status"]),
            r["recommendation_id"],
        ]
        for r in d.recommendations
    ]

    uncertainty = []
    for name, items in (("Defects", d.defects), ("Roadside assets", d.assets), ("Hazards", d.hazards)):
        s = [i.position_sigma_m for i in items if i.position_sigma_m is not None]
        methods = sorted({i.uncertainty_method for i in items if i.uncertainty_method})
        uncertainty.append(
            [
                name,
                str(len(items)),
                str(len(s)),
                f"{min(s):.1f} / {statistics.median(s):.1f} / {max(s):.1f} m" if s else NA,
                f"{statistics.median(s) * 2.4477:.1f} m" if s else NA,
                ", ".join(methods) or NA,
            ]
        )
    wsig = [x.width_sigma_m for x in ok if x.width_sigma_m is not None]
    uncertainty.append(
        [
            "Width samples (width)",
            str(len(d.width)),
            str(len(wsig)),
            f"{min(wsig):.2f} / {statistics.median(wsig):.2f} / {max(wsig):.2f} m" if wsig else NA,
            "not applicable",
            "propagated width uncertainty (M08)" if wsig else NA,
        ]
    )

    verification = []
    for name, items in (
        ("Defects", d.defects),
        ("Roadside assets", d.assets),
        ("Hazards", d.hazards),
        ("Width samples", d.width),
    ):
        cnt = Counter(i.verification for i in items)
        verification.append([name, str(len(items))] + [str(cnt.get(k, 0)) for k in VER])
    rc = Counter(r["approval_status"] for r in d.recommendations)
    verification.append(
        [
            "Recommendations",
            str(len(d.recommendations)),
            str(rc.get("approved_by_engineer", 0)),
            str(rc.get("rejected_by_engineer", 0)),
            str(rc.get("needs_more_evidence", 0)),
            str(rc.get("pending_engineer_review", 0)),
        ]
    )
    reviews = [
        [
            r["at"][:19].replace("T", " "),
            r["layer"],
            r["target_id"],
            r["action"],
            f"{r['previous_status']} to {r['new_status']}",
            f"{r['reviewer'] or 'unknown'} ({r['reviewer_role']})",
            r["comment"] or "",
        ]
        for r in d.reviews
    ]

    limitations = list(LIMITATIONS)
    if synth:
        limitations.insert(
            0,
            "This survey is SYNTHETIC: every value in this report was produced from software-generated data and is not a field result.",
        )
    skipped = []
    if d.jobs:
        for st in d.jobs[0]["stages"]:
            if st.get("status") in ("skipped", "failed"):
                skipped.append([st["stage"], st["status"], st.get("reason") or ""])
    else:
        limitations.append("The survey has not been processed: no derived records exist yet.")
    flags = Counter(f for i in (*d.defects, *d.assets, *d.hazards, *d.width) for f in i.quality_flags)
    if flags:
        limitations.append(
            "Quality flags on records: " + ", ".join(f"{k} ({v})" for k, v in sorted(flags.items())) + "."
        )

    photos = photos or []
    if photo_note is None:
        n_frames = sum(1 for i in (*d.defects, *d.assets, *d.hazards) for e in i.evidence if e.kind == "video_frame")
        photo_note = (
            f"{len(photos)} photograph(s) included."
            if photos
            else "No supporting photographs: the records of this survey reference no video frames (for example IMU-only hazards)."
            if n_frames == 0
            else f"{n_frames} photograph(s) exist but are not included in this copy."
        )
    return Report(
        title=f"MARGATLAS survey report {d.survey_id}" + (" (SYNTHETIC)" if synth else ""),
        data=d,
        summary=summary,
        length=length,
        width_stats=width_stats,
        width_chart_png=width_chart(d),
        width_note=width_note,
        defects=defects,
        assets=assets,
        hazards=hazards,
        priorities=priorities,
        recommendations=recommendations,
        photos=photos,
        photo_note=photo_note,
        uncertainty=uncertainty,
        verification=verification,
        reviews=reviews,
        limitations=limitations,
        skipped_stages=skipped,
    )


HEAD = {
    "defects": [
        "Id",
        "Class",
        "Chainage",
        "Detection confidence",
        "Severity",
        "Priority",
        "Position σ / 95 %",
        "Status",
        "Verification",
    ],
    "assets": ["Id", "Class", "Chainage", "Position σ / 95 %", "Status", "Verification"],
    "hazards": [
        "Id",
        "Type",
        "Chainage",
        "Detection confidence",
        "Evidence",
        "Severity",
        "Priority",
        "Position σ / 95 %",
        "Verification",
    ],
    "priorities": [
        "Priority",
        "Score",
        "Hazard",
        "Chainage",
        "Severity",
        "Measurement confidence",
        "Detection confidence",
        "Subject",
    ],
    "recommendations": ["Priority", "Intervention", "Extent", "Rule", "Approval", "Id"],
    "uncertainty": ["Layer", "Records", "With position σ", "σ min / median / max", "Median 95 % radius", "Method"],
    "verification": ["Layer", "Records", "Verified / approved", "Rejected", "More evidence", "Unverified / pending"],
    "reviews": ["When (UTC)", "Layer", "Record", "Action", "Status change", "Reviewer", "Comment"],
    "skipped": ["Stage", "Status", "Reason"],
}

SECTIONS = [
    ("summary", "Survey summary"),
    ("length", "Road length"),
    ("width", "Width variation profile"),
    ("defects", "Defect inventory"),
    ("assets", "Asset inventory"),
    ("hazards", "Road safety hazards"),
    ("priorities", "Inspection priorities"),
    ("photos", "Supporting photographs"),
    ("uncertainty", "Measurement uncertainty"),
    ("verification", "Verification status"),
    ("limitations", "Technical limitations"),
]


# ---------------------------------------------------------------- HTML


def to_html(r: Report) -> str:
    def table(head, rows, empty):
        if not rows:
            return f"<p class='empty'>{escape(empty)}</p>"
        th = "".join(f"<th>{escape(h)}</th>" for h in head)
        trs = "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in row) + "</tr>" for row in rows)
        return f"<table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>"

    def kv(rows):
        return "<dl>" + "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in rows) + "</dl>"

    body = []
    synth = r.data.data_status == "synthetic"
    for key, title in SECTIONS:
        body.append(f"<section id='{key}'><h2>{escape(title)}</h2>")
        if key == "summary":
            body.append(kv(r.summary))
        elif key == "length":
            body.append(kv(r.length))
        elif key == "width":
            if r.width_chart_png:
                b64 = base64.b64encode(r.width_chart_png).decode()
                body.append(
                    f"<img class='chart' alt='Carriageway width against chainage' src='data:image/png;base64,{b64}'/>"
                )
            body.append(f"<p class='note'>{escape(r.width_note)}</p>" + kv(r.width_stats))
        elif key in ("defects", "assets", "hazards"):
            body.append(
                table(
                    HEAD[key], getattr(r, key), f"No {title.lower().replace(' inventory', 's')} stored for this survey."
                )
            )
        elif key == "priorities":
            body.append(
                "<h3>Recommendations</h3>" + table(HEAD["recommendations"], r.recommendations, "No recommendations.")
            )
            body.append(
                "<h3>Assessed hazards, highest priority first</h3>"
                + table(HEAD["priorities"], r.priorities, "No assessments.")
            )
        elif key == "photos":
            body.append(f"<p class='note'>{escape(r.photo_note)}</p>")
            for p in r.photos:
                b64 = base64.b64encode(p.jpeg).decode()
                body.append(
                    f"<figure><img src='data:image/jpeg;base64,{b64}' alt='{escape(p.caption)}'/><figcaption>{escape(p.caption)}</figcaption></figure>"
                )
        elif key == "uncertainty":
            body.append(table(HEAD["uncertainty"], r.uncertainty, ""))
            body.append(
                "<p class='note'>σ is the 1-sigma position uncertainty per axis; the 95 % radius is 2.45 σ. Detection confidence is a belief that the object exists and is not a position accuracy.</p>"
            )
        elif key == "verification":
            body.append(table(HEAD["verification"], r.verification, ""))
            body.append(
                "<h3>Review decisions</h3>" + table(HEAD["reviews"], r.reviews, "No review decisions recorded.")
            )
        elif key == "limitations":
            body.append("<ul>" + "".join(f"<li>{escape(x)}</li>" for x in r.limitations) + "</ul>")
            if r.skipped_stages:
                body.append(
                    "<h3>Processing stages not run (latest job)</h3>" + table(HEAD["skipped"], r.skipped_stages, "")
                )
        body.append("</section>")
    band = (
        "<p class='synthetic'>SYNTHETIC DATA: generated by software for development and testing. Not a field result.</p>"
        if synth
        else ""
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="margatlas-fingerprint" content="{r.data.fingerprint()}"><title>{escape(r.title)}</title>
<style>
body{{font-family:"Public Sans",system-ui,sans-serif;color:#1e2a2f;max-width:1100px;margin:2rem auto;padding:0 1rem;line-height:1.45}}
h1{{border-bottom:4px solid #edb400;padding-bottom:.4rem}} h2{{color:#0a6b4e;margin-top:2rem}}
table{{border-collapse:collapse;width:100%;font-size:.85rem;margin:.5rem 0}} th,td{{border:1px solid #d3dbd8;padding:.3rem .45rem;text-align:left;vertical-align:top}}
th{{background:#f1f5f3}} dl{{display:grid;grid-template-columns:14rem 1fr;gap:.25rem .8rem}} dt{{color:#4a5a5f}} dd{{margin:0;word-break:break-all}}
.synthetic{{background:#6a4fa0;color:#fff;padding:.5rem .8rem;font-weight:600}} .note,.empty{{color:#4a5a5f}}
img.chart{{width:100%;border:1px solid #d3dbd8}} figure img{{max-width:100%}} @media print{{section{{break-inside:avoid-page}}}}
</style></head><body><h1>{escape(r.title)}</h1>{band}{"".join(body)}
<footer><p class='note'>Generated by margatlas.exports (M16) from the database records; fingerprint {r.data.fingerprint()}.</p></footer></body></html>"""


# ---------------------------------------------------------------- PDF


def to_pdf(r: Report) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=r.title,
        author="MARGATLAS",
        subject=f"fingerprint {r.data.fingerprint()}",
    )
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=8.5, leading=11, alignment=TA_LEFT)
    cell = ParagraphStyle("c", parent=body, fontSize=7.2, leading=9, wordWrap="CJK")
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], textColor=colors.HexColor("#1e2a2f"))
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], textColor=colors.HexColor("#0a6b4e"), keepWithNext=1)
    h3 = ParagraphStyle("h3", parent=ss["Heading3"], keepWithNext=1)
    width = landscape(A4)[0] - 28 * mm

    def P(t, st=body):
        return Paragraph(escape(str(t)), st)

    def table(head, rows, empty):
        if not rows:
            return [P(empty)]
        data = [[P(h, cell) for h in head]] + [[P(c, cell) for c in row] for row in rows]
        t = Table(data, repeatRows=1, colWidths=[width / len(head)] * len(head))
        t.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#b9c4c0")),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        return [t]

    def kv(rows):
        t = Table([[P(k, cell), P(v, cell)] for k, v in rows], colWidths=[55 * mm, width - 55 * mm])
        t.setStyle(
            TableStyle(
                [("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#d3dbd8")), ("VALIGN", (0, 0), (-1, -1), "TOP")]
            )
        )
        return [t]

    story = [P(r.title, h1)]
    if r.data.data_status == "synthetic":
        t = Table(
            [
                [
                    P(
                        "SYNTHETIC DATA: generated by software for development and testing. Not a field result.",
                        ParagraphStyle("s", parent=body, textColor=colors.white),
                    )
                ]
            ],
            colWidths=[width],
        )
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#6a4fa0"))]))
        story += [t]
    for key, title in SECTIONS:
        story.append(P(title, h2))
        if key == "summary":
            story += kv(r.summary)
        elif key == "length":
            story += kv(r.length)
        elif key == "width":
            if r.width_chart_png:
                story.append(Image(io.BytesIO(r.width_chart_png), width=width, height=width * 0.26))
            story += [P(r.width_note), Spacer(1, 3)] + kv(r.width_stats)
        elif key in ("defects", "assets", "hazards"):
            story += table(
                HEAD[key], getattr(r, key), f"No {title.lower().replace(' inventory', 's')} stored for this survey."
            )
        elif key == "priorities":
            story += [P("Recommendations", h3)] + table(
                HEAD["recommendations"], r.recommendations, "No recommendations."
            )
            story += [P("Assessed hazards, highest priority first", h3)] + table(
                HEAD["priorities"], r.priorities, "No assessments."
            )
        elif key == "photos":
            story.append(P(r.photo_note))
            for p in r.photos:
                img = Image(io.BytesIO(p.jpeg))
                scale = min(120 * mm / img.drawWidth, 80 * mm / img.drawHeight)
                img.drawWidth, img.drawHeight = img.drawWidth * scale, img.drawHeight * scale
                story.append(KeepTogether([img, P(p.caption, cell), Spacer(1, 4)]))
        elif key == "uncertainty":
            story += table(HEAD["uncertainty"], r.uncertainty, "")
            story.append(
                P(
                    "σ is the 1-sigma position uncertainty per axis; the 95 % radius is 2.45 σ. Detection confidence is a belief that the object exists and is not a position accuracy."
                )
            )
        elif key == "verification":
            story += table(HEAD["verification"], r.verification, "")
            story += [P("Review decisions", h3)] + table(HEAD["reviews"], r.reviews, "No review decisions recorded.")
        elif key == "limitations":
            story += [P("• " + x) for x in r.limitations]
            if r.skipped_stages:
                story += [P("Processing stages not run (latest job)", h3)] + table(
                    HEAD["skipped"], r.skipped_stages, ""
                )

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawString(14 * mm, 8 * mm, f"{r.title} | fingerprint {r.data.fingerprint()[:16]} | page {d.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
