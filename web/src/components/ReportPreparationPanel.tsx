import { useEffect, useState } from "react";
import { cancelReportJob, fetchReportJob, pauseReportJob, preprocessReport, previewReportResume, retryReportJob } from "../reportApi";
import type { ReportJob, ReportResumePreview, ReportSelection } from "../reportTypes";
import { ReportResumePanel } from "./ReportResumePanel";

const terminal = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

export function ReportPreparationPanel({ selection, disabled, onReady }: { selection: ReportSelection; disabled: boolean; onReady: () => void }) {
  const [job, setJob] = useState<ReportJob | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<ReportResumePreview | null>(null);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    if (!job || terminal.has(job.state)) return;
    const abort = new AbortController(); let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try { const current = await fetchReportJob(job.job_id, abort.signal);
        if (abort.signal.aborted) return;
        setJob(current);
        if (current.state === "succeeded") onReady();
        else if (!terminal.has(current.state)) timer = setTimeout(() => void poll(), 700);
      } catch (cause) { if (!abort.signal.aborted) setError(String(cause)); }
    };
    timer = setTimeout(() => void poll(), 150);
    return () => { abort.abort(); clearTimeout(timer); };
  }, [job?.job_id, reload]);
  const run = async (action: () => Promise<void>) => {
    if (pending) return;
    setPending(true); setError(null);
    try { await action(); } catch (cause) { setError(String(cause)); }
    finally { setPending(false); }
  };
  return <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-3"><div><h3 className="font-semibold">先准备事实与摘要</h3><p className="mt-1 text-slate-600">只处理本次选择，不发布草稿或确认快照。需要发送的缺口仍计入调用预算。</p></div><button disabled={disabled || pending || !!job && !terminal.has(job.state)} onClick={() => void run(async () => { setJob(await preprocessReport(selection)); })} className="rounded-lg border border-slate-300 bg-white px-3 py-2 disabled:opacity-50">准备本期素材</button></div>
    {job && <div className="mt-3 flex flex-wrap items-center gap-3"><span>{job.state === "succeeded" ? "素材已就绪，可生成报告" : terminal.has(job.state) ? "准备已停止" : "正在准备素材"} · 项目 {job.progress.project_current || 0} / {job.progress.project_total || 0} · 调用 {job.progress.calls || 0} 次</span>
      {!terminal.has(job.state) && <><button onClick={() => void run(async () => { setJob(await pauseReportJob(job.job_id)); })} className="underline">暂停准备</button><button onClick={() => void run(async () => { setJob(await cancelReportJob(job.job_id)); })} className="underline">取消准备</button></>}
      {job.can_resume && <button onClick={() => void run(async () => { setPreview(await previewReportResume(job.job_id)); })} className="underline">继续准备缺口</button>}</div>}
    {job?.error && <p className="mt-2 text-amber-900">{job.error.code} · {job.error.message}</p>}
    {error && <p role="alert" className="mt-2 text-red-700">{error}<button onClick={() => { setReload((n) => n + 1); setError(null); }} className="ml-2 underline">重新读取准备任务</button></p>}
    {preview && <ReportResumePanel preview={preview} pending={pending} onClose={() => setPreview(null)} onContinue={(options) => void run(async () => { setJob(await retryReportJob(preview.job_id, options)); setPreview(null); })} />}
  </div>;
}
