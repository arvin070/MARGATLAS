// Shapes returned by the M14/M15 FastAPI backend (see docs/BACKEND.md). Only fields the dashboard uses are typed;
// anything else stays in `record` (the full contract record as produced by the pipeline).

export type Role = "admin" | "engineer" | "analyst" | "surveyor" | "viewer";
export type LayerName = "hazards" | "defects" | "assets" | "width" | "motion";
export type ReviewLayer = "hazards" | "defects" | "assets" | "width" | "recommendations";
export type ReviewAction = "confirm" | "reject" | "correct" | "request_evidence" | "comment";
export type Priority = "P1" | "P2" | "P3" | "P4";

export interface Session {
  token: string;
  role: Role;
  username: string;
}

export interface SurveyOverview {
  survey_id: string;
  status: string;
  data_status: string;
  uploaded_at: string;
  uploaded_by: string | null;
  bbox: [number, number, number, number] | null;
  road_length_m: number | null;
  counts: Record<LayerName, number>;
  hazards_by_review_status: Record<string, number>;
  hazards_by_priority: Record<string, number>;
  recommendations_by_approval: Record<string, number>;
  last_job: { job_id: string; status: string; created_at: string } | null;
}

export interface Overview {
  surveys: SurveyOverview[];
  totals: {
    surveys: number;
    surveys_by_data_status: Record<string, number>;
    road_length_m: number | null;
    surveys_without_alignment: number;
  };
  spatial_backend: string;
}

export interface FeatureProps {
  id: string;
  survey_id: string;
  run_id: string;
  position_sigma_m: number | null;
  survey_data_status: string | null;
  record_data_status: string | null;
  hazard_type?: string;
  defect_class?: string;
  asset_class?: string;
  kind?: string;
  candidate_type?: string;
  detection_confidence?: number | null;
  evidence_status?: string | null;
  review_priority_level?: string;
  review_status?: string;
  chainage_m?: number | null;
  width_m?: number | null;
  width_sigma_m?: number | null;
  status?: string;
  speed_mps?: number | null;
}

export interface PointFeature {
  type: "Feature";
  geometry: { type: "Point"; coordinates: [number, number] } | null;
  properties: FeatureProps;
}

export interface FeatureCollection<F = PointFeature> {
  type: "FeatureCollection";
  features: F[];
  spatial_backend?: string;
}

export interface SegmentFeature {
  type: "Feature";
  geometry: { type: "LineString"; coordinates: [number, number][] };
  properties: { id: string; survey_id: string; chainage_start_m: number; chainage_end_m: number };
}

export interface EvidenceRef {
  id: string;
  kind: string;
  frame_index: number | null;
  package_path: string | null;
}

export interface ReviewEntry {
  id: string;
  action: string;
  previous_status?: string;
  new_status: string;
  reviewer?: string | null;
  reviewer_role: string;
  comment: string | null;
  corrections?: Record<string, unknown> | null;
  at: string;
}

export interface RecordDetail {
  feature: PointFeature;
  record: Record<string, unknown>;
  quality: Record<string, { value: number; unit: string | null; method: string | null }>;
  evidence: EvidenceRef[];
  reviews: ReviewEntry[];
}

export interface Assessment {
  hazard_assessment_id: string;
  survey_id: string;
  subject_id: string;
  subject_kind: string;
  hazard_type: string;
  category: string;
  position: { type: "Point"; coordinates: [number, number] } | null;
  chainage_m: number | null;
  severity_level: string;
  measurement_confidence: number;
  measurement_confidence_rationale: string;
  detection_confidence: number | null;
  verification_status: string;
  vulnerable_road_users: Record<string, string>;
  inspection_priority_score: number;
  inspection_priority_level: Priority;
  inspection_priority_factors: Record<string, unknown>[];
  recommendation_ids: string[];
  rules_applied: string[];
  quality_flags: string[];
  provenance: { data_status: string };
}

export interface Recommendation {
  recommendation_id: string;
  survey_id: string;
  intervention: string;
  rule_id: string;
  rationale: string;
  target_ids: string[];
  evidence_record_ids: string[];
  chainage_start_m: number | null;
  chainage_end_m: number | null;
  inspection_priority_level: Priority;
  approval_status: string;
  constraints: string[];
  provenance: { data_status: string };
}

