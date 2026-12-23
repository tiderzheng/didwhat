import type {
  ArchiveInfo,
  CompactStorageResult,
  ExportArchiveResult,
  ProjectRule,
  ProjectsResponse,
  SessionDetail,
  SourceInfo,
  StorageDoctorReport,
  SyncResponse,
  ReportEvidence,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string, public detail?: {
    code?: string; message?: string; conflicts?: Array<{ item_id: string; reason: string }>;
  }) {
    super(`HTTP ${status}: ${message}`);
  }
}

export async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!res.ok) {
    const text = await res.text();
    let message = text;
    let detail: ApiError["detail"];
    try {
      const body = JSON.parse(text);
      message = typeof body.detail === "string" ? body.detail : typeof body.detail?.message === "string" ? body.detail.message : text;
      if (body.detail && typeof body.detail === "object") detail = body.detail;
    } catch { /* Non-JSON server responses retain their readable text. */ }
    throw new ApiError(res.status, message, detail);
  }
  return res.json() as Promise<T>;
}

export interface ProjectQuery {
  date?: string;
  date_from?: string;
  date_to?: string;
  preset?: string;
  source?: string;
  search?: string;
  included_only?: boolean;
}

export function fetchProjects(params: ProjectQuery, signal?: AbortSignal): Promise<ProjectsResponse> {
  const q = new URLSearchParams();
  if (params.preset) q.set("preset", params.preset);
  else if (params.date) q.set("date", params.date);
  else {
    if (params.date_from) q.set("date_from", params.date_from);
    if (params.date_to) q.set("date_to", params.date_to);
  }
  if (params.source) q.set("source", params.source);
  if (params.search?.trim()) q.set("search", params.search.trim());
  if (params.included_only) q.set("included_only", "true");
  const qs = q.toString();
  return requestJson<ProjectsResponse>(`/api/projects${qs ? `?${qs}` : ""}`, { signal });
}

export function fetchSessionDetail(uid: string, params?: { offset?: number; char_offset?: number; source_id?: string }, signal?: AbortSignal): Promise<SessionDetail> {
  const query = new URLSearchParams();
  if (params?.offset != null) query.set("offset", String(params.offset));
  if (params?.char_offset != null) query.set("char_offset", String(params.char_offset));
  if (params?.source_id) query.set("source_id", params.source_id);
  return requestJson<SessionDetail>(`/api/sessions/${encodeURIComponent(uid)}?${query}`, { signal });
}

export function patchSession(
  uid: string,
  payload: { included_in_report?: boolean; project_name?: string; clear_project_override?: boolean }
): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>(`/api/sessions/${encodeURIComponent(uid)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function renameProject(old_name: string, new_name: string, project_id?: string): Promise<{ updated_sessions: number }> {
  return requestJson<{ updated_sessions: number }>("/api/projects/rename", {
    method: "POST",
    body: JSON.stringify({ old_name, new_name, project_id }),
  });
}

export function triggerSync(full = false, sources?: string[]): Promise<SyncResponse> {
  return requestJson<SyncResponse>("/api/sync", {
    method: "POST",
    body: JSON.stringify({ full, sources }),
  });
}

export function fetchSources(signal?: AbortSignal): Promise<{ sources: SourceInfo[] }> {
  return requestJson<{ sources: SourceInfo[] }>("/api/sources", { signal });
}

export function setSourceEnabled(sourceKey: string, enabled: boolean): Promise<{ ok: boolean; source: SourceInfo }> {
  return requestJson<{ ok: boolean; source: SourceInfo }>(`/api/sources/${encodeURIComponent(sourceKey)}`, {
    method: "PATCH",
    body: JSON.stringify({ enabled }),
  });
}

function withOutputDir(path: string, outputDir?: string): string {
  return outputDir ? `${path}?output_dir=${encodeURIComponent(outputDir)}` : path;
}

export function fetchArchiveInfo(outputDir?: string, signal?: AbortSignal): Promise<ArchiveInfo> {
  return requestJson<ArchiveInfo>(withOutputDir("/api/archive", outputDir), { signal });
}

export function exportArchive(payload: {
  full?: boolean;
  output_dir?: string | null;
  sources?: string[] | null;
  included_only?: boolean;
} = {}): Promise<ExportArchiveResult> {
  return requestJson<ExportArchiveResult>("/api/archive/export", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchStorageDoctor(outputDir?: string, signal?: AbortSignal): Promise<StorageDoctorReport> {
  return requestJson<StorageDoctorReport>(withOutputDir("/api/storage/doctor", outputDir), { signal });
}

export function compactStorage(payload: {
  clean_temp?: boolean;
  vacuum?: boolean;
} = {}): Promise<CompactStorageResult> {
  return requestJson<CompactStorageResult>("/api/storage/compact", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchReportEvidence(params: {
  date_from: string; date_to: string; source?: string; search?: string;
  offset?: number; char_offset?: number;
  timezone?: string; max_chars?: number; metadata_only?: boolean;
}, signal?: AbortSignal): Promise<ReportEvidence> {
  const q = new URLSearchParams({ date_from: params.date_from, date_to: params.date_to, timezone: params.timezone || "local" });
  if (params.max_chars != null) q.set("max_chars", String(params.max_chars));
  if (params.metadata_only != null) q.set("metadata_only", String(params.metadata_only));
  if (params.source) q.set("source", params.source);
  if (params.search?.trim()) q.set("search", params.search.trim());
  if (params.offset != null) q.set("offset", String(params.offset));
  if (params.char_offset != null) q.set("char_offset", String(params.char_offset));
  return requestJson<ReportEvidence>(`/api/report-evidence?${q}`, { signal });
}

export function fetchRules(signal?: AbortSignal): Promise<{ rules: ProjectRule[] }> {
  return requestJson<{ rules: ProjectRule[] }>("/api/rules", { signal });
}

export function upsertRule(payload: {
  pattern: string;
  match_type: string;
  project_name: string;
  priority: number;
}): Promise<{ rule_id: number; recomputed_sessions: number }> {
  return requestJson("/api/rules", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteRule(ruleId: number): Promise<{ deleted: boolean; recomputed_sessions: number }> {
  return requestJson(`/api/rules/${ruleId}`, { method: "DELETE" });
}
