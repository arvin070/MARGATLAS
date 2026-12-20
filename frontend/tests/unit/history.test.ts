import { describe, expect, it } from "vitest";
import { STATUS, pairRows, sortRecords, statusInfo } from "../../src/history";
import type { HistoryRecord } from "../../src/types";

const r = (id: string, survey: "reference" | "compared", status: string, ch: number | null, matched: string | null = null): HistoryRecord => ({
  layer: "defects",
  survey,
  record_id: id,
  category: "pothole",
  status,
  match_class: matched ? "probable" : null,
  matched_record_id: matched,
  reference_chainage_m: ch,
  lon: null,
  lat: null,
  position_sigma_m: 1.5,
  verification: "unverified",
  notes: [],
});

describe("history labels", () => {
  it("never calls a defect repaired unless an engineer recorded it", () => {
    for (const [k, v] of Object.entries(STATUS)) {
      if (/repaired/i.test(v.label) && !k.includes("engineer")) {
        expect(v.label).toMatch(/potentially/i);
        expect(v.label).toMatch(/verify/i);
      }
    }
    expect(statusInfo("repair_confirmed_by_engineer").tone).toBe("engineer");
  });
  it("falls back to a readable label for unknown statuses", () => {
    expect(statusInfo("something_new")).toMatchObject({ label: "something new", tone: "unknown" });
  });
  it("orders attention first, then changes, then unchanged, then not judged", () => {
    const s = sortRecords([
      r("a", "reference", "persistent", 10),
      r("b", "reference", "not_redetected_outside_coverage", 5),
      r("c", "reference", "potentially_repaired", 50),
      r("d", "compared", "new", 20),
    ]).map((x) => x.record_id);
    expect(s).toEqual(["c", "d", "a", "b"]);
  });
  it("pairs matched records into one row and keeps unmatched ones alone", () => {
    const rows = pairRows([
      r("a", "reference", "persistent", 10, "x"),
      r("x", "compared", "persistent", 10, "a"),
      r("b", "reference", "potentially_repaired", 30),
      r("y", "compared", "new", 40),
    ]);
    expect(rows.map((p) => [p.ref?.record_id ?? null, p.cmp?.record_id ?? null])).toEqual([
      ["b", null],
      ["a", "x"],
      [null, "y"],
    ]);
  });
});