export interface SegmentCondition {
  segment_condition_id: string;
  road_segment_id: string;
  chainage_start_m: number;
  chainage_end_m: number;
  condition_band: "good" | "fair" | "poor" | "not_assessable";
  indicators: { name: string; value: unknown; unit?: string | null }[];
  data_coverage: Record<string, number>;
  provenance: { data_status: string };
}

export interface Alignment {
  run_id: string;
  length_m: number | null;
  epsg: number;
  geojson: { type: "FeatureCollection"; features: unknown[] };
  summary: Record<string, unknown> & { lengths_m?: Record<string, number>; grade?: string; data_status?: string };
}

export interface JobStage {
  stage: string;
  status: "ran" | "reused" | "skipped" | "failed" | string;
  reason?: string;
  run_id?: string;
  error?: string;
}

export interface Job {
  job_id: string;
  status: "queued" | "running" | "succeeded" | "failed" | string;
  attempts: number;
  max_attempts: number;
  error: string | null;
  stages: JobStage[];
  created_at: string;
  started_at?: string | null;
  finished_at: string | null;
}

export interface UserRow {
  id: number;
  username: string;
  role: Role;
  active: boolean;
  created_at: string;
}

export interface AuditRow {
  id: number;
  at: string;
  user_id: number | null;
  action: string;
  object_type: string | null;
  object_id: string | null;
  details: Record<string, unknown>;
}

// ---- M17 historical survey intelligence
export type HistoryLayer = "defects" | "assets" | "hazards";

export interface HistoryCandidate {
  survey_id: string;
  data_status: string;
  capture_started_utc: string | null;
  alignment_status: "aligned" | "partial" | "not_comparable";
  overlap_fraction: number | null;
  direction: "same" | "opposite" | null;
}

export interface SurveyAlignmentInfo {
  status: "aligned" | "partial" | "not_comparable";
  overlap_fraction: number | null;
  reference_overlap_m: [number, number] | null;
  direction: "same" | "opposite" | null;
  chainage_map: [number, number] | null;
  chainage_map_rms_m: number | null;
  lateral_offset_median_m: number | null;
  registration_sigma_m: number | null;
  corridor_m: number;
  notes: string[];
}

export interface HistoryMatch {
  layer: HistoryLayer;
  reference_id: string;
  record_id: string;
  reference_category: string;
  category: string;
  match_class: "confirmed" | "probable" | "uncertain";
  separation_m: number | null;
  combined_sigma_m: number;
  z: number;
  reference_chainage_m: number | null;
  chainage_difference_m: number | null;
  reasons: string[];
  engineer_decision: string | null;
}

export interface HistoryRecord {
  layer: HistoryLayer;
  survey: "reference" | "compared";
  record_id: string;
  category: string;
  status: string;
  match_class: string | null;
  matched_record_id: string | null;
  reference_chainage_m: number | null;
  lon: number | null;
  lat: number | null;
  position_sigma_m: number | null;
  verification: string;
  notes: string[];
}

export interface SurveyHead {
  survey_id: string;
  data_status: string;
  capture_started_utc: string | null;
  road_length_m: number | null;
}

export interface WidthBin {
  chainage_start_m: number;
  chainage_end_m: number;
  reference_median_m: number | null;
  reference_sigma_m: number | null;
  reference_n: number;
  compared_median_m: number | null;
  compared_sigma_m: number | null;
  compared_n: number;
  difference_m: number | null;
  difference_sigma_m: number | null;
  result: "wider" | "narrower" | "no_detectable_change" | "insufficient_data";
}

export interface ConditionChange {
  road_segment_id: string;
  chainage_start_m: number;
  chainage_end_m: number;
  reference_band: string | null;
  compared_band: string | null;
  change: "improved" | "worsened" | "unchanged" | "not_comparable";
  reference_hazards: number;
  compared_hazards: number;
}

export interface Intervention {
  id: string;
  survey_id: string;
  chainage_start_m: number;
  chainage_end_m: number;
  intervention: string;
  performed_on: string;
  notes: string | null;
  recorded_by_name?: string | null;
  reference_chainage_start_m?: number | null;
  reference_chainage_end_m?: number | null;
}

export interface HistoryCompare {
  reference: SurveyHead;
  compared: SurveyHead;
  chronology: { earlier_survey_id: string; later_survey_id: string; basis: string; swapped: boolean };
  alignment: SurveyAlignmentInfo;
  note: string;
  layers: Record<
    HistoryLayer,
    {
      matches: HistoryMatch[];
      records: HistoryRecord[];
      summary: Record<string, number>;
      detection_run: { reference: boolean; compared: boolean };
    }
  >;
  width: WidthBin[];
  condition: ConditionChange[];
  interventions: Intervention[];
}

