// Typed client for the M14/M15 FastAPI backend. Used by the dashboard and by the integration tests (which run it
// against a real backend), so it has no browser-only dependencies except where noted.
import type {
  Alignment,
  Assessment,
  AuditRow,
  CoworkerAnswer,
  FeatureCollection,
  HistoryCandidate,
  HistoryCompare,
  HistoryLayer,
  Intervention,
  RoadHistory,
  Job,
  LayerName,
  Overview,
  Recommendation,
  RecordDetail,
  ReviewAction,
  ReviewEntry,
  ReviewLayer,
  Role,
  SegmentCondition,
  SegmentFeature,
  UserRow,
  SafetyReport,
  AgentRow,
  HealthReport,
  SurveyAgents,
  VerificationRecordView,
} from "./types";

export type ExportFormat = "geojson" | "kml" | "kmz" | "html" | "pdf";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    public body?: unknown,
  ) {
    super(`${status}: ${detail}`);
  }
}

function defaultBase(): string {
  const env = (import.meta as { env?: Record<string, string | boolean | undefined> }).env;
  if (env?.VITE_API_BASE) return String(env.VITE_API_BASE);
  return env?.DEV ? "/api" : "";
}

export class Api {
  constructor(
    public token: string | null = null,
    public base: string = defaultBase(),
    private onUnauthorized?: () => void,
  ) {}

