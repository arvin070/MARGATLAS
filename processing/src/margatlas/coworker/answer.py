"""Compose answers from tool results (templates only) and check that they are grounded.

Every number written into an answer goes through :meth:`Writer.n`, which records it; :func:`verify` then extracts
every number from the final text and rejects the answer if any number is neither recorded from the tool result nor
part of an identifier or citation. Record ids are only those returned by the tool. User-entered text from records
(comments) is quoted and marked as such, never interpreted.
"""

from __future__ import annotations

import re

from .tools import ToolResult

NUM = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")
ID = re.compile(
    r"\b(?:svy|hzd|hza|irec|obj|wid|ctx|mev|rseg|evd|rev|run)_[0-9A-HJKMNP-TV-Z]{26}\b|\[C\d+\]|\bP[1-4]\b|\bM\d{2}\b|\bR-[A-Z0-9-]+\b|95 %|1σ|km \d+\+\d{3}"
)


class Writer:
    def __init__(self, res: ToolResult):
        self.res = res
        self.lines: list[str] = []
        self.allowed: set[str] = set()

    def n(self, v, digits: int = 1, unit: str = "") -> str:
        if v is None:
            return "not available"
        if isinstance(v, int) and not isinstance(v, bool):
            s = str(v)
        else:
            s = f"{float(v):.{digits}f}"
        self.allowed.add(s)
        return s + (f" {unit}" if unit else "")

    def rec(self, text) -> str:
        """Text that comes from the database or from the tool itself (not composed here): its numbers are grounded."""
        text = "" if text is None else str(text)
        self.allowed.update(m.lstrip("-") for m in NUM.findall(text))
        self.allowed.update(NUM.findall(text))
        return text

    def pct(self, v) -> str:
        return "not available" if v is None else self.n(round(float(v) * 100), unit="%")

    def ch(self, m) -> str:
        if m is None:
            return "chainage not available"
        km, rest = int(m // 1000), int(round(m - (m // 1000) * 1000))
        if rest == 1000:
            km, rest = km + 1, 0
        return f"km {km}+{rest:03d}"

    def add(self, s: str = "") -> None:
        self.lines.append(s)

    def text(self) -> str:
        return "\n".join(self.lines)


def _caveats(w: Writer, res: ToolResult) -> None:
    if "synthetic" in res.data_status:
        w.add(TA["synthetic"] if res.language == "ta" else
              "> These records come from **SYNTHETIC** surveys (software-generated test data), not field measurements.")  # fmt: skip
    if res.language == "ta" and res.tool in SAFETY_ANSWERS:
        w.add(f"- {TA['disclaimer']}")
    for n in res.notes:
        w.add(f"- {w.rec(n)}")


def compose(res: ToolResult) -> str:
    return compose_with_values(res)[0]


def compose_with_values(res: ToolResult) -> tuple[str, set[str]]:
    """(answer, the set of numeric strings the answer was allowed to use, all taken from the tool result)."""
    w = Writer(res)
    t = res.tool
    if (
        res.empty_reason
        and not res.rows
        and (not res.facts or t not in ("explain_recommendation", "draft_inspection_report"))
    ):
        w.add(f"{TA['no_match'] if res.language == 'ta' else 'No matching records'}: {w.rec(res.empty_reason)}.")
        _caveats(w, res)
        return _finish(w)
    if t == "urgent_inspection" and res.language == "ta":
        w.add(f"அவசர ஆய்வு தேவைப்படும் {w.n(res.facts['assessments'])} மதிப்பீடுகள் "
              f"({w.n(res.facts['segments'])} சாலைப் பகுதிகள், முன்னுரிமை {'/'.join(res.params['levels'])}):")  # fmt: skip
        w.add("")
        for r in res.rows:
            w.add(f"- **{r['priority']}** (மதிப்பெண் {w.n(r['score'])}), {r['hazard_type'].replace('_', ' ')} இடம் "
                  f"{w.ch(r['chainage_m'])}: தீவிரம் {r['severity']}, "
                  f"{'பொறியாளர் உறுதிசெய்தது' if r['verification'] == 'engineer_confirmed' else 'சரிபார்க்கப்படவில்லை'} "
                  f"[{r['citation']}]" + (f" [{r['hazard_citation']}]" if r.get("hazard_citation") else ""))  # fmt: skip
    elif t == "urgent_inspection":
        w.add(
            f"{w.n(res.facts['assessments'])} assessed item(s) at inspection priority {'/'.join(res.params['levels'])} on "
            f"{w.n(res.facts['segments'])} road segment(s)"
            + (
                f" (showing the first {w.n(len(res.rows))} of {w.n(res.facts['total_matching'])})"
                if res.facts["total_matching"] > len(res.rows)
                else ""
            )
            + ":"
        )
        w.add("")
        for r in res.rows:
            w.add(
                f"- **{r['priority']}** (score {w.n(r['score'])}), {r['hazard_type'].replace('_', ' ')} at {w.ch(r['chainage_m'])}, "
                f"segment {r['road_segment_id'] or 'not available'}: severity {r['severity']}, measurement confidence "
                f"{w.pct(r['measurement_confidence'])}, detection confidence {w.pct(r['detection_confidence'])}, "
                f"{'engineer confirmed' if r['verification'] == 'engineer_confirmed' else 'not verified'} [{r['citation']}]"
                + (f" [{r['hazard_citation']}]" if r.get("hazard_citation") else "")
            )
    elif t == "narrow_carriageways":
        w.add(
            f"{w.n(res.facts['narrow_sections'])} narrow section(s)"
            + (
                f" and {w.n(res.facts['width_samples_below'])} width sample(s) below {w.n(res.params['max_width_m'], 2, 'm')}"
                if res.params.get("max_width_m")
                else ""
            )
            + ":"
        )
        w.add("")
        for r in res.rows:
            if r["kind"] == "width sample":
                w.add(
                    f"- width {w.n(r['width_m'], 2, 'm')} ± {w.n(r['width_sigma_m'], 2, 'm')} at {w.ch(r['chainage_m'])} [{r['citation']}]"
                )
            else:
                w.add(
                    f"- {r['hazard_type'].replace('_', ' ')} at {w.ch(r['chainage_m'])}, measured width "
                    f"{w.n(r['width_m'], 2, 'm')}, detection confidence {w.pct(r['detection_confidence'])}, position "
                    f"{w.rec(r['position']) or 'not available'}, review: {r['review_status']} [{r['citation']}]"
                )
    elif t == "hazards_near_context":
        w.add(
            f"{w.n(res.facts['hazards_within'])} hazard record(s) within {w.n(res.params['radius_m'], 0, 'm')} of "
            f"{w.n(res.facts['places'])} known {res.params['kind'].replace('_', ' ')} location(s):"
        )
        w.add("")
        for r in res.rows:
            unc = f" (± {w.n(r['distance_uncertainty_m'], 1, 'm')} at 95 %)" if r["distance_uncertainty_m"] else ""
            w.add(
                f"- {r['hazard_type'].replace('_', ' ')} {w.n(r['distance_m'], 1, 'm')}{unc} from {r['place']} [{r['place_citation']}] "
                f"at {w.ch(r['chainage_m'])}, detection confidence {w.pct(r['detection_confidence'])}, review: {r['review_status']} [{r['citation']}]"
            )
        w.add("")
        w.add("Location basis: " + w.rec("; ".join(sorted({r["place_basis"] for r in res.rows}))) + ".")
    elif t == "damaged_shoulders":
        w.add(f"{w.n(res.facts['sections'])} section(s) assessed with shoulder or road-edge problems:")
        w.add("")
        for r in res.rows:
            w.add(
                f"- {r['category'].replace('_', ' ')} ({r['hazard_type'].replace('_', ' ')}) at {w.ch(r['chainage_m'])}: severity "
                f"{r['severity']}, measurement confidence {w.pct(r['measurement_confidence'])}, priority {r['priority']}, "
                f"{'engineer confirmed' if r['verification'] == 'engineer_confirmed' else 'not verified'} [{r['citation']}]"
            )
    elif t == "new_hazards_since_previous":
        f = res.facts
        w.add(
            f"Compared with the previous survey {f['previous_survey_id']} (alignment {f['alignment']}, overlap "
            f"{w.pct(f['overlap_fraction'])}): {w.n(f['new'])} hazard location(s) are new."
        )
        w.add("")
        for r in res.rows:
            label = {
                "new_location": "new",
                "first_observed_no_prior_coverage": "first observed (earlier survey could not have seen it)",
                "ambiguous_no_unique_match": "ambiguous (no unique match)",
            }[r["status"]]
            w.add(
                f"- {label}: {r['hazard_type'].replace('_', ' ')} at reference {w.ch(r['reference_chainage_m'])}, position "
                f"{w.rec(r['position']) or 'not available'} [{r['citation']}]"
            )
    elif t == "draft_inspection_report":
        f = res.facts
        w.add(f"## DRAFT inspection report: survey {f['survey_id']}")
        w.add("")
        w.add("*Draft for engineer review. It approves nothing; site inspection decides.*")
        w.add("")
        w.add(f"**Items for inspection** ({w.n(f['assessed_items'])}, priority P1 to P3):")
        for r in res.rows:
            w.add(
                f"- {r['priority']}: {r['hazard_type'].replace('_', ' ')} at {w.ch(r['chainage_m'])}, severity {r['severity']} "
                f"(measurement confidence {w.pct(r['measurement_confidence'])}) [{r['citation']}]"
                + (f" [{r['hazard_citation']}]" if r.get("hazard_citation") else "")
            )
        if not res.rows:
            w.add("- none recorded")
        w.add("")
        w.add(f"**Recommendations** ({w.n(len(f['recommendations']))}):")
        for r in f["recommendations"]:
            extent = (
                f" {w.ch(r['chainage_start_m'])} to {w.ch(r['chainage_end_m'])}"
                if r["chainage_start_m"] is not None
                else ""
            )
            w.add(
                f"- {r['intervention'].replace('_', ' ')}{extent}, rule {r['rule_id']}, status: {r['approval_status'].replace('_', ' ')} [{r['citation']}]"
            )
        if not f["recommendations"]:
            w.add("- none recorded")
        w.add("")
        w.add(
            "**Inspector checklist:** verify each item on site; record decisions in the dashboard; attach photographs."
        )
    elif t == "explain_recommendation":
        if res.empty_reason:
            w.add(f"No matching records: {w.rec(res.empty_reason)}.")
            return _finish(w)
        f = res.facts
        w.add(
            f"Recommendation **{f['intervention'].replace('_', ' ')}** [{f['citation']}], priority {f['priority']}, status "
            f"**{f['approval_status'].replace('_', ' ')}**"
            + (
                f", {w.ch(f['chainage_start_m'])} to {w.ch(f['chainage_end_m'])}"
                if f["chainage_start_m"] is not None
                else ""
            )
            + "."
        )
        w.add("")
        w.add(f"**Rule {f['rule_id']}:** {w.rec(f['rationale'])}.")
        w.add("")
        w.add("**Evidence:**")
        for r in res.rows:
            if r["kind"] == "assessment":
                w.add(
                    f"- assessment: {r['hazard_type'].replace('_', ' ')} at {w.ch(r['chainage_m'])}, severity {r['severity']}, measurement "
                    f"confidence {w.pct(r['measurement_confidence'])}, detection confidence {w.pct(r['detection_confidence'])}, "
                    f"rules {w.rec(', '.join(r['rules'] or []))}, {r['verification'].replace('_', ' ')} [{r['citation']}]"
                )
            else:
                w.add(
                    f"- hazard record: {r['hazard_type'].replace('_', ' ')} at {w.ch(r['chainage_m'])}, {r['evidence_status'] or 'evidence status not available'}, "
                    f"detection confidence {w.pct(r['detection_confidence'])}, position {w.rec(r['position']) or 'not available'}, "
                    f"review: {r['review_status']} [{r['citation']}]"
                )
        if f["decisions"]:
            w.add("")
            w.add("**Engineer decisions:**")
            for d in f["decisions"]:
                w.add(
                    f"- {w.rec(d['at'])}: {d['action']} by {d['by']} ({d['role']}) → {d['new_status'].replace('_', ' ')}"
                )
                if d["comment"]:
                    w.add(f"  > comment (user-entered text, quoted): {w.rec(repr(d['comment']))}")
        w.add("")
        for c in f["constraints"]:
            w.add(f"- {w.rec(c)}")
    elif t == "list_surveys":
        w.add(f"{w.n(len(res.rows))} survey(s) you may read:")
        for r in res.rows:
            w.add(
                f"- {r['survey_id']}: {r['status']}, {r['data_status']}, captured {w.rec(r['capture_started_utc']) or 'date not available'} [{r['citation']}]"
            )
    elif t in SAFETY_ANSWERS:
        SAFETY_ANSWERS[t](w, res)
    w.add("")
    _caveats(w, res)
    return _finish(w)


# ---------------------------------------------------------------- M25 answers (English and Tamil)
# Tamil wording written for MARGATLAS; it has not been reviewed by a native-speaker engineer (docs/SAFETY.md).
TA = {
    "no_match": "பொருந்தும் பதிவுகள் இல்லை",
    "synthetic": "> இந்தப் பதிவுகள் **செயற்கை (SYNTHETIC)** ஆய்வுகளிலிருந்து வந்தவை; களத்தில் எடுத்த அளவீடுகள் அல்ல.",
    "disclaimer": "இவை ஆய்வுக்கான திரையிடல் குறிகாட்டிகள் மட்டுமே; அதிகாரப்பூர்வ சாலைப் பாதுகாப்பு மதிப்பீடோ விபத்து "
    "நிகழ்தகவோ அல்ல. எல்லாப் பரிந்துரைகளும் பொறியாளர் ஒப்புதலுக்கு உட்பட்டவை.",
    "two_wheeler_hazards": "இருசக்கர வாகன ஓட்டிகளுக்குத் தொடர்புடைய {n} ஆபத்துகள் (திரையிடல் முன்னுரிமைப்படி):",
    "pedestrian_review_locations": "பாதசாரி உள்கட்டமைப்பு மறுஆய்வு தேவைப்படக்கூடிய {n} இடங்கள்:",
    "explain_priority": "ஆய்வு முன்னுரிமைக்கான காரணம் (பெயரிடப்பட்ட காரணிகளின் கூட்டுத்தொகை):",
    "changes_since_previous": "முந்தைய ஆய்வு {prev} உடன் ஒப்பிடும்போது:",
    "maintenance_inspection_report": "பராமரிப்பு ஆய்வு அறிக்கை (வரைவு, பொறியாளர் மறுஆய்வுக்கு):",
    "priority": "முன்னுரிமை", "score": "மதிப்பெண்", "severity": "தீவிரம்", "at": "இடம்",
    "unverified": "சரிபார்க்கப்படவில்லை", "confirmed": "பொறியாளர் உறுதிசெய்தது",
    "new": "புதியது", "persistent": "தொடர்ந்து உள்ளது", "possibly_persistent": "தொடர்ந்து இருக்கலாம் (உறுதியற்ற பொருத்தம்)",
    "first_observed": "முதன்முறையாகக் காணப்பட்டது (முந்தைய ஆய்வு இங்கு பார்க்கவில்லை)",
    "potentially_resolved": "சரிசெய்யப்பட்டிருக்கலாம் (தள சரிபார்ப்பு தேவை)",
    "not_generated": "உருவாக்கப்படவில்லை",
}  # fmt: skip
EN = {
    "two_wheeler_hazards": "{n} hazard(s) relevant to two-wheeler riders (by screening priority):",
    "pedestrian_review_locations": "{n} location(s) that may need pedestrian infrastructure review:",
    "explain_priority": "Why these items got their inspection priority (the score is the sum of the named factors):",
    "changes_since_previous": "Compared with the previous survey {prev}:",
    "maintenance_inspection_report": "Maintenance inspection report (DRAFT for engineer review):",
    "priority": "priority", "score": "score", "severity": "severity", "at": "at",
    "unverified": "not verified", "confirmed": "engineer confirmed",
    "new": "new", "persistent": "persistent", "possibly_persistent": "possibly persistent (uncertain match)",
    "first_observed": "first observed (the earlier survey did not cover it)",
    "potentially_resolved": "potentially resolved (site verification required)", "not_generated": "not generated",
}  # fmt: skip


def _L(res) -> dict:  # noqa: N802
    return TA if res.language == "ta" else EN


def _item(w: Writer, r: dict, L: dict) -> str:  # noqa: N803
    ver = L["confirmed"] if r.get("engineer_status") in ("confirmed", "corrected") else L["unverified"]
    s = (f"- **{r['level']}** ({L['score']} {w.n(r['score'])}), {r['category_label']} {L['at']} {w.ch(r['chainage_m'])}: "
         f"{L['severity']} {r['severity']}, M24 {r['verification'].replace('_', ' ')}, {ver} [{r['citation']}]"
         + (f" [{r['hazard_citation']}]" if r.get("hazard_citation") else ""))  # fmt: skip
    for n in r.get("near", []):
        s += f"; {n['kind'].replace('_', ' ')} '{w.rec(n['name'])}' {w.n(n['distance_m'])} m [{n['citation']}]"
    return s


def _a_list(w: Writer, res) -> None:
    L = _L(res)  # noqa: N806
    w.add(L[res.tool].format(n=w.n(len(res.rows))))
    w.add("")
    for r in res.rows:
        w.add(_item(w, r, L) + (f" — {w.rec(r['why'])}" if r.get("why") else ""))


def _a_explain(w: Writer, res) -> None:
    L = _L(res)  # noqa: N806
    w.add(L["explain_priority"])
    for r in res.rows:
        w.add("")
        w.add(_item(w, r, L))
        for f in r["factors"]:
            sign = "+" if f["contribution"] >= 0 else ""  # a discount (F4) is negative and shown as such
            w.add(f"  - {f['factor'].replace('_', ' ')}: {sign}{w.n(f['contribution'])} — {w.rec(f['explanation'])}")


def _a_changes(w: Writer, res) -> None:
    L = _L(res)  # noqa: N806
    w.add(L["changes_since_previous"].format(prev=res.facts["previous_survey_id"]))
    w.add("")
    for r in res.rows:
        st = L.get(r["history"], r["history"])
        if r["history"] == "potentially_resolved":
            w.add(
                f"- {st}: {r['category_label'].replace('_', ' ')} {L['at']} {w.ch(r['chainage_m'])} [{r['citation']}]"
            )
        else:
            mc = f" ({w.rec(r['match_class'])})" if r.get("match_class") else ""
            w.add(f"- {st}{mc}: " + _item(w, r, L)[2:])


def _a_report(w: Writer, res) -> None:
    L = _L(res)  # noqa: N806
    w.add(L["maintenance_inspection_report"])
    for r in res.rows:
        w.add("")
        if not r["generated"]:
            w.add(f"**{r['category'].replace('_', ' ')}**: {L['not_generated']} — {w.rec(r['reason'])}")
            continue
        w.add(f"**{r['category'].replace('_', ' ')}** ({w.n(r['total'])}):")
        for it in r["items"]:
            w.add(_item(w, it, L) + f" — {w.rec(it['why'])}")
    w.add("")
    w.add(
        "Not assessed (no validated evidence source): "
        + ", ".join(c.replace("_", " ") for c in res.facts["not_assessed"])
    )


SAFETY_ANSWERS = {
    "two_wheeler_hazards": _a_list,
    "pedestrian_review_locations": _a_list,
    "explain_priority": _a_explain,
    "changes_since_previous": _a_changes,
    "maintenance_inspection_report": _a_report,
}


def _finish(w: Writer) -> tuple[str, set[str]]:
    text = w.text().strip()
    bad = ungrounded_numbers(text, w.allowed)
    if bad:  # never show an answer with a number that did not come from the records
        raise UngroundedAnswer(bad)
    return text, set(w.allowed)


class UngroundedAnswer(Exception):
    def __init__(self, numbers):
        super().__init__(f"ungrounded numbers in answer: {numbers}")
        self.numbers = numbers


def ungrounded_numbers(text: str, allowed: set[str]) -> list[str]:
    stripped = ID.sub(" ", text)
    stripped = re.sub(r"\d{4}-\d{2}-\d{2}(T[\d:.]+Z?)?", " ", stripped)  # dates from records
    return [m for m in NUM.findall(stripped) if m not in allowed and m.lstrip("-") not in allowed]
