import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LoaderCircle, Sparkles } from "lucide-react";
import { fetchReportEvidence } from "../api";
import { fetchReportProjects, fetchReportSettings, generateReport, rewriteReport, saveReport, simplifyReport, previewReportResume, preflightReport } from "../reportApi";
import type { DraftEdits, GeneratedReport, ReportSettings, ReportStyle, ReportResumePreview, ReportRetryOptions, ReportPreflight, ReportType } from "../reportTypes";
import type { ProjectsResponse, ReportEvidence } from "../types";
import { useReportJob } from "../useReportJob";
import { useReportSnapshots } from "../useReportSnapshots";
import { useReportHistory } from "../useReportHistory";
import { ReportEditor } from "./ReportEditor";
import { ReportEvidenceIssues } from "./ReportEvidenceIssues";
import { ReportPrepView } from "./ReportPrepView";
import { ReportProjectSelection } from "./ReportProjectSelection";
import { ReportJobStatus } from "./ReportJobStatus";
import { ReportPartialResults } from "./ReportPartialResults";
import { ReportResumePanel } from "./ReportResumePanel";
import { ReportComposeOptions } from "./ReportComposeOptions";
import { ReportHistoryPanel } from "./ReportHistoryPanel";
import { ReportPreparationPanel } from "./ReportPreparationPanel";

