import { useRef, useState } from "react";
import { ArrowDown, ArrowUp, GripVertical, Plus } from "lucide-react";

const input = "rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-blue-500 focus:outline-none";

interface ProjectChoice {
  project_id: string; project_name: string; session_count: number; dated_message_count: number;
  offline: boolean; snapshot_count: number;
}

export function ReportProjectSelection({ projects, selectedCount, notes, catalog, catalogError, ordered, disabled,
  isIncluded, onToggle, onNote, onMove, onResetOrder, onAdd, snapshotLoading, snapshotError, onRetrySnapshots }: {
  projects: ProjectChoice[]; selectedCount: number; notes: Record<string, string>;
  catalog: Array<{ project_id: string; project_name: string }>; catalogError: string | null;
  ordered: boolean; disabled: boolean; isIncluded: (id: string) => boolean;
  onToggle: (id: string, included: boolean) => void; onNote: (id: string, text: string) => void;
  onMove: (id: string, target: number) => void; onResetOrder: () => void; onAdd: (id: string) => void;
  snapshotLoading: boolean; snapshotError: string | null; onRetrySnapshots: () => void;
}) {
  const dragged = useRef<string | null>(null);
  const [addProject, setAddProject] = useState("");
  return <div className="mt-5 space-y-3">
    {snapshotLoading && <p role="status" className="text-sm text-slate-500">正在读取日快照列表；生成服务会完整读取，并遵循已排除的项目。</p>}
    {snapshotError && <p role="status" className="text-sm text-amber-900">{snapshotError}。仍可生成，服务会直接核对日快照。<button onClick={onRetrySnapshots} className="ml-2 underline">重新读取日快照</button></p>}
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-semibold">{snapshotLoading || snapshotError ? "已显示项目" : "本次汇报项目"} · {selectedCount} 个</h3>
      <button disabled={disabled} onClick={onResetOrder} className="text-xs text-blue-700 underline disabled:opacity-50">
        {ordered ? "恢复 AI 价值排序" : "AI 将按价值排序，可拖拽固定顺序"}
      </button>
    </div>
    {projects.map((project, index) => <div key={project.project_id} draggable={!disabled}
      onDragStart={() => { dragged.current = project.project_id; }} onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => { e.preventDefault(); if (!disabled && dragged.current) onMove(dragged.current, index); dragged.current = null; }}
      className="rounded-xl border border-slate-200 bg-slate-50/60 p-4">
      <div className="flex items-center gap-2">
        <GripVertical className="h-4 w-4 text-slate-400" />
        <label className="flex flex-1 items-center gap-2 text-sm font-semibold">
          <input aria-label={`纳入项目 ${project.project_name}`} type="checkbox" disabled={disabled} checked={isIncluded(project.project_id)}
            onChange={(e) => onToggle(project.project_id, e.target.checked)} className="h-4 w-4" />{project.project_name}
        </label>
        <button title={`上移项目 ${project.project_name}`} disabled={disabled || index === 0} onClick={() => onMove(project.project_id, index - 1)}
          className="rounded p-1.5 hover:bg-slate-200 disabled:opacity-30"><ArrowUp className="h-4 w-4" /></button>
        <button title={`下移项目 ${project.project_name}`} disabled={disabled || index === projects.length - 1} onClick={() => onMove(project.project_id, index + 1)}
          className="rounded p-1.5 hover:bg-slate-200 disabled:opacity-30"><ArrowDown className="h-4 w-4" /></button>
      </div>
      <p className="mt-1 text-xs text-slate-500">
        {project.offline ? "离线工作补充" : `${project.session_count} 个会话 · ${project.dated_message_count} 条有日期证据`}
        {project.snapshot_count > 0 && ` · ${project.snapshot_count} 个已确认日快照`}
      </p>
      {!project.offline && !project.dated_message_count && !project.snapshot_count && <p className="mt-2 text-sm text-amber-800">暂无本期有日期证据；补充工作备注后可纳入报告。</p>}
      <textarea aria-label={`${project.project_name} 离线工作备注`} value={notes[project.project_id] || ""}
        onChange={(e) => onNote(project.project_id, e.target.value)} disabled={disabled} maxLength={12000} rows={2}
        className={input + " mt-3 w-full resize-y"} placeholder="补充未经过 AI 的工作，例如评审、沟通或线下验证；没有可留空。" />
    </div>)}
    <div className="flex flex-wrap items-center gap-2">
      <select aria-label="离线备注项目" value={addProject} disabled={disabled} onChange={(e) => setAddProject(e.target.value)} className={input}>
        <option value="">为其他项目补充离线工作…</option>
        {catalog.filter((p) => !projects.some((v) => v.project_id === p.project_id)).map((p) => <option key={p.project_id} value={p.project_id}>{p.project_name}</option>)}
      </select>
      <button disabled={disabled || !addProject} onClick={() => { onAdd(addProject); setAddProject(""); }}
        className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50"><Plus className="h-4 w-4" />添加</button>
    </div>
    {catalogError && <p className="text-xs text-red-700">离线项目列表加载失败：{catalogError}</p>}
    {!projects.length && <p className="text-sm text-slate-500">没有已勾选会话的本期证据，可为已有项目补充离线工作。</p>}
  </div>;
}
