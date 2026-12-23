import { useEffect, useState } from "react";
import Markdown from "react-markdown";
import { fetchPartialReport, fetchReportJobProjects } from "../reportApi";
import { downloadReport } from "../reportTransfers";
import type { PartialReport, ReportJob, ReportProjectResult } from "../reportTypes";
import { reportErrorMessage } from "../reportErrors";

export function ReportPartialResults({ job, onRetryProjects }: { job: ReportJob; onRetryProjects: (ids: string[]) => void }) {
  const [loaded, setLoaded] = useState<{ id: string; projects: ReportProjectResult[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [fallback, setFallback] = useState<PartialReport | null>(null);
  const [reload, setReload] = useState(0);
  const [pending, setPending] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  useEffect(() => {
    const abort = new AbortController(); setError(null);
    fetchReportJobProjects(job.job_id, abort.signal).then((value) => {
      if (!abort.signal.aborted) setLoaded({ id: job.job_id, projects: value.projects });
    }).catch((cause) => { if (!abort.signal.aborted) setError(String(cause)); });
    return () => abort.abort();
  }, [job.job_id, job.state, job.progress.project_current, reload]);
  useEffect(() => { setSelected([]); setFallback(null); setNotice(null); }, [job.job_id]);
  const projects = loaded?.id === job.job_id ? loaded.projects : [];
  const missing = projects.filter((p) => p.state === "pending" || p.state === "failed" || p.state === "stale");
  const transfer = async (download: boolean) => {
    if (pending) return;
    setPending(true); setError(null); setNotice(null);
    try {
      const value = await fetchPartialReport(job.job_id);
      setFallback(value);
      if (download) { downloadReport(value.content_md, "DidWhat-部分报告.md"); setNotice("已导出部分报告，包含尚缺项目。"); }
      else { await navigator.clipboard.writeText(value.content_md); setNotice("已复制部分报告，包含尚缺项目。"); }
    } catch (cause) { setError("复制／导出未完成，可在下方手动复制：" + String(cause)); }
    finally { setPending(false); }
  };
  return <section className="rounded-2xl border border-amber-200 bg-white p-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 className="text-lg font-semibold">已保存的项目成果</h2><p className="mt-1 text-sm text-amber-900">部分报告 · 已成稿 {projects.filter((p) => p.state === "written").length} / {projects.length || job.progress.project_total || 0} 个项目</p></div>
      <div className="flex flex-wrap gap-2"><button disabled={pending} onClick={() => void transfer(false)} className="rounded-lg border px-3 py-2 text-sm">复制部分报告</button><button disabled={pending} onClick={() => void transfer(true)} className="rounded-lg border px-3 py-2 text-sm">导出部分报告</button></div>
    </div>
    <p className="mt-2 text-sm text-slate-600">这些成果已写入本地。尚缺项目补齐前不会签发完整稿或确认快照。</p>
    {error && <p role="alert" className="mt-3 text-sm text-red-700">{error}<button className="ml-2 underline" onClick={() => setReload((n) => n + 1)}>重新读取项目成果</button></p>}
    {notice && <p role="status" className="mt-3 text-sm text-emerald-700">{notice}</p>}
    {!!missing.length && <div className="mt-4 rounded-xl bg-amber-50 p-4"><h3 className="font-medium">尚缺项目</h3>
      {missing.map((p) => <label key={p.project_id} className="mt-2 flex items-start gap-2 text-sm"><input type="checkbox" aria-label={`重试项目 ${p.project_name}`} checked={selected.includes(p.project_id)} onChange={(e) => setSelected((ids) => e.target.checked ? [...ids, p.project_id] : ids.filter((id) => id !== p.project_id))} /><span>{p.project_name} · {reportErrorMessage(p.error)}</span></label>)}
      {job.can_resume && <button disabled={!selected.length || pending} onClick={() => onRetryProjects(selected)} className="mt-3 text-sm font-medium text-blue-700 underline">仅重试勾选的缺失项目</button>}
    </div>}
    <div className="mt-5 space-y-5">{projects.map((p) => <article key={p.project_id} className="border-t border-slate-100 pt-4"><h3 className="font-semibold">{p.project_name} · {p.state === "written" ? "已成稿" : p.state === "stale" ? "旧版本需复核" : p.state === "no_facts" ? "无可报告事实" : p.state === "material_gap" ? "材料缺口" : "尚缺"}</h3>
      {p.project && <div className="mt-2 text-sm leading-7 [&_ol]:list-decimal [&_ol]:pl-6 [&_p]:my-2"><Markdown skipHtml components={{ img: ({ alt }) => <span>{alt}</span> }}>{p.project.content_md}</Markdown></div>}
    </article>)}</div>
    {fallback && <details className="mt-4"><summary className="cursor-pointer text-sm">手动复制部分 Markdown</summary><textarea aria-label="部分报告 Markdown" readOnly value={fallback.content_md} className="mt-2 min-h-48 w-full rounded-lg border p-3 text-sm" /></details>}
  </section>;
}