export function ReportWorkbench({ data, busy, active, source, search, onSettings, onOpen, onPeriod }: {
  data: ProjectsResponse | null; busy: boolean; active: boolean; source: string; search: string;
  onSettings: () => void; onOpen: (uid: string) => void;
  onPeriod?: (from: string, to: string) => void;
}) {
  const [timezone, setTimezone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "local");
  const [reportType, setReportType] = useState<ReportType>("daily");
  const presetPeriod = useRef<{ from: string; to: string; type: ReportType } | null>(null);
  const [style, setStyle] = useState<ReportStyle>("balanced");
  const [settings, setSettings] = useState<ReportSettings | null>(null);
  const [catalog, setCatalog] = useState<Array<{ project_id: string; project_name: string }>>([]);
  const [configError, setConfigError] = useState<string | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [meta, setMeta] = useState<{ key: string; value: ReportEvidence } | null>(null);
  const [loading, setLoading] = useState(false);
  const [metaError, setMetaError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [notesByPeriod, setNotesByPeriod] = useState<Record<string, Record<string, string>>>({});
  const [excluded, setExcluded] = useState<Record<string, boolean>>({});
  const [orders, setOrders] = useState<Record<string, string[]>>({});
  const [customOrder, setCustomOrder] = useState<Record<string, boolean>>({});
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [resume, setResume] = useState<{ preview: ReportResumePreview; projectIds?: string[] } | null>(null);
  const [preparation, setPreparation] = useState<ReportPreflight | null>(null);
  const [rawOpen, setRawOpen] = useState(false);
  const guard = useRef(false);
  const edits = useRef<DraftEdits | null>(null);
  const freshnessAttempt = useRef("");
  const dateFrom = data?.date_from || "";
  const dateTo = data?.date_to || "";
  const periodKey = JSON.stringify([dateFrom, dateTo, timezone]);
  const scope = JSON.stringify([dateFrom, dateTo, timezone, source, search]);
  const signature = JSON.stringify(data?.projects.flatMap((p) => p.sessions.map((s) => [s.uid, s.included_in_report, s.evidence_revision])));
  const requestKey = JSON.stringify([scope, signature]);
  const latest = useRef(requestKey); latest.current = requestKey;
  const evidence = meta?.key === requestKey ? meta.value : null;
  const selectionKey = JSON.stringify([scope, evidence?.input_revision]);
  const pipeline = useReportJob(selectionKey);
  const notes = notesByPeriod[periodKey] || {};
  const validPeriod = !!dateFrom && !!dateTo;
  const saved = useReportSnapshots(active, dateFrom, dateTo, timezone, reload);
  const past = useReportHistory(active, { date_from: dateFrom, date_to: dateTo, timezone, source, search },
    JSON.stringify([reload, pipeline.job?.state, pipeline.result?.report.report_id, pipeline.result?.report.revision]));
  const snapshots = saved.snapshots;
  const blocked = busy || loading || !evidence || !!metaError;

  useEffect(() => { if (validPeriod) {
    const preset = presetPeriod.current;
    setReportType(preset?.from === dateFrom && preset.to === dateTo ? preset.type : dateFrom === dateTo ? "daily" : "weekly");
  } }, [dateFrom, dateTo]);
  useEffect(() => { setPreparation(null); }, [dateFrom, dateTo, timezone, source, search, reportType, style, notesByPeriod, excluded]);
  useEffect(() => { setResume(null); }, [pipeline.job?.job_id]);
  useEffect(() => {
    if (!active) return;
    const abort = new AbortController(); setConfigError(null); setCatalogError(null); setSettings(null);
    fetchReportSettings(abort.signal).then((value) => { if (!abort.signal.aborted) setSettings(value); }).catch((cause) => { if (!abort.signal.aborted) setConfigError(String(cause)); });
    fetchReportProjects(abort.signal).then((value) => { if (!abort.signal.aborted) setCatalog(value.projects); }).catch((cause) => { if (!abort.signal.aborted) setCatalogError(String(cause)); });
    return () => abort.abort();
  }, [active]);
  useEffect(() => {
    if (!active || busy || !validPeriod) { setLoading(false); return; }
    const abort = new AbortController(); const key = requestKey;
    setLoading(true); setMetaError(null);
    fetchReportEvidence({ date_from: dateFrom, date_to: dateTo, timezone, source, search, metadata_only: true }, abort.signal)
      .then((value) => { if (!abort.signal.aborted && latest.current === key) setMeta({ key, value }); })
      .catch((cause) => { if (!abort.signal.aborted && latest.current === key) setMetaError(String(cause)); })
      .finally(() => { if (!abort.signal.aborted && latest.current === key) setLoading(false); });
    return () => abort.abort();
  }, [active, busy, validPeriod, requestKey, dateFrom, dateTo, timezone, source, search, data, reload]);
  useEffect(() => {
    if (!pipeline.job && evidence) {
      const pending = past.jobs.find((job) => ["queued", "running"].includes(job.state) && !["preprocess", "simplify"].includes(job.kind));
      if (pending) pipeline.restore(pending);
    }
  }, [past.jobs, evidence, pipeline.job, pipeline.restore]);
  useEffect(() => { if (pipeline.job?.state && ["succeeded", "failed", "cancelled", "interrupted"].includes(pipeline.job.state)) setReload((n) => n + 1); }, [pipeline.job?.state]);

  const visible = useMemo(() => {
    const saved = reportType !== "daily" ? snapshots.filter((s) => s.state === "confirmed" && !s.stale) : [];
    const snapshotCount = (id: string) => saved.filter((s) => s.project_id === id).length;
    const values = (evidence?.projects || []).map((project) => ({ ...project, offline: false, snapshot_count: snapshotCount(project.project_id) }));
    for (const snapshot of saved) if (!values.some((p) => p.project_id === snapshot.project_id)) values.push({
      project_id: snapshot.project_id, project_name: snapshot.project_name, session_count: 0, dated_message_count: 0,
      undated_message_count: 0, turn_count: 0, friction_events: 0, evidence_incomplete: false,
      project_key: "", evidence: [], sessions: [], offline: false, snapshot_count: snapshotCount(snapshot.project_id),
    });
    for (const id of Object.keys(notes)) if (!values.some((p) => p.project_id === id)) values.push({
      project_id: id, project_name: catalog.find((p) => p.project_id === id)?.project_name || "离线项目 " + id.slice(0, 8),
      session_count: 0, dated_message_count: 0, undated_message_count: 0, turn_count: 0, friction_events: 0,
      evidence_incomplete: false, project_key: "", evidence: [], sessions: [], offline: true, snapshot_count: 0,
    });
    const rank = orders[periodKey] || [];
    return values.sort((a, b) => { const ai = rank.indexOf(a.project_id), bi = rank.indexOf(b.project_id); return (ai < 0 ? rank.length : ai) - (bi < 0 ? rank.length : bi); });
  }, [evidence, notes, catalog, orders, periodKey, snapshots, reportType]);
  const selected = visible.filter((p) => !excluded[periodKey + p.project_id]);
  const failures = evidence ? Object.entries(evidence.source_sync_errors) : [];
  const selectedIds = new Set(selected.map((p) => p.project_id));
  const issues = evidence?.evidence_issues.filter((issue) => selectedIds.has(issue.project_id)) || [];
  const canGenerate = !blocked && !pipeline.active && !submitting && !!settings?.ready &&
    (selected.some((p) => p.dated_message_count > 0 || p.snapshot_count > 0 || notes[p.project_id]?.trim()) || reportType !== "daily" && !saved.ready);
  const draftChange = useCallback((value: DraftEdits) => { edits.current = value; }, []);
  const savePrevious = async () => { if (edits.current?.dirty) pipeline.update(await saveReport(edits.current)); };
  const continueJob = async (options?: ReportRetryOptions) => {
    if (pipeline.active || guard.current) return;
    guard.current = true; setSubmitting(true); setSubmitError(null);
    try { await savePrevious(); await pipeline.retry(options); setResume(null); }
    catch (cause) { setSubmitError(String(cause)); }
    finally { guard.current = false; setSubmitting(false); }
  };
  const retry = async (projectIds?: string[]) => {
    if (pipeline.active || guard.current || !pipeline.job) return;
    if (!pipeline.job.can_resume) { await continueJob(); return; }
    guard.current = true; setSubmitting(true); setSubmitError(null);
    try { setResume({ preview: await previewReportResume(pipeline.job.job_id), projectIds }); }
    catch (cause) { setSubmitError(String(cause)); }
    finally { guard.current = false; setSubmitting(false); }
  };
  const openReport = async (id: string) => {
    if (pipeline.active || guard.current) return;
    guard.current = true; setSubmitting(true); setSubmitError(null);
    try { await savePrevious(); await pipeline.load(id); }
    catch (cause) { setSubmitError(String(cause)); }
    finally { guard.current = false; setSubmitting(false); }
  };
  const generate = async () => {
    if (!canGenerate || guard.current || !evidence) return;
    guard.current = true; setSubmitting(true); setSubmitError(null);
    const key = selectionKey;
    const selection = { date_from: dateFrom, date_to: dateTo, timezone, report_type: reportType, style, source: source || undefined, search: search || undefined,
      excluded_project_ids: Object.entries(excluded).filter(([key, value]) => value && key.startsWith(periodKey)).map(([key]) => key.slice(periodKey.length)),
      project_order: customOrder[periodKey] ? selected.map((p) => p.project_id) : [],
      notes: selected.filter((p) => notes[p.project_id]?.trim()).map((p) => ({ project_id: p.project_id, text: notes[p.project_id] })),
      expected_input_revision: evidence.input_revision };
    try { await savePrevious(); await pipeline.start(() => generateReport(selection, crypto.randomUUID()), false, key); }
    catch (cause) { setSubmitError(String(cause)); }
    finally { guard.current = false; setSubmitting(false); }
  };
  const inspectScope = async () => {
    if (!evidence || guard.current || pipeline.active) return;
    guard.current = true; setSubmitting(true); setSubmitError(null);
    try { setPreparation(await preflightReport({ date_from: dateFrom, date_to: dateTo, timezone, report_type: reportType, style, source: source || undefined, search: search || undefined,
      excluded_project_ids: visible.filter((p) => !selectedIds.has(p.project_id)).map((p) => p.project_id), notes: selected.filter((p) => notes[p.project_id]?.trim()).map((p) => ({ project_id: p.project_id, text: notes[p.project_id] })) })); }
    catch (cause) { setSubmitError(String(cause)); }
    finally { guard.current = false; setSubmitting(false); }
  };
  const choosePreset = async (preset: string) => {
    if (!onPeriod || guard.current || pipeline.active) return;
    guard.current = true; setSubmitting(true); setSubmitError(null);
    try { const value = await preflightReport({ preset, timezone, source: source || undefined, search: search || undefined });
      presetPeriod.current = { from: value.selection.date_from, to: value.selection.date_to, type: value.selection.report_type };
      onPeriod(value.selection.date_from, value.selection.date_to); setReportType(value.selection.report_type);
    } catch (cause) { setSubmitError(String(cause)); }
    finally { guard.current = false; setSubmitting(false); }
  };
  const move = (id: string, target: number) => {
    const ids = visible.map((p) => p.project_id); const at = ids.indexOf(id);
    if (at < 0 || target < 0 || target >= ids.length) return;
    ids.splice(at, 1); ids.splice(target, 0, id);
    setOrders((value) => ({ ...value, [periodKey]: ids })); setCustomOrder((value) => ({ ...value, [periodKey]: true }));
  };
  const report = pipeline.result?.report;
  const simplifyJob = pipeline.job?.kind === "simplify" ? pipeline.job : null;
  const simplifyError = simplifyJob ? pipeline.error || simplifyJob.error?.message || null : null;
  const simplify = async (value: GeneratedReport, level: number) => {
    if (pipeline.active || submitting) return;
    await pipeline.start(() => simplifyReport(value.report_id, value.revision, level), true, selectionKey);
  };
  const reportMatches = !!report && report.date_from === dateFrom && report.date_to === dateTo && report.timezone === timezone && (report.request.source || "") === source && (report.request.search || "") === search;
  useEffect(() => {
    if (!reportMatches || !report || !evidence || pipeline.result?.key === selectionKey || pipeline.active) return;
    const attempt = JSON.stringify([report.report_id, selectionKey]);
    if (freshnessAttempt.current === attempt) return;
    freshnessAttempt.current = attempt;
    void pipeline.load(report.report_id);
  }, [reportMatches, report?.report_id, evidence, selectionKey, pipeline.active]);

  return <div className="space-y-5">
    <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
      <ReportComposeOptions dateFrom={dateFrom} dateTo={dateTo} timezone={timezone} reportType={reportType} style={style} settings={settings} configError={configError}
        onSettings={onSettings} onTimezone={setTimezone} onType={setReportType} onStyle={setStyle} onPreset={onPeriod ? (preset) => void choosePreset(preset) : undefined} />
      {loading && <p role="status" className="mt-4 text-sm text-slate-500">正在读取本期素材…</p>}
      {metaError && <div role="alert" className="mt-4 flex justify-between gap-3 rounded-lg bg-red-50 p-3 text-sm text-red-700"><span>{metaError}</span><button onClick={() => setReload((n) => n + 1)} className="underline">重新读取</button></div>}
      {!!failures.length && <p role="status" className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">部分来源尚未同步，仍可按已提交证据成稿：{failures.map(([key, message]) => key + "：" + message).join("；")}</p>}
      <ReportEvidenceIssues issues={issues} onOpen={onOpen} />
      {evidence && <ReportProjectSelection projects={visible} selectedCount={selected.length} notes={notes} catalog={catalog} catalogError={catalogError}
        snapshotLoading={reportType !== "daily" && saved.loading} snapshotError={saved.error} onRetrySnapshots={() => setReload((n) => n + 1)}
        ordered={!!customOrder[periodKey]} disabled={pipeline.active || submitting} isIncluded={(id) => !excluded[periodKey + id]}
        onToggle={(id, included) => setExcluded((value) => ({ ...value, [periodKey + id]: !included }))}
        onNote={(id, text) => setNotesByPeriod((value) => ({ ...value, [periodKey]: { ...notes, [id]: text } }))}
        onMove={move} onResetOrder={() => { setCustomOrder((value) => ({ ...value, [periodKey]: false })); setOrders((value) => ({ ...value, [periodKey]: [] })); }}
        onAdd={(id) => setNotesByPeriod((value) => ({ ...value, [periodKey]: { ...notes, [id]: "" } }))} />}
      {submitError && <p role="alert" className="mt-4 text-sm text-red-700">{submitError}</p>}
      {preparation && <p role="status" className="mt-4 rounded-lg bg-slate-50 p-3 text-sm">本期 {preparation.active_project_days} 个活跃项目日 · {preparation.projects.filter((p) => p.draft_ready).length} 个项目稿可直接复用 · 预计至少 {preparation.estimated_calls[0]} 次调用（分包与重试会增加，仍受 {preparation.max_calls} 次上限约束）。</p>}
      {preparation?.projects.some((p) => p.requires_snapshot_confirmation) && <p role="alert" className="mt-3 text-sm text-amber-900">{preparation.projects.filter((p) => p.requires_snapshot_confirmation).map((p) => p.project_name).join("、")} 需要按当前会话重新生成并确认相关当日日报；旧人工快照超出本次范围，历史改稿保留，不发送。</p>}
      {evidence && <div className="mt-4"><ReportPreparationPanel disabled={blocked || pipeline.active || submitting || !settings?.ready} onReady={() => setReload((n) => n + 1)}
        selection={{ date_from: dateFrom, date_to: dateTo, timezone, report_type: reportType, style, source: source || undefined, search: search || undefined,
          excluded_project_ids: visible.filter((p) => !selectedIds.has(p.project_id)).map((p) => p.project_id), notes: selected.filter((p) => notes[p.project_id]?.trim()).map((p) => ({ project_id: p.project_id, text: notes[p.project_id] })) }} /></div>}
      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-4">
        <p className="text-sm text-slate-500">先核对范围，复用有效素材，只补做缺口。</p>
        <div className="flex flex-wrap gap-2"><button onClick={() => void inspectScope()} disabled={blocked || pipeline.active || submitting} className="rounded-xl border border-slate-300 px-4 py-2.5 text-sm disabled:opacity-50">检查范围与复用</button><button onClick={() => void generate()} disabled={!canGenerate} className="inline-flex items-center gap-2 rounded-xl bg-blue-600 px-5 py-2.5 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50">{submitting || pipeline.active ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}{submitting ? "正在提交…" : pipeline.active ? "生成进行中…" : "生成新草稿"}</button></div>
      </div>
    </section>
    {pipeline.job && pipeline.job.kind !== "simplify" && <ReportJobStatus job={pipeline.job} active={pipeline.active} pending={pipeline.pending}
      onCancel={() => void pipeline.cancel()} onPause={() => void pipeline.pause()} onRetry={() => void retry()} />}
    {resume && <ReportResumePanel preview={resume.preview} projectIds={resume.projectIds} pending={submitting || pipeline.pending} onContinue={(options) => void continueJob(options)} onClose={() => setResume(null)} />}
    {pipeline.job && pipeline.job.kind !== "simplify" && pipeline.job.state !== "succeeded" && (pipeline.job.progress.project_total || 0) > 0 && <ReportPartialResults job={pipeline.job} onRetryProjects={(ids) => void retry(ids)} />}
    {pipeline.error && pipeline.job?.kind !== "simplify" && pipeline.error !== pipeline.job?.error?.message && <div role="alert" className="flex flex-wrap justify-between gap-2 rounded-xl bg-red-50 p-4 text-sm text-red-700"><span>{pipeline.error}</span><button onClick={() => report && !pipeline.job ? void pipeline.load(report.report_id) : pipeline.refreshProgress()} className="underline">{report && !pipeline.job ? "重新核对草稿" : pipeline.refreshLabel}</button></div>}
    {report && <div hidden={!reportMatches}><ReportEditor report={report} busy={pipeline.active || submitting} blocked={blocked || pipeline.result?.key !== selectionKey}
      onUpdate={pipeline.update} onDraftChange={draftChange} onOpen={onOpen} onConfirmed={() => setReload((n) => n + 1)}
      onRewrite={(value, id, instruction) => pipeline.start(() => rewriteReport(value, id, instruction), true, selectionKey)}
      onSimplify={simplify} onCancelSimplify={() => void pipeline.cancel()} simplifyActive={!!simplifyJob && pipeline.active} simplifyProgress={simplifyJob?.progress || null} simplifyError={simplifyError} /></div>}
    {validPeriod && <ReportHistoryPanel reports={past.reports} jobs={past.jobs} snapshots={snapshots} loading={past.loading} error={past.error} disabled={pipeline.active || submitting}
      onReload={() => setReload((n) => n + 1)} onOpenReport={(id) => void openReport(id)} onRestoreJob={(job) => { pipeline.clearError(); pipeline.restore(job); }} />}
    <details onToggle={(e) => setRawOpen(e.currentTarget.open)} className="rounded-2xl border border-slate-200 bg-white p-5"><summary className="cursor-pointer text-sm font-semibold text-slate-600">核对原始素材／复制给其他 AI 客户端</summary>
      <div className="mt-4"><ReportPrepView data={data} busy={busy || !active || !rawOpen} source={source} search={search} timezone={timezone} defaultReportType={reportType} projectIds={selected.map((p) => p.project_id)} /></div></details>
  </div>;
}
