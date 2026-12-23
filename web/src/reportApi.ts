import { requestJson } from "./api";
import type { BacklogComposition, BacklogItem, BacklogListResponse, BacklogSpreadPlan, CredentialSource, DailySnapshot, DraftEdits, GeneratedReport, HistoryScope, ProviderConfig, ProviderModel, ReportJob, ReportSelection, ReportSettings, ReportStyle, ReportSummary, ReportPreflight, ReportProjectResult, ReportResumePreview, ReportRetryOptions, PartialReport } from "./reportTypes";

export const fetchReportSettings = (signal?: AbortSignal) => requestJson<ReportSettings>("/api/report-settings", { signal });
export function saveReportSettings(value: ReportSettings) {
  const {
    ready: _ready,
    key_present: _key,
    configuration_error: _error,
    provider_statuses: _statuses,
    effective_providers: _effective,
    effective_extraction_provider: _effExt,
    effective_writing_provider: _effWrt,
    providers_synthesized: _synth,
    ...settings
  } = value;
  return requestJson<ReportSettings>("/api/report-settings", { method: "PUT", body: JSON.stringify({ settings }) });
}
export const testReportProvider = (slot: "writing" | "extraction", providerId?: string, modelId?: string) =>
  requestJson<{ ok: boolean; requested_model: string; model: string; provider_id?: string | null }>("/api/report-settings/test", {
    method: "POST",
    body: JSON.stringify({ slot, ...(providerId ? { provider_id: providerId } : {}), ...(modelId ? { model_id: modelId } : {}) }),
  });
export const upsertReportProvider = (
  providerId: string,
  provider: ProviderConfig,
  options?: { api_key?: string; clear_api_key?: boolean; set_active?: "both" | "extraction" | "writing" },
) => requestJson<ReportSettings>(`/api/report-providers/${encodeURIComponent(providerId)}`, {
  method: "PUT",
  body: JSON.stringify({
    provider,
    ...(options?.api_key ? { api_key: options.api_key } : {}),
    ...(options?.clear_api_key ? { clear_api_key: true } : {}),
    ...(options?.set_active ? { set_active: options.set_active } : {}),
  }),
});
export const deleteReportProvider = (providerId: string) =>
  requestJson<ReportSettings>(`/api/report-providers/${encodeURIComponent(providerId)}`, { method: "DELETE" });
