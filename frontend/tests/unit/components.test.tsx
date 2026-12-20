import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Api } from "../../src/api";
import { EvidenceList } from "../../src/components/Evidence";
import { Login } from "../../src/components/Login";
import { OverviewView } from "../../src/components/Overview";
import { ReviewForm } from "../../src/components/ReviewForm";
import { WidthProfile } from "../../src/components/WidthProfile";
import { ErrorState, VerificationBadge } from "../../src/components/ui";
import { ApiError } from "../../src/api";
import type { PointFeature } from "../../src/types";
import { jsonResponse, survey, withApp } from "./helpers";

describe("Login", () => {
  it("shows a clear message for wrong credentials and signs in otherwise", async () => {
    const f = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "invalid credentials" }, 401))
      .mockResolvedValueOnce(jsonResponse({ access_token: "tok", role: "viewer", expires_in_s: 1 }));
    vi.stubGlobal("fetch", f);
    const done = vi.fn();
    render(<Login api={new Api(null, "")} onSignedIn={done} />);
    await userEvent.type(screen.getByLabelText("Username"), "v");
    await userEvent.type(screen.getByLabelText("Password"), "wrong-password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Username or password is incorrect.");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(done).toHaveBeenCalledWith({ token: "tok", role: "viewer", username: "v" }));
  });
});

describe("ReviewForm", () => {
  it("offers decisions to engineers and sends the status the reviewer saw", async () => {
    const f = vi.fn().mockResolvedValue(jsonResponse({ review_id: "rev_1", previous_status: "unreviewed", new_status: "confirmed" }, 201));
    vi.stubGlobal("fetch", f);
    const done = vi.fn();
    withApp(<ReviewForm layer="hazards" targetId="hzd_1" currentStatus="unreviewed" onDone={done} />, "engineer");
    expect(screen.getByLabelText("Confirm")).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "Save confirm" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Status is now Confirmed");
    const body = JSON.parse(f.mock.calls[0][1].body);
    expect(body).toEqual({ target_layer: "hazards", target_id: "hzd_1", action: "confirm", expected_status: "unreviewed" });
    expect(done).toHaveBeenCalled();
  });
  it("tells the reviewer when someone else decided first (409) and reloads", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "status changed meanwhile: now 'rejected', you saw 'unreviewed'" }, 409)));
    const done = vi.fn();
    withApp(<ReviewForm layer="hazards" targetId="hzd_1" currentStatus="unreviewed" onDone={done} />, "admin");
    await userEvent.click(screen.getByRole("button", { name: "Save confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not saved: status changed meanwhile");
    expect(done).toHaveBeenCalled();
  });
  it("requires a correction value and a comment where the action needs one (no request sent)", async () => {
    const f = vi.fn();
    vi.stubGlobal("fetch", f);
    withApp(<ReviewForm layer="hazards" targetId="hzd_1" currentStatus="unreviewed" onDone={vi.fn()} />, "engineer");
    await userEvent.click(screen.getByLabelText("Correct"));
    await userEvent.click(screen.getByRole("button", { name: "Save correct" }));
    expect(screen.getByRole("alert")).toHaveTextContent("needs the corrected category");
    await userEvent.click(screen.getByLabelText("Comment"));
    await userEvent.click(screen.getByRole("button", { name: "Save comment" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Add a comment");
    expect(f).not.toHaveBeenCalled();
  });
  it("limits analysts to comments and evidence requests, and viewers to nothing", () => {
    const { unmount } = withApp(<ReviewForm layer="hazards" targetId="h" currentStatus="unreviewed" onDone={vi.fn()} />, "analyst");
    expect(screen.queryByLabelText("Confirm")).toBeNull();
    expect(screen.getByLabelText("Request more evidence")).toBeInTheDocument();
    unmount();
    withApp(<ReviewForm layer="hazards" targetId="h" currentStatus="unreviewed" onDone={vi.fn()} />, "viewer");
    expect(screen.getByText(/cannot record them/)).toBeInTheDocument();
  });
  it("words recommendation decisions as approval and offers no correction", () => {
    withApp(<ReviewForm layer="recommendations" targetId="irec_1" currentStatus="pending_engineer_review" onDone={vi.fn()} />, "engineer");
    expect(screen.getByLabelText("Approve")).toBeInTheDocument();
    expect(screen.queryByLabelText("Correct")).toBeNull();
  });
});

describe("states and provenance labels", () => {
  it("explains a forbidden response without offering a retry", () => {
    const retry = vi.fn();
    render(<ErrorState error={new ApiError(403, "role 'viewer' may not audit")} retry={retry} what="the audit log" />);
    expect(screen.getByRole("alert")).toHaveTextContent("Your role cannot view the audit log.");
    expect(screen.queryByRole("button")).toBeNull();
  });
  it("offers a retry for server errors", async () => {
    const retry = vi.fn();
    render(<ErrorState error={new ApiError(500, "database error")} retry={retry} what="layers" />);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalled();
  });
  it("labels review statuses", () => {
    const { rerender } = render(<VerificationBadge status="unreviewed" />);
    expect(screen.getByText("Unverified")).toBeInTheDocument();
    rerender(<VerificationBadge status="pending_engineer_review" />);
    expect(screen.getByText("Awaiting engineer review")).toBeInTheDocument();
    rerender(<VerificationBadge status="approved_by_engineer" />);
    expect(screen.getByText("Approved by engineer")).toBeInTheDocument();
  });
  it("shows an empty overview with an upload action for uploaders", () => {
    withApp(
      <OverviewView overview={{ surveys: [], totals: { surveys: 0, surveys_by_data_status: {}, road_length_m: null, surveys_without_alignment: 0 }, spatial_backend: "x" }} />,
      "surveyor",
      { surveys: [] },
    );
    expect(screen.getByText("No surveys have been uploaded yet.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upload a survey" })).toBeInTheDocument();
  });
  it("labels synthetic surveys and unmeasured lengths in the overview", () => {
    const s = survey({ counts: { hazards: 2, defects: 0, assets: 0, width: 0, motion: 2 }, hazards_by_review_status: { confirmed: 1, unreviewed: 1 } });
    withApp(<OverviewView overview={{ surveys: [s], totals: { surveys: 1, surveys_by_data_status: { synthetic: 1 }, road_length_m: null, surveys_without_alignment: 1 }, spatial_backend: "x" }} />);
    expect(screen.getByText("Synthetic data")).toBeInTheDocument();
    expect(screen.getByText("1 of 2")).toBeInTheDocument();
    expect(screen.getAllByText(/Not available/).length).toBeGreaterThan(0);
    expect(screen.getByText(/an unmeasured length/)).toBeInTheDocument();
  });
});

