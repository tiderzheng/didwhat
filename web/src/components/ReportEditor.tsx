import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import { ArrowDown, ArrowUp, Check, Copy, FileCheck2, Inbox, LoaderCircle, Save, Scissors } from "lucide-react";
import { confirmSnapshots, fetchSnapshot, importReportToBacklog, saveReport } from "../reportApi";
import type { DailySnapshot, DraftEdits, GeneratedReport, ReportReference } from "../reportTypes";
import { ReportEvidenceIssues } from "./ReportEvidenceIssues";
import { downloadReport, plainReport } from "../reportTransfers";
import { reportLabels } from "../reportLabels";

const button = "inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm hover:bg-slate-50 disabled:opacity-50";

function reportDraft(report: GeneratedReport): { key: string; contents: Record<string, string>; order: string[] } {
  return { key: `${report.report_id}:${report.revision}`, contents: Object.fromEntries(report.projects.map((p) => [p.project_id, p.content_md])),
    order: report.projects.map((p) => p.project_id) };
}

export function ReportEditor({ report, busy, blocked, onUpdate, onRewrite, onOpen, onDraftChange, onConfirmed,
  onSimplify, onCancelSimplify, simplifyActive = false, simplifyProgress = null, simplifyError = null }: {
  report: GeneratedReport; busy: boolean; blocked: boolean;
  onUpdate: (value: GeneratedReport) => void; onRewrite: (report: GeneratedReport, id: string, instruction: string) => Promise<void>;
  onOpen: (uid: string) => void; onDraftChange: (value: DraftEdits) => void; onConfirmed: () => void;
  onSimplify?: (report: GeneratedReport, level: number) => Promise<void>;
  onCancelSimplify?: () => void;
  simplifyActive?: boolean;
  simplifyProgress?: { project_current?: number; project_total?: number; simplify_level?: number; simplify_name?: string } | null;
  simplifyError?: string | null;
}) {
  const [mode, setMode] = useState<"read" | "edit">("read");
  const [draft, setDraft] = useState(() => reportDraft(report));
  const current = draft.key === `${report.report_id}:${report.revision}` ? draft : reportDraft(report);
  const { contents, order } = current;
  const [instructions, setInstructions] = useState<Record<string, string>>({});
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [snapshot, setSnapshot] = useState<DailySnapshot | null>(null);
  const [level, setLevel] = useState(0);
  const [requestedLevel, setRequestedLevel] = useState<number | null>(null);
  const guard = useRef(false);
  const levels = report.simplifications?.levels ?? [];
  const maxLevel = levels.reduce((value, item) => Math.max(value, item.level), 0);
  const selected = level === 0 ? null : levels.find((item) => item.level === level) ?? null;
  const shownLevel = selected ? selected.level : 0;
  useEffect(() => {
    setDraft(reportDraft(report));
    setError(null); setNotice(null); setCopied(false);
    setSnapshot(null);
    setLevel(0); setRequestedLevel(null);
  }, [report.report_id, report.revision]);
  useEffect(() => {
    if (requestedLevel === null) return;
    if (levels.some((item) => item.level === requestedLevel)) {
      setLevel(requestedLevel);
      setRequestedLevel(null);
    } else if (!simplifyActive && simplifyError) {
      setRequestedLevel(null);
    }
  }, [requestedLevel, simplifyActive, simplifyError, report.report_id, report.revision, report.simplifications]);
  const dirty = JSON.stringify(order) !== JSON.stringify(report.projects.map((p) => p.project_id)) || report.projects.some((p) => contents[p.project_id] !== p.content_md);
  const edits: DraftEdits = { report_id: report.report_id, revision: report.revision, project_contents: contents, project_order: order, dirty };
  useEffect(() => { onDraftChange(edits); }, [report.report_id, report.revision, contents, order, dirty, onDraftChange]);
  const save = async () => {
    if (!dirty) return report;
    const value = await saveReport(edits); onUpdate(value); return value;
  };
  const run = async (action: () => Promise<void>) => {
    if (guard.current || busy) return;
    guard.current = true; setPending(true); setError(null); setNotice(null);
    try { await action(); } catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };
  const copy = (plain: boolean) => run(async () => {
    const content = selected ? selected.content_md : (await save()).content_md;
    await navigator.clipboard.writeText(plain ? plainReport(content) : content); setCopied(true);
  });
  const exportCurrent = () => run(async () => {
    if (selected) {
      downloadReport(selected.content_md, `DidWhat-${report.date_from}-${report.report_type}-${selected.name}.md`);
      return;
    }
    const value = await save();
    downloadReport(value.content_md, `DidWhat-${value.date_from}-${value.report_type}.md`);
  });
  const move = (id: string, delta: number) => {
    setDraft((previous) => { const base = previous.key === current.key ? previous : current;
      const value = [...base.order]; const index = value.indexOf(id); const target = index + delta;
      if (target >= 0 && target < value.length) [value[index], value[target]] = [value[target], value[index]];
      return { ...base, order: value }; });
  };
  const openReference = async (reference: ReportReference) => {
    if (reference.uid) onOpen(reference.uid);
    else if (reference.snapshot_id) {
      try { setSnapshot(await fetchSnapshot(reference.snapshot_id)); } catch (cause) { setError(String(cause)); }
    }
  };
  const disabled = busy || pending;
  const simplifying = simplifyActive || requestedLevel !== null;
  const generatingLevel = requestedLevel ?? simplifyProgress?.simplify_level ?? null;
  const nextLevel = shownLevel < maxLevel ? shownLevel + 1 : maxLevel < 4 ? maxLevel + 1 : null;
  const simplifyLabel = simplifying
    ? (generatingLevel ? `正在简化第${generatingLevel}档…` : "正在简化…")
    : nextLevel === null ? "已是最简" : maxLevel === 0 ? "一键简化" : "再简化一档";
  const simplifyNext = () => {
    if (disabled || simplifying || !onSimplify || nextLevel === null) return;
    if (shownLevel < maxLevel) { setLevel(shownLevel + 1); return; }
    const target = maxLevel + 1;
    void run(async () => {
      const value = dirty ? await save() : report;
      setRequestedLevel(target);
      await onSimplify(value, target);
    });
  };
  return <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><h2 className="text-lg font-semibold">工作{reportLabels[report.report_type]} · {selected ? `${selected.name}版` : "草稿"}</h2>
        <p className="mt-1 text-sm text-slate-500">{report.date_from}{report.date_to !== report.date_from && " ～ " + report.date_to} · {report.timezone} · 版本 {report.revision}</p></div>
      {!selected && <div className="inline-flex rounded-lg bg-slate-100 p-1 text-sm">
        <button onClick={() => setMode("read")} className={"rounded-md px-3 py-1 " + (mode === "read" ? "bg-white shadow-xs" : "text-slate-600")}>阅读</button>
        <button onClick={() => setMode("edit")} className={"rounded-md px-3 py-1 " + (mode === "edit" ? "bg-white shadow-xs" : "text-slate-600")}>编辑 Markdown</button>
      </div>}
    </div>
    <div className="mt-4 rounded-xl border border-slate-200 bg-slate-50 p-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="报告详略档位" className="inline-flex flex-wrap rounded-lg bg-slate-100 p-1 text-sm">
            <button onClick={() => setLevel(0)} disabled={disabled} className={"rounded-md px-3 py-1 " + (shownLevel === 0 ? "bg-white font-medium shadow-xs" : "text-slate-600")}>详细版</button>
            {levels.map((item) => <button key={item.level} onClick={() => setLevel(item.level)} disabled={disabled} title={`第 ${item.level} 档`}
              className={"rounded-md px-3 py-1 " + (shownLevel === item.level ? "bg-white font-medium shadow-xs" : "text-slate-600")}>{item.name}</button>)}
          </div>
          <span className="text-xs text-slate-500">每档均从详细版原文重新压缩；原文保留，可随时切回。</span>
        </div>
        <button onClick={simplifyNext} disabled={disabled || simplifying || !onSimplify || nextLevel === null}
          className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50">
          {simplifying ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Scissors className="h-4 w-4" />}{simplifyLabel}
        </button>
      </div>
      {simplifying && <p role="status" className="mt-2 text-xs text-slate-600">
        {simplifyProgress?.project_total ? `简化第 ${generatingLevel ?? "下一"} 档：已处理 ${simplifyProgress.project_current || 0} / ${simplifyProgress.project_total} 个项目。` : "正在从详细版压缩生成下一档…"}
        {simplifyActive && onCancelSimplify && <button onClick={onCancelSimplify} className="ml-2 underline">取消简化</button>}</p>}
      {simplifyError && <p role="alert" className="mt-2 rounded-lg bg-red-50 p-2 text-sm text-red-700">{simplifyError}</p>}
    </div>
    {!selected && report.stale && <p role="alert" className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{report.freshness_error?.code === "freshness_unavailable" ? "当前素材暂时无法核验。" : "所选素材已变化。"}历史草稿仍可编辑、保存和复制；重新生成后再重写或确认日快照。</p>}
    {!selected && <ReportEvidenceIssues issues={report.evidence_issues || []} warnings={report.warnings} onOpen={onOpen} />}
    {error && <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p>}
    {notice && <p role="status" className="mt-4 text-sm text-emerald-700">{notice}</p>}
    {selected ? <div className="mt-5" aria-label={`${selected.name}版（只读）`}>
      <p className="text-sm text-slate-500">第 {selected.level} 档 · {selected.name} · 基于详细版原文压缩 · {selected.original_chars} 字 → {selected.chars} 字{selected.terminal && " · 已是最简"}</p>
      <p className="mt-2 rounded-lg bg-slate-50 p-3 text-xs text-slate-500">简化版为只读；原始详细版完整保留，切回“详细版”即可编辑、复制原文或重写。</p>
      <div className="mt-3 text-sm leading-7 text-slate-800 [&_p]:my-2 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6 [&_li]:my-2 [&_h3]:font-semibold [&_pre]:overflow-auto [&_pre]:rounded-lg [&_pre]:bg-slate-50 [&_pre]:p-3">
        <Markdown skipHtml components={{ img: ({ alt }) => <span>{alt || "图片"}</span>, a: ({ href, children }) => <a href={href} target="_blank" rel="noreferrer noopener" className="text-blue-700 underline">{children}</a> }}>{selected.content_md}</Markdown>
      </div>
      <div className="mt-6 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-4">
        <button disabled={disabled} onClick={() => void copy(false)} className={button}>{copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}{copied ? "已复制" : "复制 Markdown"}</button>
        <button disabled={disabled} onClick={() => void copy(true)} className={button}>复制纯文本</button>
        <button disabled={disabled} onClick={() => void exportCurrent()} className={button}>导出 Markdown</button>
        <button disabled={disabled} onClick={() => setLevel(0)} className={button}>返回详细版</button>
      </div>
    </div> : <>
      <div className="mt-5 space-y-6">
        {order.map((id, index) => {
          const project = report.projects.find((p) => p.project_id === id)!;
          return <article key={id} className="border-t border-slate-100 pt-5 first:border-t-0 first:pt-0">
            <div className="mb-3 flex items-center justify-between gap-3">
              <h3 className="text-base font-semibold">{index + 1}. {project.project_name}</h3>
              <div className="flex gap-1"><button title={`上移 ${project.project_name}`} disabled={disabled || index === 0} onClick={() => move(id, -1)} className="rounded p-1.5 hover:bg-slate-100 disabled:opacity-30"><ArrowUp className="h-4 w-4" /></button>
                <button title={`下移 ${project.project_name}`} disabled={disabled || index === order.length - 1} onClick={() => move(id, 1)} className="rounded p-1.5 hover:bg-slate-100 disabled:opacity-30"><ArrowDown className="h-4 w-4" /></button></div>
            </div>
            {mode === "edit" ? <textarea aria-label={`编辑 ${project.project_name} 草稿`} value={contents[id] ?? project.content_md} maxLength={50000} disabled={disabled}
              onChange={(e) => { const text = e.target.value; setDraft((previous) => { const base = previous.key === current.key ? previous : current;
                return { ...base, contents: { ...base.contents, [id]: text } }; }); setCopied(false); }} className="min-h-48 w-full rounded-xl border border-slate-300 p-4 font-mono text-sm leading-7 focus:border-blue-500 focus:outline-none" />
              : <div className="text-sm leading-7 text-slate-800 [&_p]:my-2 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6 [&_li]:my-2 [&_h3]:font-semibold [&_pre]:overflow-auto [&_pre]:rounded-lg [&_pre]:bg-slate-50 [&_pre]:p-3">
                <Markdown skipHtml components={{ img: ({ alt }) => <span>{alt || "图片"}</span>, a: ({ href, children }) => <a href={href} target="_blank" rel="noreferrer noopener" className="text-blue-700 underline">{children}</a> }}>{contents[id] ?? project.content_md}</Markdown>
              </div>}
            <details className="mt-3 rounded-lg bg-slate-50 p-3 text-sm">
              <summary className="cursor-pointer font-medium text-slate-600">参考证据 · {project.items.length} 项提炼</summary>
              {project.items.map((item, n) => <div key={n} className="mt-3 border-t border-slate-200 pt-3">
                <p className="mb-2 text-slate-600">{item.text}</p>
                {item.references.map((reference, m) => <div key={m} className="mb-2 rounded-lg border border-slate-200 bg-white p-3">
                  <p className="whitespace-pre-wrap break-words text-slate-700">{reference.quote}</p>
                  {reference.kind === "manual" ? <span className="mt-2 block text-xs text-slate-500">手动补充</span> : <button onClick={() => void openReference(reference)} className="mt-2 text-xs font-medium text-blue-700 underline">
                    {reference.kind === "snapshot" ? `${reference.date} 已确认日快照` : `查看原始会话 · 消息 ${reference.seq}`}</button>}
                </div>)}
              </div>)}
            </details>
            <div className="mt-3 flex flex-wrap gap-2">
              <input aria-label={`改写 ${project.project_name} 的要求`} maxLength={2000} value={instructions[id] || ""} onChange={(e) => setInstructions((value) => ({ ...value, [id]: e.target.value }))}
                placeholder="局部改写要求，例如更简洁、突出验证与难点" disabled={disabled} className="min-w-48 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
              <button disabled={disabled || blocked || report.stale} onClick={() => void run(async () => { const value = await save(); await onRewrite(value, id, instructions[id] || ""); })} className={button}>重写这个项目</button>
            </div>
          </article>;
        })}
      </div>
      <div className="mt-6 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-4">
        <button disabled={disabled || !dirty} onClick={() => void run(async () => { await save(); setNotice("草稿已保存。"); })} className={button}><Save className="h-4 w-4" />保存修改</button>
        <button disabled={disabled} onClick={() => void copy(false)} className={button}>{copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}{copied ? "已复制" : "复制 Markdown"}</button>
        <button disabled={disabled} onClick={() => void copy(true)} className={button}>复制纯文本</button>
        <button disabled={disabled} onClick={() => void exportCurrent()} className={button}>导出 Markdown</button>
        <button disabled={disabled} onClick={() => void run(async () => {
          const value = await save();
          const res = await importReportToBacklog(value.report_id);
          setNotice(`已转入 ${res.added_count} 条任务到日报素材库${res.skipped_duplicates ? `（已跳过 ${res.skipped_duplicates} 条重复项）` : ""}。`);
        })} className={button}><Inbox className="h-4 w-4" />转入日报素材库</button>
        {report.report_type === "daily" && <button disabled={disabled || blocked || report.stale} onClick={() => void run(async () => { const value = await save(); const result = await confirmSnapshots(value); setNotice(`已确认 ${result.snapshots.length} 个项目日快照，周报可复用。`); onConfirmed(); })}
          className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"><FileCheck2 className="h-4 w-4" />确认并保存日快照</button>}
      </div>
      <p className="mt-3 text-xs text-slate-500">复制、局部重写与确认前会保存修改。提炼缓存命中 {report.generation.cache_hits} 次 · 复用日快照 {report.generation.snapshot_hits} 个。{!!report.generation.json_retries && ` JSON 格式纠正重试 ${report.generation.json_retries} 次。`}</p>
    </>}
    {snapshot && <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/30 p-4" onClick={() => setSnapshot(null)}>
      <section role="dialog" aria-label="日快照详情" className="max-h-[80vh] w-full max-w-2xl overflow-auto rounded-2xl bg-white p-6 shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex justify-between gap-3"><h3 className="font-semibold">{snapshot.date_from} · {snapshot.project_name}</h3><button onClick={() => setSnapshot(null)} className="text-sm text-slate-500">关闭</button></div>
        <pre className="mt-4 whitespace-pre-wrap break-words font-sans text-sm leading-7">{snapshot.content_md}</pre>
        <div className="mt-4 flex flex-wrap gap-2">{snapshot.source_uids.map((uid) => <button key={uid} onClick={() => { setSnapshot(null); onOpen(uid); }} className={button}>原始会话 {uid.slice(0, 8)}</button>)}</div>
      </section>
    </div>}
  </section>;
}