export const probeReportModels = (request: {
  provider_id?: string;
  protocol?: "openai" | "anthropic";
  base_url?: string;
  credential_source?: CredentialSource;
  api_key_env?: string;
  api_key?: string;
  dsh_home?: string;
  anthropic_version?: string;
}) => requestJson<{ models: ProviderModel[] }>("/api/report-providers/probe-models", {
  method: "POST",
  body: JSON.stringify(request),
});
export const selectReportModels = (selection: {
  extraction_provider?: string;
  extraction_model?: string;
  writing_provider?: string;
  writing_model?: string;
}) => requestJson<ReportSettings>("/api/report-providers/select", {
  method: "POST",
  body: JSON.stringify(selection),
});
export const fetchReportProjects = (signal?: AbortSignal) => requestJson<{ projects: Array<{ project_id: string; project_name: string }> }>("/api/report-projects", { signal });
export const generateReport = (selection: ReportSelection, requestId: string) => requestJson<ReportJob>("/api/reports/generate", { method: "POST", headers: { "Idempotency-Key": requestId }, body: JSON.stringify(selection) });
export const fetchReportJob = (id: string, signal?: AbortSignal) => requestJson<ReportJob>(`/api/report-jobs/${encodeURIComponent(id)}`, { signal });
export async function fetchReportJobs(signal?: AbortSignal, scope?: HistoryScope) {
  const jobs: ReportJob[] = [];
  let offset = 0;
  while (true) {
    const q = new URLSearchParams();
    for (const [key, value] of Object.entries(scope || {})) q.set(key, value);
    if (offset) q.set("offset", String(offset));
    const page = await requestJson<{ jobs: ReportJob[]; has_more?: boolean; next_offset?: number }>(`/api/report-jobs${q.size ? "?" + q : ""}`, { signal });
    jobs.push(...page.jobs);
    if (!page.has_more) return { jobs };
    if (!Number.isInteger(page.next_offset) || page.next_offset! <= offset) throw new Error("任务分页响应无效，请重新读取。");
    offset = page.next_offset!;
  }
}
export const cancelReportJob = (id: string) => requestJson<ReportJob>(`/api/report-jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" });
export const retryReportJob = (id: string, options?: ReportRetryOptions) => requestJson<ReportJob>(`/api/report-jobs/${encodeURIComponent(id)}/retry`, { method: "POST", ...(options ? { body: JSON.stringify(options) } : {}) });
export const pauseReportJob = (id: string) => requestJson<ReportJob>(`/api/report-jobs/${encodeURIComponent(id)}/pause`, { method: "POST" });
export const preflightReport = (selection: Partial<ReportSelection> & { preset?: string; date?: string }, signal?: AbortSignal) => requestJson<ReportPreflight>("/api/reports/preflight", { method: "POST", body: JSON.stringify(selection), signal });
export const preprocessReport = (selection: Partial<ReportSelection>) => requestJson<ReportJob>("/api/reports/preprocess", { method: "POST", body: JSON.stringify(selection) });
export const fetchPreprocessingStatus = () => requestJson<{ daily_calls: number; daily_max_calls: number; jobs: ReportJob[] }>("/api/report-preprocessing");
export const previewReportResume = (id: string, signal?: AbortSignal) => requestJson<ReportResumePreview>(`/api/report-jobs/${encodeURIComponent(id)}/resume-preview`, { signal });
export const fetchPartialReport = (id: string, signal?: AbortSignal) => requestJson<PartialReport>(`/api/report-jobs/${encodeURIComponent(id)}/partial`, { signal });
export async function fetchReportJobProjects(id: string, signal?: AbortSignal) {
  const projects: ReportProjectResult[] = [];
  let offset = 0;
  while (true) {
    const page = await requestJson<{ projects: ReportProjectResult[]; has_more: boolean; next_offset: number | null }>(`/api/report-jobs/${encodeURIComponent(id)}/projects?offset=${offset}`, { signal });
    projects.push(...page.projects);
    if (!page.has_more) return { projects };
    if (!Number.isInteger(page.next_offset) || page.next_offset! <= offset) throw new Error("项目结果分页无效，请重新读取。");
    offset = page.next_offset!;
  }
}
export const fetchReport = (id: string, signal?: AbortSignal) => requestJson<GeneratedReport>(`/api/reports/${encodeURIComponent(id)}`, { signal });
export const saveReport = (edit: DraftEdits) => requestJson<GeneratedReport>(`/api/reports/${encodeURIComponent(edit.report_id)}`, { method: "PATCH", body: JSON.stringify({ expected_revision: edit.revision, project_contents: edit.project_contents, project_order: edit.project_order }) });
export const rewriteReport = (report: GeneratedReport, projectId: string, instruction: string) => requestJson<ReportJob>(`/api/reports/${encodeURIComponent(report.report_id)}/rewrite`, { method: "POST", body: JSON.stringify({ expected_revision: report.revision, project_id: projectId, instruction }) });
export const simplifyReport = (reportId: string, expectedRevision: number, level: number) => requestJson<ReportJob>(`/api/reports/${encodeURIComponent(reportId)}/simplify`, { method: "POST", body: JSON.stringify({ expected_revision: expectedRevision, level }) });
export const confirmSnapshots = (report: GeneratedReport) => requestJson<{ snapshots: DailySnapshot[] }>(`/api/reports/${encodeURIComponent(report.report_id)}/snapshots`, { method: "POST", body: JSON.stringify({ expected_revision: report.revision }) });
export async function fetchReports(dateFrom: string, dateTo: string, signal?: AbortSignal, scope?: HistoryScope) {
  const reports: ReportSummary[] = [];
  let offset = 0;
  while (true) {
    const q = new URLSearchParams({ date_from: dateFrom, date_to: dateTo });
    for (const [key, value] of Object.entries(scope || {})) q.set(key, value);
    if (offset) q.set("offset", String(offset));
    const page = await requestJson<{ reports: ReportSummary[]; has_more?: boolean; next_offset?: number }>(`/api/reports?${q}`, { signal });
    reports.push(...page.reports);
    if (!page.has_more) return { reports };
    if (!Number.isInteger(page.next_offset) || page.next_offset! <= offset) throw new Error("草稿分页响应无效，请重新读取。");
    offset = page.next_offset!;
  }
}
export function fetchSnapshots(dateFrom: string, dateTo: string, timezone: string, signal?: AbortSignal, offset = 0) {
  const q = new URLSearchParams({ date_from: dateFrom, date_to: dateTo, timezone, offset: String(offset) });
  return requestJson<{ snapshots: DailySnapshot[]; total: number; has_more: boolean; next_offset: number | null }>(`/api/snapshots?${q}`, { signal });
}
export async function fetchAllSnapshots(dateFrom: string, dateTo: string, timezone: string, signal?: AbortSignal) {
  const snapshots: DailySnapshot[] = [];
  let offset = 0;
  while (true) {
    const page = await fetchSnapshots(dateFrom, dateTo, timezone, signal, offset);
    snapshots.push(...page.snapshots);
    if (!page.has_more) return snapshots;
    if (!Number.isInteger(page.next_offset) || page.next_offset! <= offset) throw new Error("日快照分页响应无效，请重新读取。");
    offset = page.next_offset!;
  }
}
export const fetchSnapshot = (id: string) => requestJson<DailySnapshot>(`/api/snapshots/${encodeURIComponent(id)}`);

export function fetchBacklog(filters?: { reported?: boolean; project_name?: string; planned_date?: string; search?: string }, signal?: AbortSignal) {
  const q = new URLSearchParams();
  if (filters?.reported !== undefined) q.set("reported", String(filters.reported));
  if (filters?.project_name) q.set("project_name", filters.project_name);
  if (filters?.planned_date) q.set("planned_date", filters.planned_date);
  if (filters?.search) q.set("search", filters.search);
  return requestJson<BacklogListResponse>(`/api/report-backlog${q.size ? "?" + q : ""}`, { signal });
}
export const createBacklogItem = (payload: { project_name: string; text: string; work_status?: string; source_date?: string; planned_date?: string; tags?: string[] }) =>
  requestJson<BacklogItem>("/api/report-backlog", { method: "POST", body: JSON.stringify(payload) });
export const importReportToBacklog = (reportId: string, projectIds?: string[]) =>
  requestJson<{ added_count: number; skipped_duplicates: number; items: BacklogItem[] }>("/api/report-backlog/import-report", {
    method: "POST",
    body: JSON.stringify({ report_id: reportId, ...(projectIds !== undefined ? { project_ids: projectIds } : {}) }),
  });
export const updateBacklogItem = (itemId: string, changes: Partial<{ project_name: string; text: string; work_status: string; reported: boolean; reported_date: string | null; planned_date: string | null; tags: string[] }>) =>
  requestJson<BacklogItem>(`/api/report-backlog/${encodeURIComponent(itemId)}`, { method: "PATCH", body: JSON.stringify(changes) });
export const batchUpdateBacklog = (payload: { item_ids: string[]; reported?: boolean; reported_date?: string; planned_date?: string; clear_planned_date?: boolean }) =>
  requestJson<{ updated_count: number }>("/api/report-backlog/batch", { method: "POST", body: JSON.stringify(payload) });
export const deleteBacklogItems = (itemIds: string[]) =>
  requestJson<{ deleted_count: number }>("/api/report-backlog/delete", { method: "POST", body: JSON.stringify({ item_ids: itemIds }) });
export const composeBacklogMarkdown = (payload: { item_ids: string[]; title?: string; report_date?: string; mark_reported?: boolean }) =>
  requestJson<BacklogComposition>("/api/report-backlog/compose", { method: "POST", body: JSON.stringify(payload) });
export const planBacklogSpread = (payload: { target_dates: string[]; item_ids?: string[]; style?: ReportStyle; instruction?: string; apply?: boolean }) =>
  requestJson<BacklogSpreadPlan>("/api/report-backlog/plan", { method: "POST", body: JSON.stringify(payload) });
export const applyBacklogPlan = (planId: string) =>
  requestJson<{ ok: boolean; plan_id: string; applied_items: number }>(`/api/report-backlog/plans/${encodeURIComponent(planId)}/apply`, { method: "POST" });
