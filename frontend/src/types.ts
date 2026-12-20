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
