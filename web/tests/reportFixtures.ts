import type { DailySnapshot, GeneratedReport, ReportJob, ReportSettings } from "../src/reportTypes";
import type { ProjectsResponse, ReportEvidence } from "../src/types";

export const period = { date_from: "2026-12-04", date_to: "2026-12-10", timezone: "UTC" };
export const id = (n: number) => n.toString(16).padStart(32, "0");
export const catalog = Array.from({ length: 9 }, (_, n) => ({ project_id: id(n + 1), project_name: n < 8 ? `Series ${n + 1}` : "ZZZ Early only" }));
export const snapshots: DailySnapshot[] = Array.from({ length: 57 }, (_, n) => ({
  snapshot_id: id(100 + n), ...catalog[n === 56 ? 8 : n % 8], date_from: "2026-12-10", date_to: "2026-12-10",
  timezone: "UTC", state: "confirmed", revision: 1, stale: false, source_uids: [],
}));
export const projects: ProjectsResponse = { ...period, projects: [], overview: {
  project_count: 0, session_count: 0, included_count: 0, merged_cross_source_count: 0, friction_events: 0, source_distribution: {},
} };
export const evidence: ReportEvidence = { ...period, projects: [], total_message_count: 0, undated_message_count: 0,
  input_revision: [], input_complete: true, complete: true, has_more: false, next_offset: null, next_char_offset: null, source_sync_errors: {}, evidence_issues: [],
};
export const settings: ReportSettings = {
  allow_outbound: true, protocol: "openai", base_url: "https://supplier.invalid/v1", api_key_env: "TEST_ONLY_KEY",
  credential_source: "environment", dsh_home: "", extraction_model: "extract", writing_model: "write", openai_token_parameter: "max_completion_tokens",
  anthropic_version: "2026-10-21", input_chars: 24000, output_tokens: 4096, max_calls: 80, timeout_seconds: 90,
  schedule: { enabled: false, time: "18:30", timezone: "UTC", style: "balanced" }, key_present: true, ready: true, configuration_error: null,
};
export function report(report_id = id(500), revision = 1): GeneratedReport {
  return { ...period, report_id, revision, report_type: "weekly", style: "balanced", content_md: "Reviewed work", projects: [], warnings: [],
    input_complete: true, stale: false, created_at_ms: 0, generation: { calls: 1, cache_hits: 0, snapshot_hits: 57, extraction_model: "extract", writing_model: "write" },
    request: { ...period, report_type: "weekly", style: "balanced" } };
}
export function job(state: ReportJob["state"], kind: ReportJob["kind"] = "generate"): ReportJob {
  return { job_id: id(600), kind, state, cancel_requested: false, selection: { ...period, report_type: "weekly", style: "balanced" },
    target_report_id: kind === "rewrite" ? id(500) : null, report_id: state === "succeeded" ? id(500) : null, error: null, progress: { calls: 1 } };
}
export function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
