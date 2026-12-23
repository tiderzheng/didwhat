import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Eye, LoaderCircle, Plus, Power, Trash2, Database, FolderTree, XCircle } from "lucide-react";
import { deleteRule, fetchRules, fetchSources, setSourceEnabled, upsertRule } from "../api";
import type { ProjectRule, SourceInfo } from "../types";
import { ArchiveAndStorageCard } from "./ArchiveAndStorageCard";
import { SourceBadge } from "./SourceBadge";
import type { Mutate } from "../useProjects";

const UNHEALTHY_SOURCE_STATUSES = ["error", "partial", "syncing", "unsupported", "detected_unadapted"];

function isUnadaptedSource(source: SourceInfo): boolean {
  return source.adapted === false || source.last_status === "detected_unadapted";
}

function sourceStatusLabel(source: SourceInfo): string {
  if (isUnadaptedSource(source)) return "已发现（暂未适配）";
  if (!source.enabled) return "已禁用";
  if (source.exists && source.adapted !== false && !UNHEALTHY_SOURCE_STATUSES.includes(source.last_status)) {
    return "已启用";
  }
  if (source.last_status === "unsupported") return "格式不支持";
  if (source.last_status === "error") return "同步失败";
  if (source.last_status === "partial") return "部分同步失败";
  if (source.last_status === "syncing") return "同步中";
  return "未安装";
}

