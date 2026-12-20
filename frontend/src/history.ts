// M17 labels and grouping for the history page (pure, unit-tested). Every label describes what the surveys show;
// none states that a defect was repaired unless an engineer recorded it.
import type { HistoryRecord } from "./types";

export type Tone = "same" | "change" | "attention" | "unknown" | "engineer";

export const STATUS: Record<string, { label: string; tone: Tone; hint: string }> = {
  persistent: { label: "Persistent", tone: "same", hint: "Matched in both surveys (confirmed or probable match)." },
  possibly_persistent: { label: "Possibly persistent", tone: "unknown", hint: "Only an uncertain match was found." },
  new: { label: "New", tone: "change", hint: "Seen only in the later survey, where the earlier survey also looked with detection enabled." },
  first_observed_no_prior_coverage: {
    label: "First observed",
    tone: "unknown",
    hint: "Seen only in the later survey; the earlier survey could not have seen it, so it is not called new.",
  },
  potentially_repaired: {
    label: "Potentially repaired: verify on site",
    tone: "attention",
    hint: "Not detected by the later survey although it passed with detection enabled. A missing detection is not proof of repair.",
  },
  repair_confirmed_by_engineer: { label: "Repair confirmed by engineer", tone: "engineer", hint: "Recorded by an engineer." },
  repair_not_confirmed_by_engineer: { label: "Repair not confirmed by engineer", tone: "engineer", hint: "An engineer checked and did not confirm a repair." },
  not_redetected_outside_coverage: { label: "Not judged: outside later survey", tone: "unknown", hint: "The later survey did not pass this location." },
  not_redetected_no_detection_run: { label: "Not judged: no detection run", tone: "unknown", hint: "The later survey did not run detection for this layer." },
  ambiguous_no_unique_match: { label: "Ambiguous", tone: "unknown", hint: "A candidate was within range but could not be paired uniquely." },
  excluded_rejected_by_engineer: { label: "Excluded (rejected detection)", tone: "unknown", hint: "An engineer rejected this record as a false detection." },
  present_in_both: { label: "Present in both", tone: "same", hint: "Matched in both surveys." },
  possibly_same: { label: "Possibly the same", tone: "unknown", hint: "Only an uncertain match was found." },
  newly_observed: { label: "Newly observed", tone: "change", hint: "Seen only in the later survey, inside earlier coverage." },
  not_redetected: { label: "Not re-detected", tone: "unknown", hint: "Asset absence is never inferred from a missing detection." },
  recurring: { label: "Recurring", tone: "change", hint: "A hazard at this location in both surveys." },
  possibly_recurring: { label: "Possibly recurring", tone: "unknown", hint: "Only an uncertain match was found." },
  new_location: { label: "New location", tone: "change", hint: "Hazard only in the later survey, inside earlier coverage." },
  not_recurring: { label: "Not recurring", tone: "same", hint: "Not seen again by the later survey at this location." },
  not_recurring_outside_coverage: { label: "Not judged: outside later survey", tone: "unknown", hint: "The later survey did not pass here." },
  not_recurring_no_detection_run: { label: "Not judged: no hazard run", tone: "unknown", hint: "The later survey has no hazard stage." },
};

export function statusInfo(s: string) {
  return STATUS[s] ?? { label: s.replace(/_/g, " "), tone: "unknown" as Tone, hint: "" };
}

export const MATCH_LABEL: Record<string, string> = {
  confirmed: "Confirmed match",
  probable: "Probable match",
  uncertain: "Uncertain match",
};

/** Order records for the tables: what needs an engineer first, then changes, then unchanged, then not judged. */
const TONE_ORDER: Record<Tone, number> = { attention: 0, change: 1, engineer: 2, same: 3, unknown: 4 };

export function sortRecords(rs: HistoryRecord[]): HistoryRecord[] {
  return [...rs].sort(
    (a, b) =>
      TONE_ORDER[statusInfo(a.status).tone] - TONE_ORDER[statusInfo(b.status).tone] ||
      (a.reference_chainage_m ?? Infinity) - (b.reference_chainage_m ?? Infinity),
  );
}

/** One row per physical item: matched pairs merged, unmatched records alone. */
export function pairRows(rs: HistoryRecord[]): { ref: HistoryRecord | null; cmp: HistoryRecord | null }[] {
  const cmpById = new Map(rs.filter((r) => r.survey === "compared").map((r) => [r.record_id, r]));
  const used = new Set<string>();
  const rows: { ref: HistoryRecord | null; cmp: HistoryRecord | null }[] = [];
  for (const r of sortRecords(rs.filter((x) => x.survey === "reference"))) {
    const c = r.matched_record_id ? cmpById.get(r.matched_record_id) ?? null : null;
    if (c) used.add(c.record_id);
    rows.push({ ref: r, cmp: c });
  }
  for (const c of sortRecords(rs.filter((x) => x.survey === "compared"))) if (!used.has(c.record_id)) rows.push({ ref: null, cmp: c });
  return rows;
}
