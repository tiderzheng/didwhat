import { useMemo, useState } from "react";
import {
  Calendar,
  ChartNoAxesCombined,
  FolderKanban,
  Inbox,
  RefreshCw,
  Search,
  Settings,
  Sparkles,
} from "lucide-react";
import { patchSession, renameProject, triggerSync, type ProjectQuery } from "./api";
import type { ProjectGroup } from "./types";
import { useProjects } from "./useProjects";
import { ProjectCard } from "./components/ProjectCard";
import { SessionDrawer } from "./components/SessionDrawer";
import { SourcesAndRulesView } from "./components/SourcesAndRulesView";
import { ReportWorkbench } from "./components/ReportWorkbench";
import { ReportBacklogView } from "./components/ReportBacklogView";
import { ReportSettingsView } from "./components/ReportSettingsView";
import { ModelUsageView } from "./components/ModelUsageView";

type TabKey = "review" | "report" | "backlog" | "usage" | "settings";
type DateMode = "single" | "range" | "all";

function todayIso(): string {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function shiftIso(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() + days);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export default function App() {
  const [tab, setTab] = useState<TabKey>("review");
  const [reportOpened, setReportOpened] = useState(false);
  const [dateMode, setDateMode] = useState<DateMode>("single");
  const [singleDate, setSingleDate] = useState<string>(todayIso());
  const [dateFrom, setDateFrom] = useState<string>(shiftIso(-6));
  const [dateTo, setDateTo] = useState<string>(todayIso());
  const [activePreset, setActivePreset] = useState<string | null>("today");

  const [sourceFilter, setSourceFilter] = useState<string>("");
  const [searchInput, setSearchInput] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [includedOnly, setIncludedOnly] = useState<boolean>(false);

  const [syncing, setSyncing] = useState<boolean>(false);
  const [usageRefresh, setUsageRefresh] = useState(0);
  const [syncNotice, setSyncNotice] = useState<{ text: string; failed: boolean } | null>(null);

  const [selectedUid, setSelectedUid] = useState<string | null>(null);
  const selectionError = dateMode === "single" && !singleDate ? "请选择一个日期。"
    : dateMode === "range" && (!dateFrom || !dateTo) ? "请补全开始和结束日期。"
    : dateMode === "range" && dateFrom > dateTo ? "开始日期不能晚于结束日期。" : null;
  const params = useMemo<ProjectQuery | null>(() => selectionError ? null : ({
    source: sourceFilter || undefined, search: searchQuery || undefined, included_only: includedOnly,
    ...(dateMode === "single" ? { date: singleDate } : dateMode === "range" ? { date_from: dateFrom, date_to: dateTo } : {}),
  }), [dateMode, singleDate, dateFrom, dateTo, sourceFilter, searchQuery, includedOnly, selectionError]);
  const { data, loading, mutating, error, refresh: loadProjects, mutate, ready } = useProjects(params);

  const applyPreset = (key: string) => {
    setActivePreset(key);
    const today = todayIso();
    if (key === "today") {
      setDateMode("single");
      setSingleDate(today);
    } else if (key === "yesterday") {
      setDateMode("single");
      setSingleDate(shiftIso(-1));
    } else if (key === "week") {
      const d = new Date();
      const day = d.getDay() || 7; // Mon=1 .. Sun=7
      setDateMode("range");
      setDateFrom(shiftIso(-(day - 1)));
      setDateTo(today);
    } else if (key === "7d") {
      setDateMode("range");
      setDateFrom(shiftIso(-6));
      setDateTo(today);
    } else if (key === "all") {
      setDateMode("all");
    }
  };

  const handleSync = async (full = false, usageOnly = false) => {
    setSyncing(true);
    setSyncNotice(null);
    try {
      const res = await mutate(() => triggerSync(full, usageOnly ? ["codex", "claude", "dsh", "pi", "opencode", "zcode"] : undefined));
      setUsageRefresh(value => value + 1);
      const failures = res.sources.filter((s) => s.error || s.status === "error").map((s) => `${s.source_key}：${s.error || s.status}`);
      setSyncNotice({ failed: !res.ok, text: `${res.ok ? usageOnly ? "历史用量采集完成" : full ? "全量同步完成" : "增量同步完成" : res.status === "partial" ? "部分源同步成功" : "同步失败"}：已提交 ${res.total_upserted} 条更新（跨源合并 ${res.total_merged} 条）。${failures.join("；")}` });
    } catch (e) {
      setSyncNotice({ text: String(e), failed: true });
    } finally {
      setSyncing(false);
    }
  };

  const handleToggleInclude = async (uid: string, current: boolean) => {
    await mutate(() => patchSession(uid, { included_in_report: !current }));
  };

  const handleConfirmRename = async (project: ProjectGroup, name: string) => {
    await mutate(() => renameProject(project.project_name, name, project.project_id));
  };

  const overview = data?.overview;

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Top Navbar */}
      <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex min-w-0 flex-wrap items-center gap-3 sm:gap-6">
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-slate-900 text-sm font-bold text-white">
                D
              </div>
              <div>
                <h1 className="text-sm font-bold tracking-tight text-slate-900">DidWhat</h1>
                <p className="text-[11px] text-slate-500">跨 AI Harness 复盘与汇报工作台</p>
              </div>
            </div>

            <nav className="flex max-w-full flex-wrap items-center gap-1 rounded-xl bg-slate-100 p-1 text-xs font-medium">
              <button
                onClick={() => setTab("review")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition ${
                  tab === "review" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <FolderKanban className="h-3.5 w-3.5" /> 工作复盘
              </button>
              <button
                onClick={() => { setReportOpened(true); setTab("report"); }}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition ${
                  tab === "report" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Sparkles className="h-3.5 w-3.5" /> 汇报工作台
              </button>
              <button
                onClick={() => setTab("backlog")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition ${
                  tab === "backlog" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Inbox className="h-3.5 w-3.5" /> 日报素材库
              </button>
              <button
                onClick={() => setTab("usage")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition ${
                  tab === "usage" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <ChartNoAxesCombined className="h-3.5 w-3.5" /> 模型用量
              </button>
              <button
                onClick={() => setTab("settings")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition ${
                  tab === "settings" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Settings className="h-3.5 w-3.5" /> 设置与映射
              </button>
            </nav>
          </div>

          <button
            onClick={() => void handleSync()}
            disabled={syncing || mutating}
            className="inline-flex items-center gap-1.5 rounded-xl bg-slate-900 px-3.5 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-60"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
            {syncing ? "正在同步..." : "增量同步"}
          </button>
        </div>

        {/* Date Filter Bar */}
        {tab !== "settings" && tab !== "backlog" && (
          <div className="border-t border-slate-100 bg-slate-50/80">
            <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-2.5 sm:px-6">
              <div className="flex flex-wrap items-center gap-2">
                <Calendar className="h-4 w-4 text-slate-400" />
                {[
                  { k: "today", label: "今天" },
                  { k: "yesterday", label: "昨天" },
                  { k: "week", label: "本周" },
                  { k: "7d", label: "近 7 天" },
                  { k: "all", label: "全部" },
                ].map((p) => (
                  <button
                    key={p.k}
                    onClick={() => applyPreset(p.k)}
                    className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                      activePreset === p.k
                        ? "bg-blue-600 text-white"
                        : "bg-white text-slate-600 border border-slate-200 hover:bg-slate-100"
                    }`}
                  >
                    {p.label}
                  </button>
                ))}

                <div className="mx-1 h-4 w-px bg-slate-200" />

                <div className="inline-flex flex-wrap items-center gap-1.5 text-xs">
                  <select
                    value={dateMode}
                    onChange={(e) => {
                      setActivePreset(null);
                      setDateMode(e.target.value as DateMode);
                    }}
                    className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700"
                  >
                    <option value="single">单日</option>
                    <option value="range">日期范围</option>
                    <option value="all">不限日期</option>
                  </select>

                  {dateMode === "single" && (
                    <input
                      type="date"
                      aria-label="日期"
                      value={singleDate}
                      onChange={(e) => {
                        setActivePreset(null);
                        setSingleDate(e.target.value);
                      }}
                      className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs"
                    />
                  )}
                  {dateMode === "range" && (
                    <>
                      <input
                        type="date"
                        aria-label="开始日期"
                        value={dateFrom}
                        onChange={(e) => {
                          setActivePreset(null);
                          setDateFrom(e.target.value);
                        }}
                        className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs"
                      />
                      <span className="text-slate-400">至</span>
                      <input
                        type="date"
                        aria-label="结束日期"
                        value={dateTo}
                        onChange={(e) => {
                          setActivePreset(null);
                          setDateTo(e.target.value);
                        }}
                        className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs"
                      />
                    </>
                  )}
                </div>
              </div>

              {/* Search & included filter */}
              {tab !== "usage" && <div className="flex flex-wrap items-center gap-2">
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    setSearchQuery(searchInput);
                  }}
                  className="relative"
                >
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                  <input
                    value={searchInput}
                    aria-label="搜索会话"
                    title="按 Enter 搜索"
                    onChange={(e) => setSearchInput(e.target.value)}
                    placeholder="全文搜索会话/项目..."
                    className="w-48 rounded-lg border border-slate-200 bg-white py-1 pl-8 pr-3 text-xs focus:border-blue-500 focus:outline-none sm:w-56"
                  />
                </form>
                <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-slate-600 select-none">
                  <input
                    type="checkbox"
                    checked={includedOnly}
                    onChange={(e) => setIncludedOnly(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-slate-300 text-blue-600"
                  />
                  仅看纳入汇报
                </label>
              </div>}
            </div>
          </div>
        )}
      </header>

      {/* Main Content */}
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {syncNotice && (
          <div role="status" className={`mb-4 flex items-center justify-between gap-3 rounded-xl border px-4 py-2.5 text-sm ${syncNotice.failed ? "border-amber-200 bg-amber-50 text-amber-900" : "border-emerald-200 bg-emerald-50 text-emerald-800"}`}>
            <span>{syncNotice.text}</span>
            <button onClick={() => setSyncNotice(null)} className="shrink-0 whitespace-nowrap text-emerald-600 hover:underline">
              关闭
            </button>
          </div>
        )}
        {tab !== "settings" && tab !== "usage" && tab !== "backlog" && (selectionError || (error && error !== syncNotice?.text)) && (
          <div role="alert" className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            <span>{selectionError || error}</span>
            {!selectionError && <button onClick={() => void loadProjects()} disabled={loading || mutating} className="underline">重试加载</button>}
          </div>
        )}

        {tab === "settings" && <div className="space-y-6"><ReportSettingsView /><SourcesAndRulesView mutate={mutate} busy={mutating} /></div>}
        {tab === "backlog" && <ReportBacklogView />}
        {tab === "usage" && <ModelUsageView params={params} selectionError={selectionError} refreshVersion={usageRefresh}
          syncing={syncing} onBackfill={() => handleSync(true, true)} />}
        {reportOpened && <div hidden={tab !== "report"}><ReportWorkbench data={data} busy={!ready || syncing} active={tab === "report"} source={sourceFilter} search={searchQuery}
          onSettings={() => setTab("settings")} onOpen={setSelectedUid} onPeriod={(from, to) => { setDateMode("range"); setDateFrom(from); setDateTo(to); setActivePreset(null); }} /></div>}

        {tab === "review" && (
          <div className="space-y-6">
            {/* Overview Stat Cards */}
            {overview && (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
                  <div className="text-xs text-slate-500">涉及项目数</div>
                  <div className="mt-1 text-2xl font-bold text-slate-900">{overview.project_count}</div>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
                  <div className="text-xs text-slate-500">去重有效会话</div>
                  <div className="mt-1 flex items-baseline gap-2">
                    <span className="text-2xl font-bold text-slate-900">{overview.session_count}</span>
                    <span className="text-xs text-slate-400">纳入 {overview.included_count}</span>
                  </div>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
                  <div className="text-xs text-slate-500">跨源合并（Orca/多开去重）</div>
                  <div className="mt-1 text-2xl font-bold text-teal-700">
                    {overview.merged_cross_source_count}
                  </div>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs">
                  <div className="text-xs text-slate-500">排错 / 摩擦信号</div>
                  <div className="mt-1 text-2xl font-bold text-amber-600">{overview.friction_events}</div>
                </div>
              </div>
            )}

            {/* Source Filter Chips */}
            {overview && Object.keys(overview.source_distribution).length > 0 && (
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-slate-500">按工具筛选：</span>
                <button
                  onClick={() => setSourceFilter("")}
                  className={`rounded-lg px-2.5 py-1 font-medium ${
                    !sourceFilter
                      ? "bg-slate-900 text-white"
                      : "bg-white border border-slate-200 text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  全部
                </button>
                {Object.entries(overview.source_distribution).map(([tag, cnt]) => {
                  const base = tag.split(":")[0];
                  const active = sourceFilter === base;
                  return (
                    <button
                      key={tag}
                      onClick={() => setSourceFilter(active ? "" : base)}
                      className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 font-medium transition ${
                        active
                          ? "border-blue-600 bg-blue-600 text-white"
                          : "border-slate-200 bg-white text-slate-700 hover:bg-slate-100"
                      }`}
                    >
                      <span>{tag}</span>
                      <span className={active ? "text-blue-100" : "text-slate-400"}>{cnt}</span>
                    </button>
                  );
                })}
              </div>
            )}

            {/* Project-First Grouped List */}
            {!data && !error && !selectionError ? (
              <div className="rounded-2xl border border-slate-200 bg-white p-12 text-center text-sm text-slate-400">正在加载项目复盘视图...</div>
            ) : !data || data.projects.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-12 text-center text-sm text-slate-600">
                {selectionError || (error ? "视图未刷新，请重试。" : "当前筛选条件下没有会话记录。")}
              </div>
            ) : (
              <div className="space-y-4">
                <p className="text-xs text-slate-500">{ready ? "活跃会话 · 下列指标为会话全程数据" : "数据正在刷新或等待确认 · 暂不能导出素材"}</p>
                {data.projects.map((project) => <ProjectCard key={project.project_id} project={project} busy={!ready}
                  onOpen={setSelectedUid} onInclude={handleToggleInclude} onRename={handleConfirmRename} />)}
              </div>
            )}
          </div>
        )}
      </main>

      <SessionDrawer
        uid={selectedUid}
        onClose={() => setSelectedUid(null)}
        mutate={mutate}
        busy={mutating}
      />
    </div>
  );
}
