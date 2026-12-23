import type { DailySnapshot, ReportJob, ReportSummary } from "../reportTypes";
import { reportLabels } from "../reportLabels";

export function ReportHistoryPanel({ reports, jobs, snapshots, loading, error, disabled, onReload, onOpenReport, onRestoreJob }: {
  reports: ReportSummary[]; jobs: ReportJob[]; snapshots: DailySnapshot[]; loading: boolean; error: string | null; disabled: boolean;
  onReload: () => void; onOpenReport: (id: string) => void; onRestoreJob: (job: ReportJob) => void;
}) {
  const stopped = jobs.filter((job) => ["failed", "cancelled", "interrupted"].includes(job.state) && !["preprocess", "simplify"].includes(job.kind));
  return <section className="rounded-2xl border border-slate-200 bg-white p-5">
    <h3 className="text-sm font-semibold">本期草稿与日快照</h3>
    {error && <p className="mt-2 text-sm text-red-700">历史记录读取失败：{error}<button onClick={onReload} className="ml-2 underline">重试</button></p>}
    <div className="mt-3 flex flex-wrap gap-2">{reports.map((item) => <button key={item.report_id} onClick={() => onOpenReport(item.report_id)} disabled={disabled} className="rounded-lg border border-slate-200 px-3 py-2 text-sm hover:bg-slate-50 disabled:opacity-50">{reportLabels[item.report_type]} · {new Date(item.created_at_ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} · v{item.revision}</button>)}{!reports.length && <span className="text-sm text-slate-500">{loading ? "正在读取历史记录…" : "暂无本期草稿。"}</span>}</div>
    {!!stopped.length && <div className="mt-3 flex flex-wrap gap-2">{stopped.map((job) => <button key={job.job_id} disabled={disabled} onClick={() => onRestoreJob(job)} className="rounded-lg border border-amber-200 px-3 py-2 text-sm text-amber-900 disabled:opacity-50">查看{job.state === "interrupted" ? "中断" : job.state === "cancelled" ? "取消" : "失败"}任务 · {job.job_id.slice(0, 8)}</button>)}</div>}
    <div className="mt-3 space-y-1 text-sm">{snapshots.map((saved) => <p key={saved.snapshot_id} className={saved.stale ? "text-amber-800" : "text-emerald-700"}>{saved.date_from} · {saved.project_name} · {saved.state === "legacy" ? "旧快照需重新确认" : saved.stale ? "素材已变化" : "已确认，可供后续周期复用"}</p>)}</div>
  </section>;
}
