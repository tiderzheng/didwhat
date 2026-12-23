import { useEffect, useState } from "react";
import { Activity, ArrowDown, ArrowUp, Cpu, Database, RefreshCw, X } from "lucide-react";
import type { ProjectQuery } from "../api";
import { compactNumber, fetchModelUsage, tokenNumber, type ModelUsage, type UsageQuery, type UsageScope } from "../usageApi";
import { UsageSources, UsageTrend } from "./UsageCharts";

const card = "rounded-2xl border border-slate-200 bg-white p-5 shadow-xs";
const select = "max-w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700";

export function ModelUsageView({ params, selectionError, refreshVersion, syncing, onBackfill }: {
  params: ProjectQuery | null; selectionError: string | null; refreshVersion: number; syncing: boolean; onBackfill: () => Promise<void>;
}) {
  const [scope, setScope] = useState<UsageScope>("sessions");
  const [timezone, setTimezone] = useState("Asia/Shanghai");
  const [source, setSource] = useState("");
  const [model, setModel] = useState("");
  const [project, setProject] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [metric, setMetric] = useState<"tokens" | "records">("tokens");
  const [sort, setSort] = useState<"total_tokens" | "record_count" | "failed_count">("total_tokens");
  const [descending, setDescending] = useState(true);
  const [snapshot, setSnapshot] = useState<{ key: string; value: ModelUsage } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const query: UsageQuery | null = params ? { scope, timezone, source: scope === "sessions" ? source || undefined : undefined,
    model: model || undefined, project_id: project || undefined,
    ...(params.date ? { date: params.date } : params.date_from ? { date_from: params.date_from, date_to: params.date_to } : { all_time: true }) } : null;
  const key = JSON.stringify(query);
  useEffect(() => {
    const abort = new AbortController();
    let current = true;
    setError(null);
    if (!query) { setLoading(false); return; }
    setLoading(true);
    fetchModelUsage(query, abort.signal).then(value => {
      if (current) setSnapshot({ key, value });
    }).catch(cause => { if (current && !abort.signal.aborted) setError(String(cause)); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; abort.abort(); };
  }, [key, refresh, refreshVersion]);
  const data = snapshot?.key === key ? snapshot.value : null;
  const summary = data?.summary;
  const rows = [...(data?.models || [])].sort((a, b) => ((a[sort] || 0) - (b[sort] || 0)) * (descending ? -1 : 1) || (a.model || "").localeCompare(b.model || ""));
  const clear = () => { setSource(""); setModel(""); setProject(""); };
  const sortBy = (next: typeof sort) => { setSort(next); setDescending(next === sort ? !descending : true); };

  return <section className="space-y-5" aria-label="AI 模型使用统计">
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div><h2 className="text-3xl font-semibold tracking-tight text-slate-900">模型用量</h2>
        <p className="mt-2 text-sm text-slate-500">跨工具查看 Token、缓存效率与项目分布。</p></div>
      <div className="inline-flex rounded-xl border border-slate-200 bg-white p-1 text-sm">
        {(["sessions", "reports"] as const).map(value => <button key={value} onClick={() => { setScope(value); clear(); }}
          className={`rounded-lg px-4 py-2 font-medium ${scope === value ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-50"}`}>
          {value === "sessions" ? "编程会话" : "DidWhat 调用"}</button>)}
      </div>
    </div>

    <div className="flex flex-wrap items-center gap-2">
      {scope === "sessions" && <select aria-label="用量工具" value={source} onChange={e => setSource(e.target.value)} className={select}>
        <option value="">全部工具</option>{data?.source_options.map(value => <option key={value}>{value}</option>)}
        {source && !data?.source_options.includes(source) && <option>{source}</option>}
      </select>}
      <select aria-label="用量模型" value={model} onChange={e => setModel(e.target.value)} className={select}>
        <option value="">全部模型</option>{data?.model_options.map(value => <option key={value}>{value}</option>)}
        {model && !data?.model_options.includes(model) && <option>{model}</option>}
      </select>
      <select aria-label="用量项目" value={project} onChange={e => setProject(e.target.value)} className={select}>
        <option value="">全部项目</option>{data?.project_options.map(value => <option key={value.project_id} value={value.project_id}>{value.project_name}</option>)}
        {project && !data?.project_options.some(value => value.project_id === project) && <option value={project}>{data?.projects[0]?.project_name || snapshot?.value.project_options.find(value => value.project_id === project)?.project_name || "所选项目"}</option>}
      </select>
      <select aria-label="用量时区" value={timezone} onChange={e => setTimezone(e.target.value)} className={select}>
        <option>Asia/Shanghai</option><option>UTC</option><option value="local">本机时区</option>
      </select>
      {(source || model || project) && <button onClick={clear} className="inline-flex items-center gap-1 px-2 py-2 text-sm text-blue-600"><X size={14} />清除筛选</button>}
      <button onClick={() => setRefresh(value => value + 1)} disabled={loading || !params} className="ml-auto inline-flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-600 hover:bg-slate-50 disabled:opacity-50">
        <RefreshCw size={15} className={loading ? "animate-spin" : ""} />{loading ? "读取中" : "刷新"}</button>
    </div>

    {(error || selectionError) && <div role="alert" className="flex items-center justify-between gap-3 rounded-xl bg-red-50 p-4 text-sm text-red-700">
      <span>{selectionError || `读取用量失败：${error}`}</span>{!selectionError && <button onClick={() => setRefresh(value => value + 1)} className="shrink-0 underline">重新读取</button>}</div>}
    {!data && !error && !selectionError && <div className={`${card} p-16 text-center text-slate-500`}>正在读取模型用量…</div>}

    {data && summary && <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-2xl bg-slate-900 p-5 text-white shadow-xs"><div className="flex items-center justify-between text-sm text-slate-300">已记录 Token<Database size={17} /></div>
          <div title={tokenNumber(summary.total_tokens)} className="my-3 text-3xl font-semibold tracking-tight tabular-nums sm:text-4xl">{compactNumber(summary.total_tokens)}</div>
          <p className="text-xs text-slate-300">{summary.usage_covered_records}/{summary.record_count} 条提供总量</p></div>
        <div className={card}><div className="flex items-center justify-between text-sm text-slate-500">{scope === "sessions" ? "用量记录" : "已记录尝试"}<Activity size={17} /></div>
          <div className="my-3 text-3xl font-semibold tabular-nums">{tokenNumber(summary.record_count)}</div>
          <p className="text-xs text-slate-500">{scope === "sessions" ? `${summary.session_count} 个已测量会话` : `${summary.failed_count} 次失败${summary.avg_duration_ms === null ? "" : ` · 平均 ${(summary.avg_duration_ms / 1000).toFixed(1)} 秒`}`}</p></div>
        <div className={card}><div className="flex items-center justify-between text-sm text-slate-500">缓存命中率<RefreshCw size={17} /></div>
          <div className="my-3 text-3xl font-semibold text-teal-600 tabular-nums">{summary.cache_hit_rate === null ? "—" : `${(summary.cache_hit_rate * 100).toFixed(1)}%`}</div>
          <p className="text-xs text-slate-500">读取 {compactNumber(summary.cache_read_tokens)} Token{summary.cache_covered_records < summary.record_count ? ` · ${summary.cache_covered_records} 条缓存记录` : ""}</p></div>
        <div className={card}><div className="flex items-center justify-between text-sm text-slate-500">涉及模型<Cpu size={17} /></div>
          <div className="my-3 text-3xl font-semibold tabular-nums">{data.models.length}</div>
          <p className="text-xs text-slate-500">{data.projects.filter(value => value.project_id).length} 个项目 · {data.sources.length} 个工具</p></div>
      </div>
      {summary.record_count > summary.usage_covered_records && <p className="text-sm text-slate-500">{summary.record_count - summary.usage_covered_records} 条记录未返回总 Token；总量汇总已提供的部分。</p>}
      {data.legacy_report_records > 0 && <p className="text-sm text-slate-500">{data.legacy_report_records} 条历史报告响应按成稿日统计；新版记录每次调用的实际时间，包含失败与重试。</p>}
      {scope === "reports" && data.unallocated_report_usage.record_count > 0 && <p className="text-sm text-slate-500">历史改写另有 {data.unallocated_report_usage.record_count} 条响应、{tokenNumber(data.unallocated_report_usage.total_tokens)} Token，缺少调用时间，单独保留且不计入按日总量。</p>}
      {scope === "reports" && data.historical_job_attempts > 0 && <p className="text-sm text-slate-500">旧未成稿任务另有 {tokenNumber(data.historical_job_attempts)} 次调用预算计数，未保存逐次时间和用量，单独保留。</p>}

      <div className="grid gap-4 lg:grid-cols-3">
        <div className={`${card} lg:col-span-2`}>
          <div className="mb-4 flex items-center justify-between"><h3 className="font-semibold">用量趋势</h3>
            <div className="inline-flex rounded-lg bg-slate-100 p-1 text-xs">{(["tokens", "records"] as const).map(value => <button key={value} onClick={() => setMetric(value)} className={`rounded-md px-3 py-1 ${metric === value ? "bg-white text-slate-900 shadow-xs" : "text-slate-500"}`}>{value === "tokens" ? "Token" : "记录"}</button>)}</div></div>
          <UsageTrend data={data} metric={metric} />
          {metric === "tokens" && <div className="mt-1 flex flex-wrap justify-center gap-4 text-xs text-slate-500">
            {[ ["其他输入", "#3b82f6"], ["缓存读取", "#8b5cf6"], ["输出", "#14b8a6"], ["其他", "#64748b"] ].map(([label, color]) => <span key={label} className="inline-flex items-center gap-1.5"><i className="h-2 w-2 rounded-sm" style={{ backgroundColor: color }} />{label}</span>)}
          </div>}
        </div>
        <div className={card}><h3 className="mb-3 font-semibold">{scope === "sessions" ? "工具分布" : "调用阶段"}</h3><UsageSources
          rows={scope === "sessions" ? data.sources : data.stages.map(row => ({ ...row, source: ({ extract: "事实提炼", write: "项目撰写", test: "模型测试", history: "历史报告" } as Record<string, string>)[row.stage || ""] || row.stage }))}
          selected={source} onSelect={scope === "sessions" ? setSource : undefined} /></div>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <div className={`${card} overflow-hidden lg:col-span-2`}><div className="mb-4 flex items-center justify-between"><h3 className="font-semibold">模型排行</h3><span className="text-xs text-slate-500">点击模型筛选</span></div>
          <div className="overflow-x-auto"><table className="w-full whitespace-nowrap text-right text-sm"><thead className="text-xs text-slate-500"><tr>
            <th className="pb-3 text-left font-medium">模型 / 工具</th><th className="px-3 pb-3 font-medium">输入</th><th className="px-3 pb-3 font-medium">输出</th>
            {([ ["total_tokens", "Token"], ["record_count", scope === "sessions" ? "记录" : "尝试"], ...(scope === "reports" ? [["failed_count", "失败"]] : []) ] as [typeof sort, string][]).map(([field, label]) => <th key={field} className="pl-3 pb-3 font-medium"><button onClick={() => sortBy(field)} className="inline-flex items-center gap-1">{label}{sort === field && (descending ? <ArrowDown size={12} /> : <ArrowUp size={12} />)}</button></th>)}
          </tr></thead><tbody>{rows.map(row => <tr key={row.model} className="border-t border-slate-100">
            <td className="max-w-64 py-3 text-left"><button title={row.model} onClick={() => setModel(model === row.model ? "" : row.model || "")} className="max-w-full truncate font-medium text-blue-700 hover:underline">{row.model}</button>
              <p className="mt-1 truncate text-xs text-slate-500">{row.sources.join(" · ")}{scope === "reports" && row.actual_models.some(value => value !== row.model) ? ` · 返回 ${row.actual_models.join(" / ")}` : ""}</p></td>
            <td className="px-3 py-3 tabular-nums" title={tokenNumber(row.input_tokens)}>{compactNumber(row.input_tokens)}</td><td className="px-3 py-3 tabular-nums" title={tokenNumber(row.output_tokens)}>{compactNumber(row.output_tokens)}</td>
            <td className="pl-3 py-3 font-semibold tabular-nums" title={tokenNumber(row.total_tokens)}>{compactNumber(row.total_tokens)}</td><td className="pl-3 py-3 tabular-nums">{row.record_count}</td>
            {scope === "reports" && <td className={`pl-3 py-3 tabular-nums ${row.failed_count ? "text-amber-600" : "text-slate-400"}`}>{row.failed_count}</td>}
          </tr>)}</tbody></table></div>
          {!rows.length && <p className="py-10 text-center text-sm text-slate-500">当前范围没有已记录的模型用量</p>}
        </div>
        <div className={card}><div className="mb-4 flex items-center justify-between"><h3 className="font-semibold">项目分布</h3>{data.projects.length > 8 && <span className="text-xs text-slate-500">前 8 / 共 {data.projects.length} 项</span>}</div><div className="space-y-4">
          {data.projects.slice(0, 8).map(row => <button key={row.project_id || row.project_name} onClick={() => row.project_id && setProject(project === row.project_id ? "" : row.project_id)} disabled={!row.project_id} className="block w-full text-left disabled:cursor-default">
            <span className="mb-2 flex justify-between gap-2 text-sm"><span className="truncate font-medium">{row.project_name || "未分配项目"}</span><span className="shrink-0 tabular-nums text-slate-500">{compactNumber(row.total_tokens)}</span></span>
            <span className="block h-1.5 rounded-full bg-slate-100"><span className="block h-full rounded-full bg-blue-500" style={{ width: `${(row.total_tokens || 0) / Math.max(1, data.projects[0]?.total_tokens || 0) * 100}%` }} /></span>
          </button>)}
          {!data.projects.length && <p className="py-6 text-center text-sm text-slate-500">暂无项目用量</p>}
        </div></div></div>

      {scope === "sessions" && (data.unallocated.session_count > 0 || data.unallocated.unmetered_sessions > 0) && <div className="rounded-2xl border border-amber-200 bg-amber-50/60 px-5 py-4">
        <div className="flex flex-wrap items-center justify-between gap-3"><div><h3 className="text-sm font-semibold text-amber-950">尚未分日的会话用量</h3>
          <p className="mt-1 text-sm text-amber-900">{data.unallocated.session_count} 个会话另有累计 {tokenNumber(data.unallocated.total_tokens)} Token；{data.unallocated.unmetered_sessions} 个会话没有 Token 记录。</p></div>
          {data.unallocated.backfill_session_count > 0 && <button onClick={() => void onBackfill()} disabled={syncing} title="全量读取 Codex、Claude、DSH、Pi、OpenCode、zCode；保留会话与项目归属。" className="rounded-xl border border-amber-300 bg-white px-3 py-2 text-sm font-medium text-amber-900 disabled:opacity-50">{syncing ? "正在同步…" : "补齐历史用量"}</button>}
        </div><details className="mt-3 text-sm text-amber-900"><summary className="cursor-pointer">查看累计用量</summary>
          <p className="my-3">累计值不计入上方按日总量；模型列为会话记录的模型。历史补齐会读取原始日志，新增记录随增量同步采集。</p>
          <div className="overflow-x-auto"><table className="w-full text-left"><thead><tr><th className="py-2 font-medium">会话模型</th><th className="py-2 font-medium">会话</th><th className="py-2 text-right font-medium">未分日 Token</th></tr></thead><tbody>{data.unallocated.models.map(row => <tr key={row.model} className="border-t border-amber-200/60"><td className="py-2">{row.model}</td><td>{row.session_count}</td><td className="text-right tabular-nums">{tokenNumber(row.total_tokens)}</td></tr>)}</tbody></table></div>
        </details></div>}
    </>}
  </section>;
}
