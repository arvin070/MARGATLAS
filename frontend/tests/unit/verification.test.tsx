import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { VerificationPanel } from "../../src/components/Verification";
import { jsonResponse, withApp } from "./helpers";

const rec = {
  verification_id: "hvr_1",
  hazard_id: "hzd_1",
  hazard_type: "pothole",
  prediction_status: "supported",
  decision: "accepted_as_candidate",
  engineer_status: "unreviewed",
  engineer_status_live: "unreviewed",
  independent_observations: { camera: 1, imu: 0, geometry: 0, history: 0 },
  location_uncertainty: { radius_95_m: 6.4 },
  location_unavailable_reason: null,
  measurement_uncertainty: null,
  measurement_unavailable_reason: "no dimension of this hazard is measured",
  rationale: ["visual detection consistent over frames and located with a usable uncertainty"],
  data_status: "synthetic",
  evidence: [
    { factor: "motion_correspondence", classification: "missing", explanation: "no IMU event, but a wheel probably missed it", source_ids: [], counts_as_independent: false },
    { factor: "multi_frame_consistency", classification: "supporting", explanation: "seen in 7 frames", source_ids: [], counts_as_independent: false },
  ],
};

describe("VerificationPanel", () => {
  it("shows the model verdict and the engineer decision separately, with every factor explained", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ survey_id: "svy_TEST", records: [rec] })));
    withApp(<VerificationPanel surveyId="svy_TEST" hazardId="hzd_1" />);
    expect(await screen.findByText("Supported → Accepted as candidate")).toBeInTheDocument();
    expect(screen.getByText("Engineer decision (separate)").nextSibling).toHaveTextContent("Unreviewed");
    expect(screen.getByText(/never a confirmation/)).toBeInTheDocument();
    expect(screen.getByText("no IMU event, but a wheel probably missed it")).toBeInTheDocument();
    expect(screen.getByText(/no dimension of this hazard is measured/)).toBeInTheDocument();
  });

  it("says when no verification record exists instead of showing an empty verdict", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "no verification record" }, 404)));
    withApp(<VerificationPanel surveyId="svy_TEST" hazardId="hzd_x" />);
    expect(await screen.findByText(/no verification record/)).toBeInTheDocument();
  });
});
