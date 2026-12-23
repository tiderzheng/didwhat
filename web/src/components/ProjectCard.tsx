import { useRef, useState } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronRight, Edit3, Layers, X } from "lucide-react";
import type { ProjectGroup } from "../types";
import { SourceBadge } from "./SourceBadge";

export function ProjectCard({ project: p, busy, onOpen, onInclude, onRename }: {
  project: ProjectGroup; busy: boolean; onOpen: (uid: string) => void;
  onInclude: (uid: string, current: boolean) => Promise<void>;
  onRename: (project: ProjectGroup, name: string) => Promise<void>;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState(p.project_name);
  const [error, setError] = useState<string | null>(null);
  const pending = useRef(false);
  const save = async () => {
    if (pending.current || busy) return;
    if (!name.trim() || name.trim() === p.project_name) { setRenaming(false); return; }
    pending.current = true;
    setError(null);
    try { await onRename(p, name.trim()); setRenaming(false); }
    catch (cause) { setError(String(cause)); }
    finally { pending.current = false; }
  };
  return (
    <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 bg-slate-50/70 px-5 py-3.5">
        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <button aria-label={`展开或收起 ${p.project_name}`} onClick={() => setCollapsed(!collapsed)} className="rounded p-0.5 text-slate-500 hover:bg-slate-200/70">
            {collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </button>
          {renaming ? <div className="flex items-center gap-1.5">
            <input aria-label="项目新名称" value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && void save()} autoFocus disabled={busy}
              className="rounded border border-blue-400 bg-white px-2 py-0.5 text-sm font-semibold focus:outline-none" />
            <button aria-label="保存项目名称" onClick={() => void save()} disabled={busy} className="rounded bg-blue-600 p-1 text-white disabled:opacity-50"><Check className="h-3.5 w-3.5" /></button>
            <button aria-label="取消重命名" onClick={() => setRenaming(false)} disabled={busy} className="rounded bg-slate-200 p-1 text-slate-600"><X className="h-3.5 w-3.5" /></button>
          </div> : <div className="flex items-center gap-2">
            <h2 className="text-base font-bold text-slate-900">{p.project_name}</h2>
            <button aria-label={`重命名 ${p.project_name}`} disabled={busy} onClick={() => { setName(p.project_name); setRenaming(true); }}
              className="rounded p-1 text-slate-400 hover:bg-slate-200/70" title="重命名或合并到同名项目"><Edit3 className="h-3.5 w-3.5" /></button>
          </div>}
          <span className="rounded-full bg-slate-200/80 px-2.5 py-0.5 text-xs font-medium text-slate-700">{p.included_count}/{p.session_count} 会话</span>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
          {p.sources.map((s) => <SourceBadge key={s} tag={s} compact />)}
          <span>全程 {p.turn_count} 轮</span>
          {p.friction_events > 0 && <span className="inline-flex items-center gap-1 rounded-md border border-amber-200 bg-amber-50 px-2 py-0.5 font-medium text-amber-700"><AlertTriangle className="h-3 w-3" /> 摩擦 {p.friction_events}</span>}
        </div>
      </div>
      <div className="truncate border-b border-slate-100 px-5 py-1.5 font-mono text-xs text-slate-500" title={p.project_key}>{p.project_key}</div>
      {error && <div role="alert" className="px-5 py-2 text-sm text-red-700">{error}</div>}
      {!collapsed && <div className="divide-y divide-slate-100">
        {p.sessions.map((s) => <div key={s.uid} className={`flex items-start gap-3 px-5 py-3 hover:bg-slate-50/90 ${s.included_in_report ? "" : "opacity-50"}`}>
          <input type="checkbox" aria-label={`纳入汇报 ${s.title}`} checked={s.included_in_report} disabled={busy}
            onChange={() => { setError(null); void onInclude(s.uid, s.included_in_report).catch((cause) => setError(String(cause))); }}
            className="mt-1 h-4 w-4 rounded border-slate-300 text-blue-600 disabled:cursor-wait" />
          <button onClick={() => onOpen(s.uid)} className="min-w-0 flex-1 text-left">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="break-words text-sm font-medium text-slate-900 hover:text-blue-600">{s.title}</span>
              <span className="font-mono text-xs text-slate-400">{new Date(s.ended_at_ms).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}</span>
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-slate-500">
              {s.sources.map((st) => <SourceBadge key={st} tag={st} compact />)}
              {s.is_merged && <span className="inline-flex items-center gap-0.5 font-medium text-teal-700"><Layers className="h-3 w-3" /> 已去重融合</span>}
              <span>{s.turn_count} 轮</span>
              {s.tool_call_count > 0 && <span>{s.tool_call_count} 次工具</span>}
              {(s.friction.tool_error_count || 0) + (s.friction.retry_count || 0) > 0 && <span className="text-amber-700">排错/重试 {(s.friction.tool_error_count || 0) + (s.friction.retry_count || 0)}</span>}
              {s.git_branch && <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono">{s.git_branch}</span>}
            </div>
          </button>
        </div>)}
      </div>}
    </section>
  );
}