describe("evidence and width", () => {
  it("withholds evidence from viewers", () => {
    withApp(<EvidenceList evidence={[{ id: "evd_1", kind: "video_frame", frame_index: 3, package_path: "video.mp4" }]} />, "viewer");
    expect(screen.getByText(/cannot open unredacted imagery/)).toBeInTheDocument();
  });
  it("loads a sensor window and plots it", async () => {
    const csv = "t_mono_ns,sensor,x,y,z,accuracy\n1000000000,accelerometer,9.8,0,0,3\n1010000000,accelerometer,15,0,0,3\n1020000000,gyroscope,0,0,0,3\n1030000000,accelerometer,9.7,0,0,3\n";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(csv, { headers: { "Content-Type": "text/csv" } })));
    withApp(<EvidenceList evidence={[{ id: "evd_2", kind: "imu_window", frame_index: null, package_path: "imu.csv" }]} />, "engineer");
    await userEvent.click(screen.getByText("Motion sensor window"));
    expect(await screen.findByText(/3 samples/)).toBeInTheDocument();
    expect(screen.getByText(/No supporting photographs/)).toBeInTheDocument();
  });
  it("shows evidence errors from the server", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "evidence file not in the stored package" }, 404)));
    withApp(<EvidenceList evidence={[{ id: "evd_3", kind: "video_frame", frame_index: 1, package_path: "v.mp4" }]} />, "engineer");
    expect(await screen.findByText(/Evidence unavailable: evidence file not in the stored package/)).toBeInTheDocument();
  });
  const w = (id: string, c: number, width: number | null): PointFeature => ({
    type: "Feature",
    geometry: null,
    properties: { id, survey_id: "s", run_id: "r", position_sigma_m: null, survey_data_status: "recorded", record_data_status: "inferred", chainage_m: c, width_m: width, width_sigma_m: width === null ? null : 0.1 },
  });
  it("says width is unavailable when there are no samples", () => {
    render(<WidthProfile samples={[]} lengthM={600} />);
    expect(screen.getByText(/the width is unavailable rather than estimated/)).toBeInTheDocument();
  });
  it("draws accepted samples, marks rejected ones and does not bridge gaps", () => {
    const samples = [w("a", 0, 5), w("b", 5, 5.2), w("c", 10, 5.1), w("d", 15, null), w("e", 200, 4.8), w("f", 205, 4.9)];
    const { container } = render(<WidthProfile samples={samples} lengthM={300} />);
    expect(screen.getByText(/5 accepted width samples, 1 rejected/)).toBeInTheDocument();
    const lines = container.querySelectorAll('path[fill="none"]');
    expect(lines.length).toBe(2); // two runs separated by the gap
  });
});
