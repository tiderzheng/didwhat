import { requestJson, type ProjectQuery } from "./api";

export type UsageScope = "sessions" | "reports";
export interface UsageMetrics {
  input_tokens: number | null; output_tokens: number | null;
  cache_read_tokens: number | null; cache_write_tokens: number | null;
  other_tokens: number | null; total_tokens: number | null;
  record_count: number; failed_count: number; session_count: number;
  usage_covered_records: number; avg_duration_ms: number | null; cache_hit_rate: number | null; cache_covered_records: number;
}
export interface UsageGroup extends UsageMetrics {
  model?: string; source?: string; stage?: string; project_id?: string | null; project_name?: string;
  sources: string[]; actual_models: string[];
}
export interface ModelUsage {
  scope: UsageScope; date_from: string | null; date_to: string | null; timezone: string;
  granularity: "day" | "month"; summary: UsageMetrics;
  series: (UsageMetrics & { date: string; token_parts: { input_tokens: number; output_tokens: number; cache_read_tokens: number; other_tokens: number } })[];
  models: UsageGroup[]; projects: UsageGroup[]; sources: UsageGroup[]; stages: UsageGroup[];
  model_options: string[]; source_options: string[];
  project_options: { project_id: string; project_name: string }[];
  legacy_report_records: number;
  unallocated_report_usage: UsageMetrics;
  historical_job_attempts: number;
  unallocated: { total_tokens: number; session_count: number; unmetered_sessions: number; backfill_session_count: number;
    models: { model: string; session_count: number; total_tokens: number }[] };
}
export interface UsageQuery extends Pick<ProjectQuery, "date" | "date_from" | "date_to" | "preset"> {
  timezone: string; scope: UsageScope; source?: string; model?: string; project_id?: string; all_time?: boolean;
}

export function fetchModelUsage(params: UsageQuery, signal?: AbortSignal): Promise<ModelUsage> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== "") query.set(key, String(value));
  return requestJson<ModelUsage>(`/api/model-usage?${query}`, { signal });
}

export const tokenNumber = (value: number | null): string => value === null ? "—" : value.toLocaleString("zh-CN");
export const compactNumber = (value: number | null): string => value === null ? "—" :
  value >= 1e9 ? `${(value / 1e9).toFixed(2)}B` : value >= 1e6 ? `${(value / 1e6).toFixed(2)}M` : value >= 1e3 ? `${(value / 1e3).toFixed(1)}K` : String(value);
