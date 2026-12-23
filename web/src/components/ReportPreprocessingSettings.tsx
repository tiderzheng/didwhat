import { useState } from "react";
import { cancelReportJob, fetchPreprocessingStatus, fetchReportProjects, pauseReportJob, previewReportResume, retryReportJob } from "../reportApi";
import type { PreprocessingConfig, ReportJob, ReportResumePreview } from "../reportTypes";
import { ReportResumePanel } from "./ReportResumePanel";

export const preprocessingDefaults: PreprocessingConfig = { after_sync: false, idle: false, daily_summary: false, weekly_summary: false, history_backfill: false,
  project_ids: [], source: null, timezone: "local", date_from: "", date_to: "", start_time: "00:00", end_time: "23:59", daily_max_calls: 100, concurrency: 1 };
const input = "mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm";

export function ReportPreprocessingSettings({ value, disabled, onChange }: { value: PreprocessingConfig; disabled: boolean; onChange: (value: PreprocessingConfig) => void }) {
  const [catalog, setCatalog] = useState<Array<{ project_id: string; project_name: string }>>([]);
  const [status, setStatus] = useState<{ daily_calls: number; daily_max_calls: number; jobs: ReportJob[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [preview, setPreview] = useState<ReportResumePreview | null>(null);
  const patch = (changes: Partial<PreprocessingConfig>) => onChange({ ...value, ...changes });
  const inspect = async (catalogOnly: boolean) => {
    setError(null);
    try { if (catalogOnly) setCatalog((await fetchReportProjects()).projects); else setStatus(await fetchPreprocessingStatus()); }
    catch (cause) { setError(String(cause)); }
  };
  const run = async (action: () => Promise<void>) => {
    if (pending) return;
    setPending(true); setError(null);
    try { await action(); } catch (cause) { setError(String(cause)); }
    finally { setPending(false); }
  };
  return <details className="rounded-xl border border-slate-200 p-4"><summary className="cursor-pointer text-sm font-semibold">受控后台预处理 · 默认不发送</summary>
    <p className="mt-3 text-sm text-slate-600">本地活动索引始终更新。以下发送开关各自授权，服务运行时才执行；不会确认快照、覆盖人工稿或把素材标为已报。</p>
    <fieldset disabled={disabled} className="mt-3 space-y-3">
      <div className="grid gap-2 sm:grid-cols-2">{([
        ["after_sync", "同步后增量提取"], ["idle", "空闲时准备当日素材"], ["daily_summary", "准备每日摘要"], ["weekly_summary", "准备本周摘要"], ["history_backfill", "授权补齐以下历史范围"],
      ] as const).map(([name, label]) => <label key={name} className="flex items-center gap-2 text-sm"><input aria-label={label} type="checkbox" checked={value[name]} onChange={(e) => patch({ [name]: e.target.checked })} />{label}</label>)}</div>
      <div className="flex flex-wrap items-center gap-2 text-sm"><button type="button" onClick={() => void inspect(true)} className="underline">选择后台项目</button><span>已选 {value.project_ids.length} 个项目</span></div>
      {!!catalog.length && <div className="flex flex-wrap gap-3">{catalog.map((p) => <label key={p.project_id} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={value.project_ids.includes(p.project_id)} onChange={(e) => patch({ project_ids: e.target.checked ? [...value.project_ids, p.project_id] : value.project_ids.filter((id) => id !== p.project_id) })} />{p.project_name}</label>)}</div>}
      <div className="grid gap-3 sm:grid-cols-3"><label className="text-sm">来源／实例<input aria-label="后台来源" value={value.source || ""} onChange={(e) => patch({ source: e.target.value || null })} placeholder="全部已选项目来源，或 codex:work" className={input} /></label><label className="text-sm">时区<input aria-label="后台时区" value={value.timezone} onChange={(e) => patch({ timezone: e.target.value })} className={input} /></label><label className="text-sm">每日调用上限<input aria-label="后台每日调用上限" type="number" min={1} max={10000} value={value.daily_max_calls} onChange={(e) => patch({ daily_max_calls: Number(e.target.value) })} className={input} /></label>
        <label className="text-sm">允许开始时间<input type="time" value={value.start_time} onChange={(e) => patch({ start_time: e.target.value })} className={input} /></label><label className="text-sm">允许结束时间<input type="time" value={value.end_time} onChange={(e) => patch({ end_time: e.target.value })} className={input} /></label><label className="text-sm">后台并发<input type="number" min={1} max={8} value={value.concurrency} onChange={(e) => patch({ concurrency: Number(e.target.value) })} className={input} /></label></div>
      {value.history_backfill && <div className="grid gap-3 sm:grid-cols-2"><label className="text-sm">历史开始日<input type="date" aria-label="历史补齐开始日" value={value.date_from} onChange={(e) => patch({ date_from: e.target.value })} className={input} /></label><label className="text-sm">历史结束日<input type="date" aria-label="历史补齐结束日" value={value.date_to} onChange={(e) => patch({ date_to: e.target.value })} className={input} /></label></div>}
    </fieldset>
    <button type="button" onClick={() => void inspect(false)} className="mt-4 text-sm text-blue-700 underline">查看后台队列与用量</button>
    {error && <p role="alert" className="mt-2 text-sm text-red-700">{error}</p>}
    {status && <div className="mt-3 space-y-2 text-sm"><p>今日已用 {status.daily_calls} / {status.daily_max_calls} 次</p>{status.jobs.map((job) => <div key={job.job_id} className="flex flex-wrap items-center gap-3">
      <span>{job.selection?.date_from} ～ {job.selection?.date_to} · {job.state} · 已处理 {job.progress.project_current || 0} / {job.progress.project_total || 0} 个项目</span>
      {["queued", "running"].includes(job.state) && <><button type="button" disabled={pending} className="underline" onClick={() => void run(async () => { await pauseReportJob(job.job_id); await inspect(false); })}>暂停</button><button type="button" disabled={pending} className="underline" onClick={() => void run(async () => { await cancelReportJob(job.job_id); await inspect(false); })}>取消</button></>}
      {job.can_resume && <button type="button" disabled={pending || disabled} className="underline" onClick={() => void run(async () => { setPreview(await previewReportResume(job.job_id)); })}>继续准备缺口</button>}
    </div>)}</div>}
    {preview && <div className="mt-3"><ReportResumePanel preview={preview} pending={pending} onClose={() => setPreview(null)} onContinue={(options) => void run(async () => { await retryReportJob(preview.job_id, options); setPreview(null); await inspect(false); })} /></div>}
  </details>;
}