  private async raw(path: string, init: RequestInit = {}): Promise<Response> {
    const headers = new Headers(init.headers);
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`);
    let res: Response;
    try {
      res = await fetch(this.base + path, { ...init, headers });
    } catch (e) {
      throw new ApiError(0, `cannot reach the server (${(e as Error).message})`);
    }
    if (!res.ok) {
      let body: unknown;
      let detail = res.statusText || "request failed";
      try {
        body = await res.json();
        const d = (body as { detail?: unknown }).detail;
        if (typeof d === "string") detail = d;
        else if (Array.isArray(d)) detail = d.map((x) => (x as { msg?: string }).msg ?? String(x)).join("; ");
      } catch {
        /* non-JSON error body */
      }
      if (res.status === 401 && this.token) this.onUnauthorized?.();
      throw new ApiError(res.status, detail, body);
    }
    return res;
  }

  private async json<T>(path: string, init: RequestInit = {}): Promise<T> {
    return (await this.raw(path, init)).json() as Promise<T>;
  }

  private post<T>(path: string, body: unknown, headers: Record<string, string> = {}): Promise<T> {
    return this.json<T>(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...headers },
      body: JSON.stringify(body),
    });
  }

  // ---- auth
  async login(username: string, password: string) {
    return this.post<{ access_token: string; role: Role; expires_in_s: number }>("/auth/token", { username, password });
  }
  logout() {
    return this.post<{ revoked: boolean }>("/auth/logout", {});
  }
  me() {
    return this.json<{ id: number; username: string; role: Role }>("/me");
  }
  health() {
    return this.json<{ status: string; postgis: boolean }>("/health");
  }

  // ---- surveys and processing
  overview() {
    return this.json<Overview>("/overview");
  }
  async uploadSurvey(file: Blob, sha256: string, filename = "package.zip") {
    const fd = new FormData();
    fd.append("file", file, filename);
    return this.json<{ survey_id: string; status: string; data_status: string; warnings: unknown[] }>("/surveys", {
      method: "POST",
      headers: { "X-Content-SHA256": sha256 },
      body: fd,
    });
  }
  process(surveyId: string) {
    return this.post<{ job_id: string; status: string; created: boolean }>(`/surveys/${enc(surveyId)}/process`, {});
  }
  jobs(surveyId: string) {
    return this.json<Job[]>(`/surveys/${enc(surveyId)}/jobs`);
  }
  retryJob(jobId: string) {
    return this.post<{ job_id: string; status: string }>(`/jobs/${enc(jobId)}/retry`, {});
  }

  // ---- spatial and derived records
  layer(layer: LayerName, params: Record<string, string | number | undefined> = {}) {
    return this.json<FeatureCollection>(`/layers/${layer}${qs({ limit: 5000, ...params })}`);
  }
  record(layer: LayerName, id: string) {
    return this.json<RecordDetail>(`/layers/${layer}/${enc(id)}`);
  }
  segments(surveyId: string) {
    return this.json<FeatureCollection<SegmentFeature>>(`/segments${qs({ survey_id: surveyId })}`);
  }
  async alignment(surveyId: string): Promise<Alignment | null> {
    try {
      return await this.json<Alignment>(`/surveys/${enc(surveyId)}/alignment`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null; // not processed / M03 skipped: unavailable
      throw e;
    }
  }
  segmentConditions(surveyId: string) {
    return this.json<SegmentCondition[]>(`/surveys/${enc(surveyId)}/segment-conditions`);
  }
  assessments(surveyId: string) {
    return this.json<Assessment[]>(`/assessments${qs({ survey_id: surveyId })}`);
  }
  recommendations(surveyId: string) {
    return this.json<Recommendation[]>(`/recommendations${qs({ survey_id: surveyId })}`);
  }

  // ---- evidence (returns the raw response: JPEG frame, CSV sensor window or JSON record)
  evidence(id: string) {
    return this.raw(`/evidence/${enc(id)}`);
  }

  // ---- M16 GIS export and reports (built by the server from the stored records)
  async exportFile(surveyId: string, format: ExportFormat, evidence?: boolean) {
    const r = await this.raw(`/surveys/${enc(surveyId)}/export/${format}${qs({ evidence: evidence === undefined ? undefined : String(evidence) })}`);
    const cd = r.headers.get("content-disposition") ?? "";
    return {
      blob: await r.blob(),
      filename: /filename="([^"]+)"/.exec(cd)?.[1] ?? `margatlas_${surveyId}.${format}`,
      fingerprint: r.headers.get("x-margatlas-fingerprint"),
      evidenceIncluded: r.headers.get("x-margatlas-evidence-included") === "true",
    };
  }

  // ---- M17 historical survey intelligence
  historyCandidates(surveyId: string) {
    return this.json<HistoryCandidate[]>(`/history/candidates${qs({ survey_id: surveyId })}`);
  }
  historyCompare(reference: string, compared: string) {
    return this.json<HistoryCompare>(`/history/compare${qs({ reference, compared })}`);
  }
  historyRoad(reference: string, surveys: string[]) {
    return this.json<RoadHistory>(`/history/road${qs({ reference, surveys: surveys.join(",") })}`);
  }
  historyDecision(body: {
    kind: "match_confirm" | "match_reject" | "repair_confirmed" | "repair_not_confirmed";
    layer: HistoryLayer;
    reference_survey_id: string;
    reference_record_id: string;
    survey_id: string;
    record_id?: string;
    comment?: string;
  }) {
    return this.post<{ id: string; kind: string }>("/history/decisions", body);
  }
  addIntervention(body: Omit<Intervention, "id" | "recorded_by_name" | "reference_chainage_start_m" | "reference_chainage_end_m"> & { record_ids?: string[] }) {
    return this.post<{ id: string }>("/history/interventions", body);
  }

  // ---- M26 Agent Control Centre
  agents() {
    return this.json<{ agents: AgentRow[]; counts: { registered: number; operational: number; field_validated: number } }>("/agents");
  }
  agentsHealth() {
    return this.json<HealthReport>("/agents/health");
  }
  surveyAgents(surveyId: string) {
    return this.json<SurveyAgents>(`/surveys/${enc(surveyId)}/agents`);
  }

  // ---- M25 road-safety indicators (screening; recommendations pending engineer approval)
  safety(surveyId: string) {
    return this.json<SafetyReport>(`/surveys/${enc(surveyId)}/safety`);
  }

  // ---- M24 evidence verification (model verdict; engineer status alongside, never merged)
  async verification(surveyId: string, hazardId: string): Promise<VerificationRecordView> {
    const r = await this.json<{ records: VerificationRecordView[] }>(
      `/surveys/${enc(surveyId)}/verification${qs({ hazard_id: hazardId })}`,
    );
    return r.records[0];
  }

  // ---- M20 CoWorker (read-only, evidence-grounded)
  coworkerAsk(question: string, surveyId: string | null) {
    return this.post<CoworkerAnswer>("/coworker/ask", { question, survey_id: surveyId });
  }

  // ---- human verification
  review(body: {
    target_layer: ReviewLayer;
    target_id: string;
    action: ReviewAction;
    expected_status: string;
    comment?: string;
    corrections?: Record<string, unknown>;
  }) {
    return this.post<{ review_id: string; previous_status: string; new_status: string }>("/reviews", body);
  }
  reviewHistory(layer: ReviewLayer, id: string) {
    return this.json<ReviewEntry[]>(`/reviews${qs({ target_layer: layer, target_id: id })}`);
  }
  async reviewExport(surveyId: string) {
    return (await this.raw(`/reviews/export${qs({ survey_id: surveyId })}`)).text();
  }

  // ---- administration
  users() {
    return this.json<UserRow[]>("/users");
  }
  createUser(username: string, password: string, role: Role) {
    return this.post<{ id: number; username: string; role: Role }>("/users", { username, password, role });
  }
  audit(limit = 300) {
    return this.json<AuditRow[]>(`/audit${qs({ limit })}`);
  }
}

function enc(s: string) {
  return encodeURIComponent(s);
}

export function qs(params: Record<string, string | number | undefined | null>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : "";
}

/** Hex SHA-256 of a file (Web Crypto; needs a secure context such as localhost). */
export async function sha256Hex(data: Blob): Promise<string> {
  const buf = await crypto.subtle.digest("SHA-256", await data.arrayBuffer());
  return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Which actions a role may take (mirrors the backend permission matrix; the backend still enforces it). */
export const can = {
  upload: (r: Role) => ["admin", "analyst", "surveyor"].includes(r),
  process: (r: Role) => ["admin", "engineer", "analyst"].includes(r),
  evidence: (r: Role) => ["admin", "engineer", "analyst"].includes(r),
  decide: (r: Role) => ["admin", "engineer"].includes(r),
  comment: (r: Role) => ["admin", "engineer", "analyst"].includes(r),
  retry: (r: Role) => ["admin", "engineer"].includes(r),
  admin: (r: Role) => r === "admin",
};
