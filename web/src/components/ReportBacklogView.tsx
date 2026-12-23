import { useCallback, useEffect, useRef, useState } from "react";
import { Calendar, CheckCircle2, Circle, Copy, Plus, RefreshCw, Sparkles, Trash2 } from "lucide-react";
import { batchUpdateBacklog, composeBacklogMarkdown, deleteBacklogItems, fetchBacklog } from "../reportApi";
import type { BacklogListResponse, BacklogSpreadPlan, BacklogComposition } from "../reportTypes";
import { BacklogPlanner } from "./BacklogPlanner";
import { BacklogAddForm } from "./BacklogAddForm";
import { BacklogItemList } from "./BacklogItemList";
import { todayStr, weekdayLabel } from "./backlogFormat";



export function ReportBacklogView() {
  const [data, setData] = useState<BacklogListResponse | null>(null);
  const [statusFilter, setStatusFilter] = useState<"pending" | "reported" | "all">("pending");
  const [projectFilter, setProjectFilter] = useState("");
  const [plannedFilter, setPlannedFilter] = useState("");
  const [search, setSearch] = useState("");
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Compose daily report state
  const [composeDate, setComposeDate] = useState(todayStr());
  const [autoMarkOnCopy, setAutoMarkOnCopy] = useState(true);
  const [composedPreview, setComposedPreview] = useState<BacklogComposition | null>(null);
  const [composing, setComposing] = useState(false);
  const [markPending, setMarkPending] = useState<BacklogComposition | null>(null);

  const [adding, setAdding] = useState(false);


  const [plannerOpen, setPlannerOpen] = useState(false);
  const [activePlan, setActivePlan] = useState<BacklogSpreadPlan | null>(null);

  const filters = {
    reported: statusFilter === "all" ? undefined : statusFilter === "reported",
    project_name: projectFilter || undefined, planned_date: plannedFilter || undefined,
    search: search.trim() || undefined,
  };
  const filterKey = JSON.stringify(filters);
  const filtersRef = useRef(filters);
  filtersRef.current = filters;
  const requestSeq = useRef(0);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const ready = !loading && loadedKey === filterKey;
  const load = useCallback(async () => {
    const sequence = ++requestSeq.current;
    const current = filtersRef.current;
    const key = JSON.stringify(current);
    const isCurrent = () => sequence === requestSeq.current && key === JSON.stringify(filtersRef.current);
    setLoading(true);
    setLoadedKey(null);
    setError(null);
    try {
      const res = await fetchBacklog(current);
      if (!isCurrent()) return;
      setData(res);
      setLoadedKey(key);
      if (res.latest_plan) setActivePlan((prev) => prev || res.latest_plan);
      const validIds = new Set(res.items.map((i) => i.item_id));
      setSelectedIds((prev) => new Set([...prev].filter((id) => validIds.has(id))));
    } catch (e) {
      if (isCurrent()) setError(e instanceof Error ? e.message : "加载素材库失败");
    } finally {
      if (isCurrent()) setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load, filterKey]);
  useEffect(() => () => { ++requestSeq.current; }, []);

  const items = data?.items || [];
  const counts = data?.counts || { total: 0, pending: 0, reported: 0 };


  const toggleSelect = (id: string) => {
    if (!ready) return;
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const selectAllVisible = () => { if (ready) setSelectedIds(new Set(items.map((i) => i.item_id))); };
  const clearSelection = () => setSelectedIds(new Set());

  const copyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setNotice(`已复制${label}到剪贴板。`);
      return true;
    } catch {
      setComposedPreview((prev) => prev?.content_md === text ? prev : {
        content_md: text, item_ids: [], item_count: 0, marked_reported: 0, report_date: "",
      });
      setNotice(`${label}已生成（请从下方预览框手动复制）。`);
      return false;
    }
  };

  const markComposition = async (res: BacklogComposition) => {
    try {
      const marked = await batchUpdateBacklog({ item_ids: res.item_ids, reported: true, reported_date: res.report_date });
      setMarkPending(null);
      setComposedPreview((prev) => prev === res ? { ...res, marked_reported: marked.updated_count } : prev);
      await load();
      setNotice(`已复制 ${res.report_date} 日报（${res.item_count} 条），并将这 ${marked.updated_count} 条标为已写入日报。`);
    } catch (e) {
      setMarkPending(res);
      setNotice("日报已复制，素材打标失败；请重试打标。");
      setError(e instanceof Error ? e.message : "素材打标失败");
    }
  };

  const handleComposeSelected = async () => {
    const ids = [...selectedIds];
    if (!ids.length || !ready || composing) return;
    setError(null);
    setNotice(null);
    setComposing(true);
    const markOnSuccess = autoMarkOnCopy;
    try {
      const res = await composeBacklogMarkdown({
        item_ids: ids,
        report_date: composeDate,
        mark_reported: false,
      });
      setComposedPreview(res);
      const copied = await copyText(res.content_md, ` ${res.report_date} 日报（${res.item_count} 条）`);
      if (copied && markOnSuccess) await markComposition(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : "生成日报失败");
    } finally {
      setComposing(false);
    }
  };

  const handleBatchMark = async (reported: boolean) => {
    const ids = [...selectedIds];
    if (!ids.length || !ready) return;
    setError(null);
    try {
      const res = await batchUpdateBacklog({ item_ids: ids, reported, reported_date: reported ? composeDate : undefined });
      setNotice(reported ? `已将 ${res.updated_count} 条素材标为“已写入日报（${composeDate}）”。` : `已将 ${res.updated_count} 条素材恢复为“待报”。`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "批量打标失败");
    }
  };

  const handleBatchDelete = async () => {
    const ids = [...selectedIds];
    if (!ids.length || !ready) return;
    setError(null);
    try {
      const res = await deleteBacklogItems(ids);
      setNotice(`已删除 ${res.deleted_count} 条素材。`);
      clearSelection();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除素材失败");
    }
  };



  return (
    <div className="space-y-4">
      {/* Top Hero / Stats Bar */}
      <section className="rounded-xl border border-gray-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-gray-900">日报素材库 · 任务暂存与 AI 科学均摊</h2>
            <p className="mt-0.5 text-sm text-gray-500">
              把某天干完的一批工作先转入素材库，按天挑选拼成日报并打标“已写日报”，或直接调用 AI 科学均摊到本周每日日报与周报主线。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button onClick={() => setAdding((v) => !v)} className="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50">
              <Plus className="h-4 w-4" />手动添加素材
            </button>
            <button onClick={() => setPlannerOpen((v) => !v)} className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-1.5 text-sm font-medium text-white hover:bg-indigo-700">
              <Sparkles className="h-4 w-4" />{plannerOpen ? "收起 AI 均摊规划" : "AI 科学均摊与周报建议"}
            </button>
          </div>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          <div className="rounded-lg border border-blue-100 bg-blue-50/70 px-4 py-2.5">
            <div className="text-xs text-blue-700">待报素材</div>
            <div className="text-xl font-semibold text-blue-950">{counts.pending}</div>
          </div>
          <div className="rounded-lg border border-emerald-100 bg-emerald-50/70 px-4 py-2.5">
            <div className="text-xs text-emerald-700">已打标写入日报</div>
            <div className="text-xl font-semibold text-emerald-950">{counts.reported}</div>
          </div>
          <div className="rounded-lg border border-gray-200 bg-gray-50 px-4 py-2.5">
            <div className="text-xs text-gray-500">素材库总计</div>
            <div className="text-xl font-semibold text-gray-900">{counts.total}</div>
          </div>
        </div>
      </section>

      {error && <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>}
      {notice && <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">{notice}</div>}

      <BacklogPlanner open={plannerOpen} selectedIds={selectedIds} pendingCount={counts.pending} ready={ready}
        activePlan={activePlan} setActivePlan={setActivePlan} setError={setError} setNotice={setNotice}
        load={load} copyText={copyText} />

      <BacklogAddForm open={adding} onClose={() => setAdding(false)} load={load} setError={setError} setNotice={setNotice} />

      {/* Filter & Bulk Action Bar */}
      <section className="rounded-xl border border-gray-200 bg-white p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1 rounded-lg bg-gray-100 p-1 text-sm">
            {([
              ["pending", `待报 (${counts.pending})`],
              ["reported", `已写日报 (${counts.reported})`],
              ["all", `全部 (${counts.total})`],
            ] as const).map(([key, label]) => (
              <button key={key} onClick={() => setStatusFilter(key)} className={`rounded-md px-3 py-1 font-medium ${statusFilter === key ? "bg-white text-gray-900 shadow-sm" : "text-gray-600 hover:text-gray-900"}`}>
                {label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select value={projectFilter} onChange={(e) => setProjectFilter(e.target.value)} className="rounded-lg border border-gray-200 px-2.5 py-1.5 text-sm">
              <option value="">全部项目</option>
              {(data?.projects || []).map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
            <select value={plannedFilter} onChange={(e) => setPlannedFilter(e.target.value)} className="rounded-lg border border-gray-200 px-2.5 py-1.5 text-sm">
              <option value="">全部计划日期</option>
              {(data?.planned_dates || []).map((d) => <option key={d} value={d}>{d} {weekdayLabel(d)}</option>)}
            </select>
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索任务关键词…" className="rounded-lg border border-gray-200 px-3 py-1.5 text-sm" />
            <button onClick={() => void load()} className="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2.5 py-1.5 text-sm text-gray-600 hover:bg-gray-50">
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />刷新
            </button>
          </div>
        </div>

        {/* Bulk selection bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-100 pt-3">
          <div className="flex flex-wrap items-center gap-2 text-xs text-gray-600">
            <button disabled={!ready} onClick={selectAllVisible} className="rounded border border-gray-200 px-2 py-1 hover:bg-gray-50 disabled:opacity-40">全选当前（{items.length}）</button>
            {selectedIds.size > 0 && <button onClick={clearSelection} className="rounded border border-gray-200 px-2 py-1 hover:bg-gray-50">取消选择（已选 {selectedIds.size}）</button>}
            <span className="inline-flex items-center gap-1 ml-1">
              <Calendar className="h-3.5 w-3.5 text-gray-400" />日报日期：
              <input type="date" value={composeDate} onChange={(e) => setComposeDate(e.target.value)} className="rounded border border-gray-200 px-2 py-0.5 text-xs" />
            </span>
            <label className="inline-flex items-center gap-1 cursor-pointer">
              <input type="checkbox" checked={autoMarkOnCopy} onChange={(e) => setAutoMarkOnCopy(e.target.checked)} />
              复制时自动标为已写日报
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button disabled={!ready || composing || !selectedIds.size} onClick={() => void handleComposeSelected()} className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-40">
              <Copy className="h-3.5 w-3.5" />拼成今日日报并复制 ({selectedIds.size})
            </button>
            <button disabled={!ready || composing || !selectedIds.size} onClick={() => void handleBatchMark(true)} className="inline-flex items-center gap-1 rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-100 disabled:opacity-40">
              <CheckCircle2 className="h-3.5 w-3.5" />标为已写日报
            </button>
            <button disabled={!ready || composing || !selectedIds.size} onClick={() => void handleBatchMark(false)} className="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-700 hover:bg-gray-50 disabled:opacity-40">
              <Circle className="h-3.5 w-3.5" />取消已报标记
            </button>
            <button disabled={!ready || composing || !selectedIds.size} onClick={() => void handleBatchDelete()} className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs font-medium text-red-700 hover:bg-red-100 disabled:opacity-40">
              <Trash2 className="h-3.5 w-3.5" />删除所选
            </button>
          </div>
        </div>
      </section>

      {/* Composed Markdown Preview */}
      {markPending && <button disabled={composing} onClick={() => void markComposition(markPending)} className="rounded-lg bg-amber-600 px-3 py-2 text-sm text-white">重试打标（{markPending.report_date} · {markPending.item_count} 条）</button>}
      {composedPreview && (
        <section className="rounded-xl border border-blue-200 bg-blue-50/40 p-4 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-sm font-semibold text-blue-950">已生成的日报 Markdown 预览</span>
            <div className="flex items-center gap-2">
              <button onClick={async () => {
                const copied = await copyText(composedPreview.content_md, "日报 Markdown");
                if (copied && autoMarkOnCopy && composedPreview.item_ids.length && !composedPreview.marked_reported) await markComposition(composedPreview);
              }} className="inline-flex items-center gap-1 rounded border border-blue-200 bg-white px-2.5 py-1 text-xs text-blue-700">
                <Copy className="h-3.5 w-3.5" />再次复制
              </button>
              <button onClick={() => setComposedPreview(null)} className="text-xs text-gray-500 hover:text-gray-800">收起</button>
            </div>
          </div>
          <textarea readOnly aria-label="日报 Markdown 手动复制" rows={8} value={composedPreview.content_md} className="w-full rounded-lg border border-blue-100 bg-white p-3 text-sm text-gray-800" />
        </section>
      )}

      {!ready && !error && <p role="status" className="text-sm text-gray-500">正在更新筛选结果…</p>}
      <BacklogItemList items={items} selectedIds={selectedIds} setSelectedIds={setSelectedIds} ready={ready}
        composeDate={composeDate} toggleSelect={toggleSelect} load={load} setError={setError} setNotice={setNotice} />
    </div>
  );
}
