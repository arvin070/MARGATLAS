import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import { Api } from "../../src/api";
import { Ctx, type AppCtx } from "../../src/context";
import type { Role, SurveyOverview } from "../../src/types";

export function survey(over: Partial<SurveyOverview> = {}): SurveyOverview {
  return {
    survey_id: "svy_TEST",
    status: "processed",
    data_status: "synthetic",
    uploaded_at: "2026-01-01T00:00:00Z",
    uploaded_by: "sur",
    bbox: null,
    road_length_m: null,
    counts: { hazards: 0, defects: 0, assets: 0, width: 0, motion: 0 },
    hazards_by_review_status: {},
    hazards_by_priority: {},
    recommendations_by_approval: {},
    last_job: null,
    ...over,
  };
}

export function withApp(ui: ReactElement, role: Role = "engineer", over: Partial<AppCtx> = {}) {
  const ctx: AppCtx = {
    api: new Api("tok", ""),
    session: { token: "tok", role, username: role },
    surveys: [survey()],
    surveyId: "svy_TEST",
    setSurveyId: vi.fn(),
    refreshSurveys: vi.fn(),
    navigate: vi.fn(),
    ...over,
  };
  return { ctx, ...render(<Ctx.Provider value={ctx}>{ui}</Ctx.Provider>) };
}

export function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}