export function SourcesAndRulesView({ mutate, busy }: { mutate: Mutate; busy: boolean }) {
  const [sources, setSources] = useState<SourceInfo[]>([]);
  const [rules, setRules] = useState<ProjectRule[]>([]);
  const [pattern, setPattern] = useState("");
  const [matchType, setMatchType] = useState<"path_prefix" | "repo" | "keyword" | "regex">("path_prefix");
  const [projectName, setProjectName] = useState("");
  const [priority, setPriority] = useState(100);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [togglingKey, setTogglingKey] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const requests = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const addReqId = useRef(0);
  const deleteReqId = useRef(0);
  const toggleReqId = useRef(0);

  const loadAll = useCallback(async () => {
    if (!mounted.current) return;
    const id = ++requests.current;
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setLoading(true);
    setError(null);
    try {
      const [sRes, rRes] = await Promise.all([fetchSources(abort.signal), fetchRules(abort.signal)]);
      if (mounted.current && id === requests.current && !abort.signal.aborted) {
        setSources(sRes.sources);
        setRules(rRes.rules);
      }
    } catch (cause) {
      if (mounted.current && id === requests.current && !abort.signal.aborted) setError(String(cause));
    } finally {
      if (mounted.current && id === requests.current && !abort.signal.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void loadAll();
    return () => {
      mounted.current = false;
      requests.current++;
      addReqId.current++;
      deleteReqId.current++;
      toggleReqId.current++;
      controller.current?.abort();
    };
  }, [loadAll]);

  const handleAddRule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pattern.trim() || !projectName.trim()) return;
    const id = ++addReqId.current;
    setError(null);
    setNotice(null);
    try {
      const res = await mutate(() => upsertRule({
        pattern: pattern.trim(),
        match_type: matchType,
        project_name: projectName.trim(),
        priority,
      }));
      if (!mounted.current || id !== addReqId.current) return;
      setNotice(`已保存规则 #${res.rule_id}，自动重算并更新了 ${res.recomputed_sessions} 条会话的项目归属。`);
      setPattern("");
      setProjectName("");
      await loadAll();
    } catch (cause) {
      if (mounted.current && id === addReqId.current) setError(String(cause));
    }
  };

  const handleDeleteRule = async (id: number) => {
    const actionId = ++deleteReqId.current;
    setError(null);
    setNotice(null);
    try {
      const res = await mutate(() => deleteRule(id));
      if (!mounted.current || actionId !== deleteReqId.current) return;
      setNotice(`已删除规则 #${id}，重算更新了 ${res.recomputed_sessions} 条会话。`);
      await loadAll();
    } catch (cause) {
      if (mounted.current && actionId === deleteReqId.current) setError(String(cause));
    }
  };

  const handleToggleSource = async (source: SourceInfo) => {
    if (isUnadaptedSource(source) || busy || loading || togglingKey !== null) return;
    const actionId = ++toggleReqId.current;
    setSourceError(null);
    setTogglingKey(source.source_key);
    try {
      await mutate(() => setSourceEnabled(source.source_key, !source.enabled));
      if (!mounted.current || actionId !== toggleReqId.current) return;
      await loadAll();
      if (!mounted.current || actionId !== toggleReqId.current) return;
      setSourceError(null);
    } catch (cause) {
      if (mounted.current && actionId === toggleReqId.current) setSourceError(String(cause));
    } finally {
      if (mounted.current && actionId === toggleReqId.current) setTogglingKey(null);
    }
  };

  const adaptedCount = sources.filter((s) => !isUnadaptedSource(s)).length;
  const enabledCount = sources.filter((s) => !isUnadaptedSource(s) && s.enabled).length;
  const pendingCount = sources.filter(isUnadaptedSource).length;

  return (
    <div className="space-y-6">
      {error && <div role="alert" className="flex items-center justify-between gap-3 rounded-xl bg-red-50 p-4 text-sm text-red-700"><span>{error}</span><button onClick={() => void loadAll()} disabled={busy || loading} className="underline">重试加载</button></div>}
      {loading && <p className="text-sm text-slate-500">正在刷新数据源与规则...</p>}
      {/* Sources Table */}
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex items-center gap-2">
          <Database className="h-5 w-5 text-slate-700" />
          <h2 className="text-base font-semibold text-slate-900">本地 AI Harness 数据源</h2>
        </div>
        <div className="mt-1 flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm text-slate-500">
            自动发现本机 Harness 与多开实例，读取原会话并统一索引到 DidWhat。
          </p>
          <p className="inline-flex items-center rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-600">
            {`已适配 ${adaptedCount} · 已启用 ${enabledCount} · 待适配发现 ${pendingCount}`}
          </p>
        </div>

        {sourceError && (
          <div role="alert" className="mt-3 flex items-start justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            <span>{sourceError}</span>
            <button type="button" onClick={() => setSourceError(null)} className="shrink-0 underline">关闭</button>
          </div>
        )}

        <div className="mt-4 overflow-x-auto">
          <table className="w-full min-w-[920px] text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-slate-500 [&>th]:whitespace-nowrap">
                <th className="py-2 pr-4 font-medium">来源标识</th>
                <th className="py-2 pr-4 font-medium">名称</th>
                <th className="py-2 pr-4 font-medium">状态</th>
                <th className="py-2 pr-4 font-medium">启用</th>
                <th className="py-2 pr-4 font-medium">已索引会话</th>
                <th className="py-2 font-medium">落盘路径</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {sources.map((s) => {
                const unadapted = isUnadaptedSource(s);
                const status = sourceStatusLabel(s);
                const enabledTone = status === "已启用";
                const disabledTone = status === "已禁用";
                return (
                  <tr key={s.source_key} className="hover:bg-slate-50/70">
                    <td className="py-2.5 pr-4">
                      <SourceBadge tag={s.source_key} />
                    </td>
                    <td className="py-2.5 pr-4 font-medium text-slate-800">{s.display_name}</td>
                    <td className="py-2.5 pr-4">
                      <span
                        className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${
                          enabledTone
                            ? "bg-emerald-50 text-emerald-700"
                            : disabledTone
                              ? "bg-slate-100 text-slate-600"
                              : unadapted
                                ? "bg-blue-50 text-blue-700"
                                : "bg-amber-50 text-amber-800"
                        }`}
                      >
                        {status === "同步中" ? (
                          <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
                        ) : enabledTone ? (
                          <CheckCircle2 className="h-3.5 w-3.5" />
                        ) : disabledTone ? (
                          <Power className="h-3.5 w-3.5" />
                        ) : unadapted ? (
                          <Eye className="h-3.5 w-3.5" />
                        ) : (
                          <XCircle className="h-3.5 w-3.5" />
                        )}
                        {status}
                      </span>
                      {unadapted && s.detected_reason && (
                        <p className="mt-1 max-w-xs text-[11px] text-slate-500">{s.detected_reason}</p>
                      )}
                    </td>
                    <td className="py-2.5 pr-4">
                      {unadapted ? (
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            role="switch"
                            aria-checked={false}
                            aria-label={`${s.source_key} 暂未适配，无法启用`}
                            disabled
                            title="该数据源已发现但暂未适配 DidWhat，暂时无法启用"
                            className="relative inline-flex h-5 w-9 cursor-not-allowed items-center rounded-full bg-slate-200 opacity-60"
                          >
                            <span className="h-4 w-4 translate-x-0.5 rounded-full bg-white shadow-xs" />
                          </button>
                          <span className="text-[11px] text-slate-400">暂未适配</span>
                        </div>
                      ) : (
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            role="switch"
                            aria-checked={s.enabled}
                            aria-label={`${s.enabled ? "禁用" : "启用"}数据源 ${s.source_key}`}
                            aria-busy={togglingKey === s.source_key}
                            disabled={busy || loading || togglingKey !== null}
                            title={s.enabled ? "点击禁用该数据源" : "点击启用该数据源"}
                            onClick={() => handleToggleSource(s)}
                            className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                              s.enabled ? "bg-emerald-500" : "bg-slate-300"
                            }`}
                          >
                            <span
                              className={`inline-flex h-4 w-4 items-center justify-center rounded-full bg-white shadow-xs transition-transform ${
                                s.enabled ? "translate-x-4" : "translate-x-0.5"
                              }`}
                            >
                              {togglingKey === s.source_key && (
                                <LoaderCircle className="h-3 w-3 animate-spin text-slate-500" />
                              )}
                            </span>
                          </button>
                          <span className={`text-[11px] ${s.enabled ? "text-emerald-700" : "text-slate-500"}`}>
                            {togglingKey === s.source_key ? "处理中…" : s.enabled ? "启用" : "禁用"}
                          </span>
                        </div>
                      )}
                    </td>
                    <td className="py-2.5 pr-4 font-mono text-slate-700">{s.session_count}</td>
                    <td className="py-2.5 text-xs text-slate-500">
                      <span className="font-mono">{s.path}</span>
                      {s.last_error && <p className="mt-1 text-red-700">{s.last_error}</p>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <ArchiveAndStorageCard busy={busy || loading} />

      {/* Project Rules */}
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex items-center gap-2">
          <FolderTree className="h-5 w-5 text-slate-700" />
          <h2 className="text-base font-semibold text-slate-900">项目归并规则</h2>
        </div>
        <p className="mt-1 text-xs text-slate-500">
          优先级高于自动 Git/Worktree 识别。适合把多个关联仓库、不同目录或远程服务器排查关键词统一归口到同一个对外汇报项目名下。
        </p>

        {notice && (
          <div className="mt-3 rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-xs text-blue-800">
            {notice}
          </div>
        )}

        <form onSubmit={handleAddRule} className="mt-4 grid grid-cols-1 gap-2.5 sm:grid-cols-12">
          <select
            value={matchType}
            onChange={(e) => setMatchType(e.target.value as ProjectRule["match_type"])}
            className="sm:col-span-2 rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs focus:border-blue-500 focus:outline-none"
          >
            <option value="path_prefix">路径前缀</option>
            <option value="repo">Git 仓库名</option>
            <option value="keyword">标题/路径关键词</option>
            <option value="regex">正则表达式</option>
          </select>
          <input
            placeholder="匹配条件，如 /path/to/project 或 关键词"
            value={pattern}
            onChange={(e) => setPattern(e.target.value)}
            className="sm:col-span-4 rounded-lg border border-slate-300 px-3 py-2 text-xs focus:border-blue-500 focus:outline-none"
          />
          <input
            placeholder="归口后的规范项目名，如 核心平台"
            value={projectName}
            onChange={(e) => setProjectName(e.target.value)}
            className="sm:col-span-3 rounded-lg border border-slate-300 px-3 py-2 text-xs focus:border-blue-500 focus:outline-none"
          />
          <input
            type="number"
            value={priority}
            onChange={(e) => setPriority(Number(e.target.value))}
            title="优先级（数字越小越先匹配）"
            className="sm:col-span-1 rounded-lg border border-slate-300 px-2 py-2 text-xs text-center focus:border-blue-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={busy || loading}
            className="sm:col-span-2 inline-flex items-center justify-center gap-1 rounded-lg bg-slate-900 px-3 py-2 text-xs font-medium text-white hover:bg-slate-800"
          >
            <Plus className="h-3.5 w-3.5" /> 添加并重算
          </button>
        </form>

        <div className="mt-4 divide-y divide-slate-100 rounded-xl border border-slate-200">
          {rules.length === 0 ? (
            <div className="p-4 text-center text-xs text-slate-400">
              尚未添加自定义规则（当前已自动按 Git 主仓库 & Worktree 归口）
            </div>
          ) : (
            rules.map((r) => (
              <div key={r.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-600">
                    p={r.priority}
                  </span>
                  <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[11px] font-medium text-blue-700">
                    {r.match_type}
                  </span>
                  <span className="font-mono text-slate-700">{r.pattern}</span>
                  <span className="text-slate-400">→</span>
                  <span className="font-semibold text-slate-900">{r.project_name}</span>
                </div>
                <button
                  type="button"
                  onClick={() => handleDeleteRule(r.id)}
                  disabled={busy || loading}
                  aria-label={`删除规则 #${r.id}`}
                  className="rounded p-1 text-slate-400 hover:bg-red-50 hover:text-red-600"
                  title="删除规则"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
