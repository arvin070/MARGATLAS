import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentControl } from "../../src/components/AgentControl";
import { jsonResponse, withApp } from "./helpers";

const agents = {
  counts: { registered: 2, operational: 1, field_validated: 0 },
  agents: [
    { agent_id: "sensor_fusion", number: 4, name: "Sensor Fusion Agent", version: "0.1.0", environment: "tools_available", validation_evidence: "synthetic_only", registered: true, operational: true, operational_basis: "3 successful task(s) in stored jobs", field_validated: false, task_counts: {} },
    { agent_id: "infrastructure_asset", number: 7, name: "Infrastructure Asset Agent", version: "0.1.0", environment: "tools_available", validation_evidence: "none", registered: true, operational: false, operational_basis: "no successful task in any stored job (registered only)", field_validated: false, task_counts: {} },
  ],
};
const survey = {
  survey_id: "svy_TEST",
  job: { job_id: "j1", status: "succeeded", attempts: 1, max_attempts: 3 },
  graph: [{ task: "align", agent_id: "sensor_fusion", depends_on: ["ingest"], uses_if_available: [] }],
  running: [],
  result: { state: "partial" },
  review_requests: [{ task: "assessment", reason: "6 intervention recommendations pending engineer approval" }],
  tasks: [
    { task: "align", agent_id: "sensor_fusion", state: "COMPLETED", attempts: 1, reason: null, outputs: { alignment_run: "run_A" },
      started_utc: "2026-12-22T10:00:00Z", finished_utc: "2026-12-22T10:00:01Z",
      telemetry: { duration_s: 0.31, device: "none", resources: { cpu_s: 0.4, rss_peak_mib: 210.5, gpu_process_peak_mib: 0 } } },
    { task: "width", agent_id: "road_geometry", state: "SKIPPED", attempts: 0, reason: "not applicable: no camera video", outputs: {},
      started_utc: null, finished_utc: null, telemetry: null },
  ],
};

describe("AgentControl", () => {
  it("separates registered from operational agents and shows tasks, reasons, resources and review requests", async () => {
    const f = vi.fn((url: string) => {
      if (url.includes("/surveys/")) return Promise.resolve(jsonResponse(survey));
      if (url.endsWith("/agents")) return Promise.resolve(jsonResponse(agents));
      if (url.endsWith("/agents/health")) return Promise.resolve(jsonResponse({ detail: "forbidden" }, 403));
      return Promise.resolve(jsonResponse({}, 404));
    });
    vi.stubGlobal("fetch", f);
    withApp(<AgentControl />, "viewer");
    expect(await screen.findByText(/1 operational on this deployment/)).toBeInTheDocument();
    expect(screen.getByText("Registered only")).toBeInTheDocument();
    expect(screen.getByText("Operational")).toBeInTheDocument();
    expect(await screen.findByText("not applicable: no camera video")).toBeInTheDocument();
    expect(screen.getByText("210.5 MiB")).toBeInTheDocument();
    expect(screen.getByText(/6 intervention recommendations pending engineer approval/)).toBeInTheDocument();
    expect(screen.queryByText(/^Health/)).not.toBeInTheDocument();
  });
});
