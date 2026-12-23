import { useMemo, useState, type Dispatch, type SetStateAction } from "react";
import { Pencil, Trash2 } from "lucide-react";
import { deleteBacklogItems, updateBacklogItem } from "../reportApi";
import type { BacklogItem } from "../reportTypes";
import { weekdayLabel } from "./backlogFormat";

const STATUS_ZH: Record<string, string> = {
  completed: "已完成",
  in_progress: "进行中",
  blocked: "阻塞",
  planned: "计划中",
  reviewed: "已核查",
  user_reported: "手动/已编辑",
};

type Props = {
  items: BacklogItem[]; selectedIds: Set<string>; setSelectedIds: Dispatch<SetStateAction<Set<string>>>;
  ready: boolean; composeDate: string; toggleSelect: (id: string) => void; load: () => Promise<void>;
  setError: (value: string | null) => void; setNotice: (value: string | null) => void;
};

export function BacklogItemList({ items, selectedIds, setSelectedIds, ready, composeDate, toggleSelect, load, setError, setNotice }: Props) {
  // Inline edit state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editProject, setEditProject] = useState("");
  const [editText, setEditText] = useState("");
  const [editPlanned, setEditPlanned] = useState("");

  const groupedItems = useMemo(() => {
    const map = new Map<string, BacklogItem[]>();
    for (const item of items) {
      const list = map.get(item.project_name) || [];
      list.push(item);
      map.set(item.project_name, list);
    }
    return [...map.entries()];
  }, [items]);

  const handleToggleOne = async (item: BacklogItem) => {
    if (!ready) return;
    setError(null);
    try {
      await updateBacklogItem(item.item_id, {
        reported: !item.reported,
        reported_date: !item.reported ? composeDate : null,
      });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "更新状态失败");
    }
  };

  const handleDeleteOne = async (itemId: string) => {
    if (!ready) return;
    setError(null);
    try {
      await deleteBacklogItems([itemId]);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除失败");
    }
  };


  const startEdit = (item: BacklogItem) => {
    if (!ready) return;
    setEditingId(item.item_id);
    setEditProject(item.project_name);
    setEditText(item.text);
    setEditPlanned(item.planned_date || "");
  };

  const saveEdit = async (itemId: string) => {
    setError(null);
    try {
      await updateBacklogItem(itemId, {
        project_name: editProject.trim(),
        text: editText.trim(),
        planned_date: editPlanned.trim() || null,
      });
      setEditingId(null);
      setNotice("已更新素材内容。");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败");
    }
  };


  return (
    <fieldset disabled={!ready} className="min-w-0">
      {/* Material Pool Items Grouped by Project */}
      {groupedItems.length === 0 ? (
        <section className="rounded-xl border border-dashed border-gray-300 bg-white p-10 text-center">
          <p className="text-sm font-medium text-gray-700">当前筛选下还没有日报素材</p>
          <p className="mt-1 text-xs text-gray-500">
            你可以在“汇报工作台”生成汇报后点击 <strong>转入日报素材库</strong>，或点击右上角 <strong>手动添加素材</strong>。
          </p>
        </section>
      ) : (
        <div className="space-y-4">
          {groupedItems.map(([projectName, projectItems]) => (
            <section key={projectName} className="rounded-xl border border-gray-200 bg-white p-4 space-y-2.5">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-gray-900">{projectName} <span className="font-normal text-gray-400">({projectItems.length})</span></h3>
                <button
                  disabled={!ready}
                  onClick={() => setSelectedIds((prev) => {
                    if (!ready) return prev;
                    const next = new Set(prev);
                    const allSelected = projectItems.every((i) => next.has(i.item_id));
                    projectItems.forEach((i) => (allSelected ? next.delete(i.item_id) : next.add(i.item_id)));
                    return next;
                  })}
                  className="text-xs text-blue-600 hover:underline"
                >
                  {projectItems.every((i) => selectedIds.has(i.item_id)) ? "取消全选本项目" : "全选本项目"}
                </button>
              </div>
              <div className="space-y-2">
                {projectItems.map((item) => {
                  const isEditing = editingId === item.item_id;
                  const checked = selectedIds.has(item.item_id);
                  return (
                    <div key={item.item_id} className={`rounded-lg border p-3 transition-colors ${checked ? "border-blue-300 bg-blue-50/40" : item.reported ? "border-gray-200 bg-gray-50/70" : "border-gray-200 bg-white"}`}>
                      {isEditing ? (
                        <div className="space-y-2">
                          <div className="grid gap-2 sm:grid-cols-2">
                            <input value={editProject} onChange={(e) => setEditProject(e.target.value)} className="rounded border border-gray-200 px-2.5 py-1.5 text-xs" />
                            <input type="date" value={editPlanned} onChange={(e) => setEditPlanned(e.target.value)} className="rounded border border-gray-200 px-2.5 py-1.5 text-xs" />
                          </div>
                          <textarea rows={2} value={editText} onChange={(e) => setEditText(e.target.value)} className="w-full rounded border border-gray-200 p-2 text-sm" />
                          <div className="flex justify-end gap-2">
                            <button onClick={() => setEditingId(null)} className="rounded border border-gray-200 px-2.5 py-1 text-xs">取消</button>
                            <button onClick={() => void saveEdit(item.item_id)} className="rounded bg-blue-600 px-3 py-1 text-xs text-white">保存</button>
                          </div>
                        </div>
                      ) : (
                        <div className="flex items-start gap-3">
                          <input type="checkbox" disabled={!ready} checked={checked} onChange={() => toggleSelect(item.item_id)} className="mt-1 h-4 w-4 rounded border-gray-300 text-blue-600" />
                          <div className="min-w-0 flex-1 space-y-1.5">
                            <p className={`text-sm leading-relaxed ${item.reported ? "text-gray-500 line-through decoration-gray-300" : "text-gray-900"}`}>{item.text}</p>
                            <div className="flex flex-wrap items-center gap-1.5 text-xs">
                              {item.reported ? (
                                <span className="rounded-full bg-emerald-100 px-2 py-0.5 font-medium text-emerald-700">已写日报{item.reported_date ? ` · ${item.reported_date}` : ""}</span>
                              ) : (
                                <span className="rounded-full bg-blue-100 px-2 py-0.5 font-medium text-blue-700">待报</span>
                              )}
                              {item.planned_date && (
                                <span title={item.plan_rationale || undefined} className="rounded-full bg-indigo-100 px-2 py-0.5 font-medium text-indigo-700">
                                  计划：{item.planned_date} {weekdayLabel(item.planned_date)}
                                </span>
                              )}
                              <span className="rounded bg-gray-100 px-1.5 py-0.5 text-gray-600">{STATUS_ZH[item.work_status] || item.work_status}</span>
                              {item.source_date && <span className="text-gray-400">来源日：{item.source_date}</span>}
                            </div>
                            {item.plan_rationale && (
                              <div className="text-xs text-indigo-600">AI 排期理由：{item.plan_rationale}</div>
                            )}
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            <button onClick={() => void handleToggleOne(item)} title={item.reported ? "取消已写日报标记" : "标为已写日报"} className={`rounded-md border px-2 py-1 text-xs ${item.reported ? "border-gray-200 text-gray-600 hover:bg-gray-100" : "border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100"}`}>
                              {item.reported ? "恢复待报" : "标已报"}
                            </button>
                            <button onClick={() => startEdit(item)} title="编辑" className="rounded-md p-1.5 text-gray-400 hover:bg-gray-100 hover:text-gray-700">
                              <Pencil className="h-3.5 w-3.5" />
                            </button>
                            <button onClick={() => void handleDeleteOne(item.item_id)} title="删除" className="rounded-md p-1.5 text-gray-400 hover:bg-red-50 hover:text-red-600">
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}
    </fieldset>
  );
}