export interface RecurringLocation {
  reference_chainage_m: number | null;
  surveys: {
    survey_id: string;
    capture_started_utc: string | null;
    hazards: { id: string; category: string; verification: string; detection_confidence: number | null }[];
  }[];
  survey_count: number;
  categories: string[];
  link_class: string;
  status: "recurring" | "possibly_recurring";
}

export interface TimelineEntry {
  date: string;
  kind: string;
  survey_id: string;
  title: string;
  reference_chainage_start_m: number | null;
  reference_chainage_end_m: number | null;
  by: string | null;
  notes: string | null;
  id: string;
}

export interface RoadHistory {
  reference: SurveyHead;
  surveys: (SurveyHead & { alignment: SurveyAlignmentInfo })[];
  recurring_hazard_locations: RecurringLocation[];
  maintenance_timeline: TimelineEntry[];
  note: string;
}

// ---- M20 CoWorker
export interface CoworkerCitation {
  id: string;
  layer: string;
  record_id: string;
  survey_id: string;
  label: string;
}

export interface CoworkerAnswer {
  question: string;
  refused: boolean;
  clarification_needed?: boolean;
  answer_markdown: string;
  citations: CoworkerCitation[];
  tool_call: { tool: string; params: Record<string, unknown> } | null;
  interpretation: { tool: string | null; params: Record<string, unknown>; interpreter: string; confidence: string; explanation: string } | null;
  data_status: string[];
  uncertainty_notes: string[];
  empty_reason?: string | null;
}

export interface VerificationEvidence {
  factor: string;
  classification: "supporting" | "conflicting" | "missing" | "insufficient" | "invalid";
  explanation: string;
  source_ids: string[];
  counts_as_independent: boolean;
}

export interface VerificationRecordView {
  verification_id: string;
  hazard_id: string;
  hazard_type: string;
  prediction_status: string;
  decision: string;
  engineer_status: string;
  engineer_status_live: string;
  evidence: VerificationEvidence[];
  independent_observations: Record<string, number>;
  location_uncertainty: { radius_95_m?: number } | null;
  location_unavailable_reason: string | null;
  measurement_uncertainty: Record<string, unknown> | null;
  measurement_unavailable_reason: string | null;
  rationale: string[];
  data_status: string;
}

export interface SafetyItem {
  id: string;
  assessment_id: string;
  hazard_id: string;
  category: string;
  category_label: string;
  chainage_m: number | null;
  level: Priority;
  score: number;
  factors: { factor: string; contribution: number; explanation: string; evidence_ids: string[] }[];
  two_wheeler_relevant: boolean;
  pedestrian_relevant: boolean;
  history: { status: string; match_class?: string | null };
  verification: string;
  engineer_status: string;
}

export interface SafetyReport {
  survey_id: string;
  data_status: string;
  disclaimer: string;
  items: SafetyItem[];
  recommendations: { category: string; approval_status: string; items: unknown[]; reason?: string }[];
  not_assessed: { category: string; reason: string }[];
  history: {
    available: boolean;
    counts: Record<string, number>;
    potentially_resolved: unknown[];
    note: string;
  };
}

export interface AgentRow {
  agent_id: string;
  number: number;
  name: string;
  version: string;
  environment: string;
  validation_evidence: string;
  registered: boolean;
  operational: boolean;
  operational_basis: string;
  field_validated: boolean;
  task_counts: Record<string, number | string | null>;
}

export interface HealthReport {
  status: string;
  checks: { check: string; status: string; detail: string }[];
}

export interface AgentTaskView {
  task: string;
  agent_id: string;
  state: string;
  attempts: number;
  reason: string | null;
  outputs: Record<string, string>;
  started_utc: string | null;
  finished_utc: string | null;
  review_reasons?: string[];
  telemetry: { duration_s: number | null; device: string; resources: Record<string, number | null | unknown> } | null;
}

export interface SurveyAgents {
  survey_id: string;
  job: { job_id: string; status: string; attempts: number; max_attempts: number } | null;
  graph: { task: string; agent_id: string; depends_on: string[]; uses_if_available: string[] }[];
  running: string[];
  tasks: AgentTaskView[];
  result: { state: string } | null;
  review_requests: { task: string; reason: string }[];
}
