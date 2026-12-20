import { describe, expect, it } from "vitest";
import { exportMeta, toCsv } from "../../src/download";
import { chainage, humanise, metres, percent, radius95 } from "../../src/format";
import {
  DEFAULT_FILTERS,
  applyFilters,
  boundsOf,
  chainageTicks,
  groundRadiusExpression,
  metresPerPixelZ0,
  scale,
  toMapFeatures,
} from "../../src/mapdata";
import { available, originOf, verificationOf } from "../../src/provenance";
import type { Assessment, PointFeature } from "../../src/types";

const pf = (id: string, over: Partial<PointFeature["properties"]> = {}, located = true): PointFeature => ({
  type: "Feature",
  geometry: located ? { type: "Point", coordinates: [80.2, 13.0] } : null,
  properties: {
    id,
    survey_id: "svy",
    run_id: "run",
    position_sigma_m: 2,
    survey_data_status: "recorded",
    record_data_status: "inferred",
    hazard_type: "pothole",
    detection_confidence: 0.7,
    review_status: "unreviewed",
    review_priority_level: "P3",
    chainage_m: 10,
    ...over,
  },
});

describe("provenance", () => {
  it("classifies origin; synthetic wins over everything", () => {
    expect(originOf("recorded", "inferred")).toBe("real");
    expect(originOf("synthetic", "inferred")).toBe("synthetic");
    expect(originOf("recorded", "synthetic")).toBe("synthetic");
    expect(originOf(null, null)).toBe("unknown");
    expect(originOf("inferred", undefined)).toBe("unknown");
  });
  it("maps review and approval statuses", () => {
    expect(verificationOf("confirmed")).toBe("verified");
    expect(verificationOf("corrected")).toBe("verified");
    expect(verificationOf("approved_by_engineer")).toBe("verified");
    expect(verificationOf("rejected_by_engineer")).toBe("rejected");
    expect(verificationOf("needs_more_evidence")).toBe("needs_evidence");
    expect(verificationOf("pending_engineer_review")).toBe("unverified");
    expect(verificationOf(undefined)).toBe("unverified");
    expect(verificationOf("something_new")).toBe("unverified");
  });
  it("treats null, undefined and NaN as unavailable, never zero", () => {
    expect(available(0)).toBe(true);
    expect(available(null)).toBe(false);
    expect(available(undefined)).toBe(false);
    expect(available(Number.NaN)).toBe(false);
    expect(available("3")).toBe(false);
  });
});

describe("format", () => {
  it("writes chainage as km+m", () => {
    expect(chainage(0)).toBe("km 0+000");
    expect(chainage(481.42)).toBe("km 0+481");
    expect(chainage(1234.6)).toBe("km 1+235");
    expect(chainage(1999.7)).toBe("km 2+000");
    expect(chainage(null)).toBe("Not available");
  });
  it("formats units and unavailable values", () => {
    expect(metres(2.345, 2)).toBe("2.35 m");
    expect(metres(12500)).toBe("12.50 km");
    expect(metres(undefined)).toBe("Not available");
    expect(percent(0.643)).toBe("64 %");
    expect(percent(null)).toBe("Not available");
    expect(humanise("pothole_candidate_imu")).toBe("Pothole candidate imu");
  });
  it("converts 1-sigma to the 95 % radius of a circular normal", () => {
    expect(radius95(2.683)).toBeCloseTo(6.567, 2);
    expect(radius95(null)).toBeNull();
  });
});

describe("map data", () => {
  const assessments = [
    { subject_id: "a", inspection_priority_level: "P1", severity_level: "high", chainage_m: 99 } as unknown as Assessment,
  ];
  it("joins assessments, skips unlocated records and keeps provenance", () => {
    const f = toMapFeatures("hazards", [pf("a"), pf("b", { survey_data_status: "synthetic" }), pf("c", {}, false)], assessments);
    expect(f.map((x) => x.properties.id)).toEqual(["a", "b"]);
    expect(f[0].properties).toMatchObject({ priority: "P1", severity: "high", origin: "real", verification: "unverified" });
    expect(f[1].properties).toMatchObject({ priority: "P3", severity: null, origin: "synthetic" });
  });
  it("applies every filter", () => {
    const f = toMapFeatures(
      "hazards",
      [
        pf("a"),
        pf("b", { review_status: "confirmed", detection_confidence: 0.3, hazard_type: "speed_breaker" }),
        pf("c", { detection_confidence: null }),
      ],
      assessments,
    );
    const ids = (flt: Partial<typeof DEFAULT_FILTERS>) => applyFilters(f, { ...DEFAULT_FILTERS, ...flt }).map((x) => x.properties.id);
    expect(ids({})).toEqual(["a", "b", "c"]);
    expect(ids({ layers: { ...DEFAULT_FILTERS.layers, hazards: false } })).toEqual([]);
    expect(ids({ types: new Set(["speed_breaker"]) })).toEqual(["b"]);
    expect(ids({ priorities: new Set(["P1"]) })).toEqual(["a"]);
    expect(ids({ severities: new Set(["high"]) })).toEqual(["a"]);
    expect(ids({ verification: new Set(["verified"]) })).toEqual(["b"]);
    expect(ids({ minConfidence: 0.5 })).toEqual(["a"]); // unknown confidence excluded once a threshold is set
  });
  it("builds a ground-distance circle radius that doubles per zoom level", () => {
    const e = groundRadiusExpression("r", 13) as unknown[];
    const k0 = (e[4] as unknown[])[2] as number;
    const k24 = (e[6] as unknown[])[2] as number;
    expect(k0).toBeCloseTo(1 / metresPerPixelZ0(13), 12);
    expect(k24 / k0).toBeCloseTo(2 ** 24, 3);
    expect(metresPerPixelZ0(0)).toBeCloseTo(78271.5, 0);
  });
  it("computes bounds, scales and chainage ticks", () => {
    expect(boundsOf([{ geometry: { coordinates: [[1, 2], [3, -1]] } }])).toEqual([1, -1, 3, 2]);
    expect(boundsOf([])).toBeNull();
    expect(scale(0, 100, 0, 10)(50)).toBe(5);
    expect(scale(5, 5, 0, 10)(5)).toBe(0);
    expect(chainageTicks(613)).toEqual([0, 100, 200, 300, 400, 500, 600]);
    expect(chainageTicks(25000).length).toBeLessThanOrEqual(13);
    expect(chainageTicks(0)).toEqual([]);
    expect(chainageTicks(Number.NaN)).toEqual([]);
  });
});

describe("downloads", () => {
  it("escapes CSV and writes a provenance header", () => {
    const m = exportMeta("svy_1", "synthetic", "/x", "eng");
    const csv = toCsv([{ a: 'say "hi", ok', b: null, c: { k: 1 } }], ["a", "b", "c"], m);
    const lines = csv.trim().split("\n");
    expect(lines.some((l) => l.startsWith("# note: SYNTHETIC DATA"))).toBe(true);
    expect(lines.at(-2)).toBe("a,b,c");
    expect(lines.at(-1)).toBe('"say ""hi"", ok",,"{""k"":1}"');
    expect(exportMeta("s", "recorded", "/x", "e").note).toMatch(/review_status/);
  });
});
