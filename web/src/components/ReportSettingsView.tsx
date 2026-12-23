import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Check, Clock3, Pencil, PlugZap, Plus, Save, Server, Trash2 } from "lucide-react";
import {
  deleteReportProvider,
  fetchReportSettings,
  saveReportSettings,
  selectReportModels,
  testReportProvider,
  upsertReportProvider,
} from "../reportApi";
import type { CredentialStatus, ProviderConfig, ReportSettings, ReportStyle } from "../reportTypes";
import { ProviderEditorCard } from "./ProviderEditorCard";
import { ReportPreprocessingSettings, preprocessingDefaults } from "./ReportPreprocessingSettings";

const input = "mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-blue-500 focus:outline-none";
const button = "inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm hover:bg-slate-50 disabled:opacity-50";

function credentialBadge(status?: CredentialStatus, baseUrl?: string) {
  if (!status) return { text: "认证状态未知", tone: "bg-slate-100 text-slate-600" };
  if (status.error) return { text: `凭据错误`, tone: "bg-red-50 text-red-700" };
  if (status.source === "stored") return { text: `本地只写密钥 ${status.masked_preview || ""}`.trim(), tone: "bg-emerald-50 text-emerald-700" };
  if (status.source === "dsh_credentials") return { text: `DSH 凭据 ${status.masked_preview || ""}`.trim(), tone: "bg-emerald-50 text-emerald-700" };
  if (status.source === "environment") return { text: `环境变量 ${status.ref}`, tone: "bg-emerald-50 text-emerald-700" };
  if (status.source === "none") {
    const isLocal = Boolean(baseUrl && /^http:\/\/(localhost|127\.0\.0\.1|10\.|172\.(1[6-9]|2\d|3[01])\.|192\.168\.|\[::1\])/i.test(baseUrl));
    return { text: isLocal ? "本地免密" : "未配置凭据", tone: isLocal ? "bg-slate-100 text-slate-700" : "bg-amber-50 text-amber-800" };
  }
  return { text: `缺少凭据 (${status.ref})`, tone: "bg-amber-50 text-amber-800" };
}

