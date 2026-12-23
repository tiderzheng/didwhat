import type { EvidenceIssue } from "./types";

export type ReportStyle = "balanced" | "tech" | "exec";
export type ReportType = "daily" | "weekly" | "monthly" | "quarterly" | "yearly";
export type CredentialSource = "didwhat_credentials" | "environment" | "dsh_credentials";
export interface ProviderModel {
  id: string;
  name: string;
}
export interface CredentialStatus {
  ref: string;
  credential_source: CredentialSource;
  configured: boolean;
  source: "stored" | "environment" | "dsh_credentials" | "none" | "missing";
  masked_preview: string | null;
  stored_present: boolean;
  env_present: boolean;
  error: string | null;
}
export interface ProviderConfig {
  display_name: string;
  protocol: "openai" | "anthropic";
  base_url: string;
  api_key_env: string;
  credential_source: CredentialSource;
  dsh_home: string;
  openai_token_parameter: "max_completion_tokens" | "max_tokens";
  anthropic_version: string;
  models: ProviderModel[];
}
export interface ReportSettings {
  engine_v2?: boolean;
  preprocessing?: PreprocessingConfig;
  allow_outbound: boolean;
  protocol: "openai" | "anthropic";
  base_url: string;
  api_key_env: string;
  credential_source: CredentialSource;
  dsh_home: string;
  extraction_provider?: string;
  writing_provider?: string;
  extraction_model: string;
  writing_model: string;
  providers?: Record<string, ProviderConfig>;
  openai_token_parameter: "max_completion_tokens" | "max_tokens";
  anthropic_version: string;
  input_chars: number;
  output_tokens: number;
  max_calls: number;
  timeout_seconds: number;
  concurrency?: number;
  schedule: { enabled: boolean; time: string; timezone: string; style: ReportStyle };
  key_present: boolean;
  ready: boolean;
  configuration_error: string | null;
  provider_statuses?: Record<string, CredentialStatus>;
  effective_providers?: Record<string, ProviderConfig>;
  effective_extraction_provider?: string;
  effective_writing_provider?: string;
  providers_synthesized?: boolean;
}
export interface PreprocessingConfig {
  after_sync: boolean; idle: boolean; daily_summary: boolean; weekly_summary: boolean; history_backfill: boolean;
  project_ids: string[]; source: string | null; timezone: string; date_from: string; date_to: string;
  start_time: string; end_time: string; daily_max_calls: number; concurrency: number;
}
export interface ReportSelection {
  date_from: string;
  date_to: string;
  timezone: string;
  report_type: ReportType;
  style: ReportStyle;
  source?: string | null;
  search?: string | null;
  project_ids?: string[];
  excluded_project_ids?: string[];
  project_order?: string[];
  notes?: Array<{ project_id: string; text: string }>;
  allow_incomplete?: boolean;
  expected_input_revision?: Array<[string, number, string]>;
}
export interface ReportReference {
  kind: "session" | "snapshot" | "manual";
  uid?: string;
  source_id?: string;
  seq?: number;
  evidence_id?: string;
  quote: string;
  raw_quote?: string;
  raw_ref?: string;
  quote_offset?: number;
  snapshot_id?: string;
  snapshot_revision?: number;
  snapshot_item?: number;
  source_uids?: string[];
  date?: string;
  timestamp_ms?: number;
}
export interface ReportProject {
  project_id: string;
  project_name: string;
  content_md: string;
  edited: boolean;
  priority: number;
  items: Array<{ text: string; status?: string; fact_ids: string[]; references: ReportReference[] }>;
  facts: Array<{ fact_id: string; work: string; status: string; references: ReportReference[]; occurred_at_ms?: number }>;
  references?: ReportReference[];
}
export interface ReportSimplificationLevel {
  level: number;
  name: string;
  content_md: string;
  content_by_date_md?: string;
  chars: number;
  original_chars: number;
  terminal: boolean;
  created_at_ms: number;
}
export interface ReportSimplifications {
  levels: ReportSimplificationLevel[];
}
export interface GeneratedReport {
  report_id: string;
  revision: number;
  report_type: ReportType;
  date_from: string;
  date_to: string;
  timezone: string;
  style: ReportStyle;
  content_md: string;
  group_by?: "project" | "date";
  content_by_date_md?: string;
  view_content_md?: string;
  projects: ReportProject[];
  simplifications?: ReportSimplifications;
  warnings: string[];
  evidence_issues?: EvidenceIssue[];
  input_complete: boolean;
  stale: boolean;
  freshness_error?: { code: string; message: string };
  created_at_ms: number;
  generation: { calls: number; cache_hits: number; snapshot_hits: number; json_retries?: number; validation_retries?: number; packet_splits?: number; extraction_model: string; writing_model: string };
  request: ReportSelection;
}
export type ReportSummary = Pick<GeneratedReport, "report_id" | "revision" | "report_type" | "date_from" | "date_to" | "timezone" | "style" | "created_at_ms">;
export type HistoryScope = Pick<ReportSelection, "date_from" | "date_to" | "timezone"> & { source: string; search: string };
export interface JsonFailure {
  error_code: string; parse_error: string; requested_model: string; call: number;
  line: number | null; column: number | null; position: number | null;
  response_excerpt: string; excerpt_offset: number; response_chars: number; redacted: boolean;
  stop_reason: string; correction_attempt: boolean; packet_key: string | null;
}
export interface ValidationFailure {
  error_code: string; message: string;
  errors: Array<{ path: string; validator: string; message: string }>;
  requested_model: string; call: number; stage: string;
  response_excerpt: string; redacted: boolean;
  correction_attempt: boolean; packet_key: string | null;
}
export interface ReportJob {
  job_id: string;
  kind: "generate" | "rewrite" | "simplify" | "preprocess";
  state: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
  cancel_requested: boolean;
  selection: ReportSelection | null;
  target_report_id: string | null;
  report_id: string | null;
  chain_id?: string;
  can_resume?: boolean;
  partial_available?: boolean;
  project_summary?: Record<string, number>;
  error: { code: string; message: string } | null;
  runtime?: { build_id: string; code_path: string; db_path: string } | null;
  recovery?: { action: "retry"; resume_stage: "validate_sync" | "generate" | "sync"; sync_checkpoint_available: boolean } | null;
  progress: { stage?: string; project_name?: string; session_current?: number; session_total?: number; calls?: number; cache_hits?: number; snapshot_hits?: number;
    project_current?: number; project_total?: number; history_calls?: number; first_project_ms?: number; writing_cache_hits?: number; active_project_days?: number; pause_requested?: boolean;
    heartbeat_at_ms?: number; source_key?: string; source_current?: number; source_total?: number; sync_upserted?: number; sync_skipped?: number; sync_reused?: boolean;
    provider_retries?: number; json_retries?: number; validation_retries?: number; packet_splits?: number;
    json_failure?: JsonFailure; validation_failure?: ValidationFailure; sync_errors?: string[] };
}
export interface ReportProjectResult {
  project_id: string; project_name: string; state: "pending" | "prepared" | "written" | "failed" | "stale" | "no_facts" | "material_gap";
  error: { code: string; message: string } | null;
  project: ReportProject | null;
}
export interface ReportPreflight {
  selection: ReportSelection;
  active_project_days: number; dated_message_count: number; estimated_calls: [number, number]; max_calls: number; allow_outbound: boolean;
  projects: Array<{ project_id: string; project_name: string; active_days: number; draft_ready: boolean; fact_units_ready: number; fact_units_missing: number;
    can_reuse_completed?: boolean; requires_snapshot_confirmation?: boolean; estimated_calls: [number, number] }>;
  input_revision: Array<[string, number, string]>;
  destinations: Partial<Record<"extraction" | "writing", { protocol: string; base_url: string; model: string }>>;
}
export interface ReportResumePreview extends ReportPreflight {
  job_id: string; chain_id: string; can_resume: boolean; history_calls: number; uncertain_calls?: number; destination_confirmation_required: boolean;
  completed_job_id?: string; completed_report_id?: string | null;
}
export interface ReportRetryOptions {
  project_ids?: string[]; mode?: "missing" | "all"; approve_destination_change?: boolean;
  expected_destinations?: ReportPreflight["destinations"];
}
export interface PartialReport {
  job_id: string; partial: true; can_confirm: false; content_md: string;
  missing_projects: Array<{ project_id: string; project_name: string; error: { code: string; message: string } | null }>;
}
export interface DailySnapshot {
  snapshot_id: string;
  project_id: string;
  project_name: string;
  date_from: string;
  date_to: string;
  timezone: string;
  state: "confirmed" | "legacy";
  revision: number;
  stale: boolean;
  source_uids: string[];
  content_md?: string;
}
export interface DraftEdits {
  report_id: string;
  revision: number;
  project_contents: Record<string, string>;
  project_order: string[];
  dirty: boolean;
}
export interface BacklogItem {
  item_id: string;
  project_id: string | null;
  project_name: string;
  text: string;
  work_status: string;
  source_date: string | null;
  source_report_id: string | null;
  reported: boolean;
  reported_date: string | null;
  planned_date: string | null;
  plan_rationale: string | null;
  tags: string[];
  references: ReportReference[];
  created_at_ms: number;
  updated_at_ms: number;
}
export interface BacklogPlanAssignment {
  item_id: string;
  project_name: string;
  text: string;
  work_status: string;
  reason: string;
}
export interface BacklogComposition {
  content_md: string;
  item_ids: string[];
  item_count: number;
  marked_reported: number;
  report_date: string;
}
export interface BacklogPlanDay {
  date: string;
  focus: string;
  assignments: BacklogPlanAssignment[];
  content_md: string;
}
export interface BacklogWeeklyRecommendation {
  headline: string;
  strategy_summary: string;
  themes: Array<{ title: string; project_names: string[]; item_ids: string[]; angle: string }>;
  highlights: string[];
  risks_and_next: string[];
}
export interface BacklogSpreadPlan {
  plan_id: string;
  target_dates: string[];
  item_ids: string[];
  applied: boolean;
  created_at_ms: number;
  daily_plan: BacklogPlanDay[];
  weekly_recommendation: BacklogWeeklyRecommendation;
  model: string;
  requested_model: string;
  provider_id: string | null;
}
export interface BacklogListResponse {
  items: BacklogItem[];
  counts: { total: number; pending: number; reported: number };
  projects: string[];
  planned_dates: string[];
  latest_plan: BacklogSpreadPlan | null;
}
