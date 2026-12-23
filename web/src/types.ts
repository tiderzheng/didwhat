export interface FrictionSignals {
  tool_error_count?: number;
  retry_count?: number;
  diff_count?: number;
  files_changed?: number;
  additions?: number;
  deletions?: number;
  subagent_tasks?: number;
  highlights?: string[];
}

export interface SessionSummary {
  uid: string;
  primary_source_tool: string;
  primary_instance: string;
  native_session_id: string;
  sources: string[];
  is_merged: boolean;
  started_at_ms: number;
  ended_at_ms: number;
  primary_date: string;
  cwd: string | null;
  git_repo: string | null;
  git_branch: string | null;
  project_key: string;
  project_id: string;
  project_name: string;
  project_override: string | null;
  title: string;
  first_user_prompt: string;
  summary: string;
  model: string | null;
  turn_count: number;
  message_count: number;
  stored_message_count: number;
  evidence_revision: number;
  tool_call_count: number;
  tokens_used: number;
  friction: FrictionSignals;
  meta: Record<string, unknown>;
  included_in_report: boolean;
}

export interface SessionMessage {
  seq: number;
  role: string;
  content: string;
  timestamp_ms: number | null;
  tool_name: string | null;
  is_error: boolean;
  meta?: Record<string, unknown>;
  content_offset?: number;
  continues?: boolean;
}

export interface SessionDetail extends SessionSummary {
  active_dates: string[];
  raw_ref: string | null;
  messages: SessionMessage[];
  messages_truncated: boolean;
  evidence_incomplete: boolean;
  stored_message_count: number;
  returned_message_count: number;
  has_more: boolean;
  next_offset: number | null;
  next_char_offset: number | null;
  provenance: Array<{ source_id: string; source_tool: string; native_session_id: string; raw_ref: string | null; evidence_incomplete: boolean }>;
  transcript_raw_ref: string | null;
}

export interface ProjectGroup {
  project_name: string;
  project_key: string;
  project_id: string;
  session_count: number;
  included_count: number;
  turn_count: number;
  tool_call_count: number;
  friction_events: number;
  files_changed: number;
  additions: number;
  deletions: number;
  earliest_at_ms: number;
  latest_at_ms: number;
  sources: string[];
  cwds: string[];
  branches: string[];
  sessions: SessionSummary[];
}

export interface ProjectsResponse {
  date_from: string | null;
  date_to: string | null;
  overview: {
    project_count: number;
    session_count: number;
    included_count: number;
    merged_cross_source_count: number;
    friction_events: number;
    source_distribution: Record<string, number>;
  };
  projects: ProjectGroup[];
}

export interface SourceInfo {
  source_key: string;
  tool: string;
  instance_name: string;
  display_name: string;
  path: string;
  exists: boolean;
  enabled: boolean;
  last_sync_at_ms: number | null;
  last_status: string;
  last_error: string | null;
  session_count: number;
  adapted: boolean;
  status_hint: string;
  detected_reason: string;
}

export interface ArchiveInfo {
  archive_dir: string;
  exists: boolean;
  manifest_present: boolean;
  last_export_at_ms: number | null;
  session_count: number;
  report_count: number;
  total_bytes: number;
  index_path: string;
  manifest_path: string;
  sources_included: string[];
  sources_excluded: string[];
}

export interface ExportArchiveResult {
  archive_dir: string;
  index_path: string;
  manifest_path: string;
  mode: "full" | "incremental" | string;
  sessions_total: number;
  sessions_written: number;
  sessions_skipped: number;
  sessions_removed: number;
  reports_total: number;
  reports_written: number;
  reports_skipped: number;
  reports_removed: number;
  index_written: boolean;
  total_bytes: number;
  duration_ms: number;
}

export interface StorageDoctorReport {
  db_path: string;
  db_bytes: number;
  wal_bytes: number;
  page_size: number;
  page_count: number;
  freelist_count: number;
  freelist_bytes: number;
  schema_version: number;
  table_counts: Record<string, number>;
  largest_messages_bytes: Array<{ bytes: number; role: string; tool_name: string | null }>;
  backup_files: Array<{ path: string; bytes: number }>;
  stale_snapshots: { dir: string; count: number; bytes: number };
  archive: { dir: string; exists: boolean; file_count: number; bytes: number };
  recommendations: string[];
}

export interface CompactStorageResult {
  before_bytes: number;
  after_bytes: number;
  reclaimed_bytes: number;
  cleaned_snapshots: number;
  vacuumed: boolean;
  wal_checkpointed: boolean;
}

export interface ProjectRule {
  id: number;
  pattern: string;
  match_type: "path_prefix" | "repo" | "keyword" | "regex";
  project_name: string;
  priority: number;
  enabled: boolean;
}

export interface SyncResponse {
  ok: boolean;
  status: "ok" | "partial" | "error";
  full_sync: boolean;
  total_scanned: number;
  total_upserted: number;
  total_merged: number;
  sources: Array<{
    source_key: string;
    tool: string;
    instance_name: string;
    status: string;
    scanned: number;
    upserted: number;
    merged: number;
    duration_ms: number;
    error: string | null;
  }>;
}

export interface ReportEvent extends SessionMessage {
  uid: string;
  project_id: string;
  source_id: string;
  scope: "period" | "undated_context";
  evidence_id: string;
  content_truncated?: boolean;
}

export interface EvidenceIssue {
  project_id: string;
  project_name: string;
  uid: string;
  title: string;
  dated_message_count: number;
  undated_message_count: number;
  evidence_incomplete: boolean;
  sources: Array<{ source_id: string; tool: string; instance: string; extraction: string | null;
    date_precision: string | null; evidence_incomplete: boolean }>;
}

export interface ReportEvidence {
  date_from: string;
  date_to: string;
  timezone: string;
  total_message_count: number;
  undated_message_count: number;
  input_revision: Array<[string, number, string]>;
  input_complete: boolean;
  complete: boolean;
  has_more: boolean;
  next_offset: number | null;
  next_char_offset: number | null;
  source_sync_errors: Record<string, string>;
  evidence_issues: EvidenceIssue[];
  projects: Array<{
    project_id: string;
    project_key: string;
    project_name: string;
    session_count: number;
    turn_count: number;
    friction_events: number;
    dated_message_count: number;
    undated_message_count: number;
    evidence_incomplete: boolean;
    evidence: ReportEvent[];
    sessions: Array<{ uid: string; title: string; sources: unknown[]; dated_message_count: number;
      undated_message_count: number; evidence_incomplete: boolean }>;
  }>;
}