export function ReportSettingsView() {
  const [form, setForm] = useState<ReportSettings | null>(null);
  const [baseline, setBaseline] = useState("");
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [editorMode, setEditorMode] = useState<null | { type: "create" } | { type: "edit"; id: string }>(null);
  const guard = useRef(false);

  useEffect(() => {
    const abort = new AbortController();
    setLoading(true); setError(null);
    fetchReportSettings(abort.signal).then((value) => { if (!abort.signal.aborted) { setForm(value); setBaseline(JSON.stringify(value)); } })
      .catch((cause) => { if (!abort.signal.aborted) setError(String(cause)); })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [reload]);

  const providersMap = useMemo<Record<string, ProviderConfig>>(() => {
    if (!form) return {};
    return form.effective_providers ?? form.providers ?? {};
  }, [form]);

  const providerEntries = useMemo(() => Object.entries(providersMap), [providersMap]);
  const activeExtProvider = form?.effective_extraction_provider ?? form?.extraction_provider ?? "";
  const activeWrtProvider = form?.effective_writing_provider ?? form?.writing_provider ?? "";

  const dirty = !!form && JSON.stringify(form) !== baseline;
  const patch = <K extends keyof ReportSettings>(key: K, value: ReportSettings[K]) => setForm((current) => current && { ...current, [key]: value });
  const schedule = (value: Partial<ReportSettings["schedule"]>) => form && patch("schedule", { ...form.schedule, ...value });

  const applyServerSettings = (value: ReportSettings, message: string) => {
    setForm(value);
    setBaseline(JSON.stringify(value));
    setNotice(message);
  };

  const save = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!form || guard.current) return;
    guard.current = true; setPending(true); setError(null); setNotice(null);
    try {
      const value = await saveReportSettings(form);
      applyServerSettings(value, value.ready ? "模型配置已保存，下一次生成立即生效。" : "配置已保存；补齐模型或凭据后即可生成。");
    } catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };

  const test = async (slot: "writing" | "extraction", providerId?: string, modelId?: string) => {
    if (guard.current || (!providerId && dirty)) return;
    guard.current = true; setPending(true); setError(null); setNotice(null);
    try {
      const result = await testReportProvider(slot, providerId, modelId);
      const label = providerId ? `供应商 ${providerId}` : slot === "writing" ? "撰写模型" : "提取模型";
      setNotice(`${label}连接成功：请求 ${result.requested_model}，返回 ${result.model}。`);
    } catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };

  const handleSaveProvider = async (
    providerId: string,
    config: ProviderConfig,
    options: { api_key?: string; clear_api_key?: boolean; set_active?: "both" | "extraction" | "writing" },
  ) => {
    if (guard.current) return;
    guard.current = true; setPending(true); setError(null); setNotice(null);
    try {
      const value = await upsertReportProvider(providerId, config, options);
      setEditorMode(null);
      applyServerSettings(value, `供应商 ${config.display_name || providerId} 已保存，下一次生成生效。`);
    } catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };

  const handleDeleteProvider = async (providerId: string) => {
    if (guard.current) return;
    guard.current = true; setPending(true); setError(null); setNotice(null);
    try {
      const value = await deleteReportProvider(providerId);
      if (editorMode?.type === "edit" && editorMode.id === providerId) setEditorMode(null);
      applyServerSettings(value, `已删除供应商 ${providerId}。`);
    } catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };

  const handleQuickSwitch = async (selection: {
    extraction_provider?: string;
    extraction_model?: string;
    writing_provider?: string;
    writing_model?: string;
  }, summary: string) => {
    if (guard.current) return;
    guard.current = true; setPending(true); setError(null); setNotice(null);
    try {
      const value = await selectReportModels(selection);
      applyServerSettings(value, summary);
    } catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };

  if (!form) return <section className="rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-600">
    {loading ? "正在读取模型配置…" : error}<button onClick={() => setReload((n) => n + 1)} className="ml-3 underline">重新读取</button>
  </section>;

  const extModels = (activeExtProvider && providersMap[activeExtProvider]?.models) || [];
  const wrtModels = (activeWrtProvider && providersMap[activeWrtProvider]?.models) || [];

  return <section className="space-y-6">
    {/* Header + Status */}
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="flex items-center gap-2 text-base font-semibold"><PlugZap className="h-5 w-5 text-blue-600" />模型供应商与切换</h2>
        <span className={`rounded-full px-3 py-1 text-sm ${form.ready ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-600"}`}>
          {form.ready ? "模型已就绪" : "尚未就绪"}
        </span>
      </div>
      {error && <div role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</div>}
      {notice && <p role="status" className="rounded-lg bg-blue-50 p-3 text-sm text-blue-800">{notice}</p>}
      {!form.ready && form.configuration_error && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{form.configuration_error}</p>}

      {/* Active Slot Switcher (Decoupled from provider definitions, DSH pattern) */}
      {providerEntries.length > 0 && (
        <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-800">当前生效模型（即时切换，无需重启）</h3>
            <div className="flex gap-2">
              <button type="button" onClick={() => void test("extraction")} disabled={pending || dirty || !form.ready} className={button}>测试提取模型</button>
              <button type="button" onClick={() => void test("writing")} disabled={pending || dirty || !form.ready} className={button}>测试撰写模型</button>
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            {/* Extraction slot */}
            <div className="rounded-lg border border-slate-200 bg-white p-3 space-y-2">
              <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">事实提炼（Extraction）</div>
              <label className="block text-xs text-slate-600">
                供应商
                <select
                  aria-label="当前提取供应商"
                  value={activeExtProvider}
                  disabled={pending}
                  onChange={(e) => {
                    const pid = e.target.value;
                    const first = providersMap[pid]?.models?.[0]?.id || "";
                    void handleQuickSwitch({ extraction_provider: pid, extraction_model: first }, `提取模型已切换到 ${pid}${first ? " / " + first : ""}。`);
                  }}
                  className={input}
                >
                  <option value="">选择供应商…</option>
                  {providerEntries.map(([pid, pcfg]) => (
                    <option key={pid} value={pid}>{pcfg.display_name || pid} ({pid})</option>
                  ))}
                </select>
              </label>
              <label className="block text-xs text-slate-600">
                模型
                {extModels.length > 0 ? (
                  <select
                    aria-label="当前提取模型选择"
                    value={form.extraction_model}
                    disabled={pending || !activeExtProvider}
                    onChange={(e) => void handleQuickSwitch({ extraction_provider: activeExtProvider, extraction_model: e.target.value }, `提取模型已切换为 ${e.target.value}。`)}
                    className={input}
                  >
                    {!extModels.some((m) => m.id === form.extraction_model) && form.extraction_model && (
                      <option value={form.extraction_model}>{form.extraction_model}</option>
                    )}
                    {extModels.map((m) => (
                      <option key={m.id} value={m.id}>{m.name && m.name !== m.id ? `${m.name} (${m.id})` : m.id}</option>
                    ))}
                  </select>
                ) : (
                  <input aria-label="提取模型" value={form.extraction_model} disabled={pending} onChange={(e) => patch("extraction_model", e.target.value)} className={input} placeholder="模型 ID" />
                )}
              </label>
            </div>

            {/* Writing slot */}
            <div className="rounded-lg border border-slate-200 bg-white p-3 space-y-2">
              <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">报告撰写（Writing）</div>
              <label className="block text-xs text-slate-600">
                供应商
                <select
                  aria-label="当前撰写供应商"
                  value={activeWrtProvider}
                  disabled={pending}
                  onChange={(e) => {
                    const pid = e.target.value;
                    const first = providersMap[pid]?.models?.[0]?.id || "";
                    void handleQuickSwitch({ writing_provider: pid, writing_model: first }, `撰写模型已切换到 ${pid}${first ? " / " + first : ""}。`);
                  }}
                  className={input}
                >
                  <option value="">选择供应商…</option>
                  {providerEntries.map(([pid, pcfg]) => (
                    <option key={pid} value={pid}>{pcfg.display_name || pid} ({pid})</option>
                  ))}
                </select>
              </label>
              <label className="block text-xs text-slate-600">
                模型
                {wrtModels.length > 0 ? (
                  <select
                    aria-label="当前撰写模型选择"
                    value={form.writing_model}
                    disabled={pending || !activeWrtProvider}
                    onChange={(e) => void handleQuickSwitch({ writing_provider: activeWrtProvider, writing_model: e.target.value }, `撰写模型已切换为 ${e.target.value}。`)}
                    className={input}
                  >
                    {!wrtModels.some((m) => m.id === form.writing_model) && form.writing_model && (
                      <option value={form.writing_model}>{form.writing_model}</option>
                    )}
                    {wrtModels.map((m) => (
                      <option key={m.id} value={m.id}>{m.name && m.name !== m.id ? `${m.name} (${m.id})` : m.id}</option>
                    ))}
                  </select>
                ) : (
                  <input aria-label="撰写模型" value={form.writing_model} disabled={pending} onChange={(e) => patch("writing_model", e.target.value)} className={input} placeholder="模型 ID" />
                )}
              </label>
            </div>
          </div>
        </div>
      )}

      {/* Custom API Providers Section (DSH Cards) */}
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-800"><Server className="h-4 w-4 text-blue-600" />自定义模型 API 供应商</h3>
            <p className="text-xs text-slate-500">支持添加公司网关、中转站或本地服务（Ollama/vLLM），各自保存独立凭据与模型列表，随时一键切换。</p>
          </div>
          {editorMode?.type !== "create" && (
            <button type="button" disabled={pending} onClick={() => setEditorMode({ type: "create" })} className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50">
              <Plus className="h-4 w-4" />添加自定义模型 API
            </button>
          )}
        </div>

        {editorMode?.type === "create" && (
          <ProviderEditorCard
            mode="create"
            existingIds={providerEntries.map(([id]) => id)}
            busy={pending}
            onCancel={() => setEditorMode(null)}
            onSubmit={handleSaveProvider}
          />
        )}

        {providerEntries.length === 0 && editorMode?.type !== "create" && (
          <div className="rounded-xl border border-dashed border-slate-300 p-5 text-center text-sm text-slate-500">
            尚未配置自定义模型 API 供应商。点击右上角<strong>添加自定义模型 API</strong>开始配置。
          </div>
        )}

        <div className="space-y-3">
          {providerEntries.map(([pid, pcfg]) => {
            const isEditing = editorMode?.type === "edit" && editorMode.id === pid;
            const status = form.provider_statuses?.[pid];
            const badge = credentialBadge(status, pcfg.base_url);
            const isExt = activeExtProvider === pid;
            const isWrt = activeWrtProvider === pid;

            if (isEditing) {
              return (
                <ProviderEditorCard
                  key={pid}
                  mode="edit"
                  initialId={pid}
                  initialConfig={pcfg}
                  credentialStatus={status}
                  existingIds={providerEntries.map(([id]) => id)}
                  busy={pending}
                  onCancel={() => setEditorMode(null)}
                  onSubmit={handleSaveProvider}
                />
              );
            }

            return (
              <article key={pid} className={`rounded-xl border p-4 transition ${isExt || isWrt ? "border-blue-300 bg-blue-50/25" : "border-slate-200 bg-white"}`}>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-slate-900">{pcfg.display_name || pid}</span>
                      <code className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">{pid}</code>
                      <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-700">
                        {pcfg.protocol === "anthropic" ? "Anthropic Messages" : "OpenAI 兼容"}
                      </span>
                      <span className={`rounded px-2 py-0.5 text-xs ${badge.tone}`}>{badge.text}</span>
                      {isExt && <span className="rounded bg-blue-600 px-2 py-0.5 text-xs text-white">当前提取</span>}
                      {isWrt && <span className="rounded bg-indigo-600 px-2 py-0.5 text-xs text-white">当前撰写</span>}
                    </div>
                    <p className="text-xs text-slate-500 break-all">{pcfg.base_url}</p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {!(isExt && isWrt) && pcfg.models.length > 0 && (
                      <button
                        type="button"
                        disabled={pending}
                        onClick={() => void handleQuickSwitch(
                          { extraction_provider: pid, extraction_model: pcfg.models[0].id, writing_provider: pid, writing_model: pcfg.models[0].id },
                          `已将提取与撰写全部切换到 ${pcfg.display_name || pid} / ${pcfg.models[0].id}。`,
                        )}
                        className={button}
                      >
                        <Check className="h-3.5 w-3.5" />切换为默认
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={pending || pcfg.models.length === 0 || !form.allow_outbound}
                      onClick={() => void test("writing", pid, pcfg.models[0]?.id)}
                      className={button}
                    >
                      测试
                    </button>
                    <button type="button" disabled={pending} onClick={() => setEditorMode({ type: "edit", id: pid })} className={button}>
                      <Pencil className="h-3.5 w-3.5" />编辑
                    </button>
                    {!form.providers_synthesized && (
                      <button
                        type="button"
                        disabled={pending}
                        aria-label={`删除供应商 ${pid}`}
                        onClick={() => void handleDeleteProvider(pid)}
                        className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-white px-2.5 py-1.5 text-sm text-red-700 hover:bg-red-50 disabled:opacity-50"
                      >
                        <Trash2 className="h-3.5 w-3.5" />删除
                      </button>
                    )}
                  </div>
                </div>

                {pcfg.models.length > 0 && (
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {pcfg.models.map((m) => {
                      const activeHere = (isExt && form.extraction_model === m.id) || (isWrt && form.writing_model === m.id);
                      return (
                        <button
                          key={m.id}
                          type="button"
                          disabled={pending}
                          title="点击将提取与撰写模型切换为此模型"
                          onClick={() => void handleQuickSwitch(
                            { extraction_provider: pid, extraction_model: m.id, writing_provider: pid, writing_model: m.id },
                            `已切换至 ${pcfg.display_name || pid} / ${m.id}。`,
                          )}
                          className={`rounded-full border px-2.5 py-0.5 text-xs font-mono transition ${activeHere ? "border-blue-500 bg-blue-600 text-white" : "border-slate-200 bg-slate-50 text-slate-700 hover:border-blue-400 hover:bg-blue-50"}`}
                        >
                          {m.id}
                        </button>
                      );
                    })}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      </div>

      {/* Consent, Budgets & Schedule Form */}
      <form onSubmit={(event) => void save(event)} className="space-y-5 border-t border-slate-100 pt-5">
        <label className="flex items-start gap-3 rounded-xl bg-blue-50 p-4 text-sm text-blue-950">
          <input aria-label="允许发送选中证据" type="checkbox" checked={form.allow_outbound} disabled={pending} onChange={(e) => patch("allow_outbound", e.target.checked)} className="mt-1 h-4 w-4" />
          <span><strong>允许发送选中证据</strong><span className="mt-1 block text-blue-900">生成时，本期有日期的会话证据、选中项目的日快照及本次备注将发送到上方选中的供应商。</span></span>
        </label>

        <details open className="rounded-xl border border-slate-200 p-4">
          <summary className="cursor-pointer text-sm font-medium text-slate-700">调用预算与并发</summary>
          <fieldset disabled={pending} className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            {([
              ["input_chars", "每次素材预算（字符）", 4000, 1000000],
              ["output_tokens", "每次输出上限（Token）", 256, 128000],
              ["max_calls", "单次生成调用上限", 1, 10000],
              ["timeout_seconds", "响应等待超时（秒）", 5, 1800],
              ["concurrency", "提炼并发数", 1, 8],
            ] as const).map(([name, label, min, max]) => (
              <label key={name} className="text-sm text-slate-700">
                {label}
                <input aria-label={label} type="number" min={min} max={max} value={form[name] ?? 1} onChange={(e) => patch(name, Number(e.target.value))} className={input} />
              </label>
            ))}
          </fieldset>
          <p className="mt-3 text-xs text-slate-500">素材预算用于分段；有效提炼会缓存，短暂连接或网关故障会自动指数退避重试，格式与字段校验失败会定向纠正一次。</p>
        </details>

        <ReportPreprocessingSettings value={form.preprocessing || preprocessingDefaults} disabled={pending} onChange={(value) => patch("preprocessing", value)} />

        <div className="border-t border-slate-100 pt-5">
          <h3 className="flex items-center gap-2 text-sm font-semibold"><Clock3 className="h-4 w-4" />每日预生成</h3>
          <label className="mt-3 flex items-center gap-2 text-sm"><input aria-label="每天自动预生成" type="checkbox" checked={form.schedule.enabled} disabled={pending} onChange={(e) => schedule({ enabled: e.target.checked })} className="h-4 w-4" />每天自动增量同步并生成日报草稿</label>
          <div className="mt-3 grid gap-4 sm:grid-cols-3">
            <label className="text-sm text-slate-700">时间<input aria-label="预生成时间" type="time" value={form.schedule.time} disabled={pending} onChange={(e) => schedule({ time: e.target.value })} className={input} /></label>
            <label className="text-sm text-slate-700">时区<input aria-label="预生成时区" value={form.schedule.timezone} disabled={pending} onChange={(e) => schedule({ timezone: e.target.value })} className={input} placeholder="local 或 Asia/Shanghai" /></label>
            <label className="text-sm text-slate-700">口吻<select aria-label="预生成口吻" value={form.schedule.style} disabled={pending} onChange={(e) => schedule({ style: e.target.value as ReportStyle })} className={input}><option value="balanced">标准均衡</option><option value="tech">技术负责人</option><option value="exec">管理层汇报</option></select></label>
          </div>
          <p className="mt-2 text-xs text-slate-500">DidWhat 服务运行时生效；每天执行一次，草稿需人工确认后才成为日快照。</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button type="submit" disabled={pending || !dirty} className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50">
            <Save className="h-4 w-4" />{pending ? "正在处理…" : "保存全局设置"}
          </button>
          {providerEntries.length === 0 && (
            <>
              <button type="button" onClick={() => void test("extraction")} disabled={pending || dirty || !form.ready} className={button}>测试提取模型</button>
              <button type="button" onClick={() => void test("writing")} disabled={pending || dirty || !form.ready} className={button}>测试撰写模型</button>
            </>
          )}
          {dirty && <span className="text-xs text-slate-500">有未保存的全局设置改动。</span>}
        </div>
      </form>
    </div>
  </section>;
}
