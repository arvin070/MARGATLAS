import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Safety } from "../../src/components/Safety";
import { jsonResponse, withApp } from "./helpers";

const report = {
  survey_id: "svy_TEST",
  data_status: "synthetic",
  disclaimer: "Infrastructure hazard indicators for inspection screening. Not an official road-safety rating, not a crash probability.",
  items: [
    {
      id: "sip_1", assessment_id: "hza_1", hazard_id: "hzd_1", category: "potholes_cracks", category_label: "Potholes and cracks",
      chainage_m: 148, level: "P2", score: 69, two_wheeler_relevant: true, pedestrian_relevant: true,
      factors: [{ factor: "near_school", contribution: 14, explanation: "school 'School A' 40.0 m away", evidence_ids: ["ctx_1"] }],
      history: { status: "persistent", match_class: "probable" }, verification: "vibration_only_unconfirmed", engineer_status: "unreviewed",
    },
  ],
  recommendations: [
    { category: "surface_repair_inspection", approval_status: "pending_engineer_review", items: [{}] },
    { category: "drainage_inspection", approval_status: "not_generated", items: [], reason: "no validated drainage detector" },
  ],
  not_assessed: [{ category: "waterlogging", reason: "no validated waterlogging detector" }],
  history: { available: true, counts: { new: 0, persistent: 1, possibly_persistent: 0 }, potentially_resolved: [], note: "no deterioration forecast" },
};

describe("Safety", () => {
  it("shows screening priorities with their factors, pending recommendations and what is not assessed", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(report)));
    withApp(<Safety />);
    expect(await screen.findByText(/Not an official road-safety rating/)).toBeInTheDocument();
    expect(screen.getByText(/\+14 Near school: school 'School A' 40.0 m away/)).toBeInTheDocument();
    expect(screen.getByText(/persistent \(probable match\)/i)).toBeInTheDocument();
    expect(screen.getByText(/1 item\(s\), pending engineer review/)).toBeInTheDocument();
    expect(screen.getByText(/not generated \(no validated drainage detector\)/)).toBeInTheDocument();
    expect(screen.getByText(/Waterlogging: no validated waterlogging detector/)).toBeInTheDocument();
  });
});
