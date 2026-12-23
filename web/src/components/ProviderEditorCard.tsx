import { useMemo, useState, type FormEvent } from "react";
import { ArrowDown, ArrowUp, Eye, EyeOff, KeyRound, Plus, RefreshCw, Search, Trash2, X } from "lucide-react";
import { probeReportModels } from "../reportApi";
import type { CredentialSource, CredentialStatus, ProviderConfig, ProviderModel } from "../reportTypes";

const inputCls = "mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-blue-500 focus:outline-none";
const btnCls = "inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm hover:bg-slate-50 disabled:opacity-50";
const PROVIDER_ID_RE = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/;

export function deriveKeyRef(providerId: string): string {
  const stem = providerId.trim().toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  return stem ? `${stem}_API_KEY` : "";
}

export interface ProviderEditorCardProps {
  mode: "create" | "edit";
  initialId?: string;
  initialConfig?: ProviderConfig;
  credentialStatus?: CredentialStatus;
  existingIds: string[];
  busy: boolean;
  onCancel: () => void;
  onSubmit: (
    providerId: string,
    config: ProviderConfig,
    options: { api_key?: string; clear_api_key?: boolean; set_active?: "both" | "extraction" | "writing" },
  ) => Promise<void>;
}

export function ProviderEditorCard({
  mode,
  initialId = "",
  initialConfig,
  credentialStatus,
  existingIds,
  busy,
  onCancel,
  onSubmit,
}: ProviderEditorCardProps) {
  const [providerId, setProviderId] = useState(initialId);
  const [displayName, setDisplayName] = useState(initialConfig?.display_name ?? "");
  const [protocol, setProtocol] = useState<"openai" | "anthropic">(initialConfig?.protocol ?? "openai");
  const [baseUrl, setBaseUrl] = useState(initialConfig?.base_url ?? "");
  const [credentialSource, setCredentialSource] = useState<CredentialSource>(
    initialConfig?.credential_source ?? "didwhat_credentials",
  );
  const [apiKeyEnv, setApiKeyEnv] = useState(initialConfig?.api_key_env ?? "");
  const [envTouched, setEnvTouched] = useState(mode === "edit" || Boolean(initialConfig?.api_key_env));
  const [dshHome, setDshHome] = useState(initialConfig?.dsh_home ?? "");
  const [openaiTokenParam, setOpenaiTokenParam] = useState<"max_completion_tokens" | "max_tokens">(
    initialConfig?.openai_token_parameter ?? "max_completion_tokens",
  );
  const [anthropicVersion, setAnthropicVersion] = useState(initialConfig?.anthropic_version ?? "2023-06-01");
  const [models, setModels] = useState<ProviderModel[]>(initialConfig?.models ?? []);
  const [newModelId, setNewModelId] = useState("");
  const [newModelName, setNewModelName] = useState("");
  const [setAsActive, setSetAsActive] = useState(mode === "create" && existingIds.length === 0);

  // DSH write-only API key state
  const hasStoredKey = credentialSource === "didwhat_credentials" && Boolean(credentialStatus?.stored_present);
  const [editingKey, setEditingKey] = useState(!hasStoredKey);
  const [clearStoredKey, setClearStoredKey] = useState(false);
  const [keyDraft, setKeyDraft] = useState("");
  const [showKey, setShowKey] = useState(false);

  // Endpoint model probing state
  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState<string | null>(null);
  const [probedModels, setProbedModels] = useState<ProviderModel[] | null>(null);
  const [probeSelected, setProbeSelected] = useState<Set<string>>(new Set());
  const [probeSearch, setProbeSearch] = useState("");

  const [formError, setFormError] = useState<string | null>(null);

  const effectiveKeyEnv = useMemo(() => {
    if (envTouched) return apiKeyEnv.trim();
    return deriveKeyRef(providerId);
  }, [apiKeyEnv, envTouched, providerId]);

  const filteredProbed = useMemo(() => {
    if (!probedModels) return [];
    const q = probeSearch.trim().toLowerCase();
    if (!q) return probedModels;
    return probedModels.filter((m) => m.id.toLowerCase().includes(q) || m.name.toLowerCase().includes(q));
  }, [probedModels, probeSearch]);

  const addModelRow = () => {
    const id = newModelId.trim();
    if (!id) return;
    if (models.some((m) => m.id === id)) {
      setFormError(`模型 ${id} 已在列表中。`);
      return;
    }
    setModels([...models, { id, name: newModelName.trim() || id }]);
    setNewModelId("");
    setNewModelName("");
    setFormError(null);
  };

  const moveModel = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= models.length) return;
    const next = [...models];
    [next[index], next[target]] = [next[target], next[index]];
    setModels(next);
  };

  const handleProbe = async () => {
    setProbeError(null);
    if (!baseUrl.trim()) {
      setProbeError("请先填写 API 基础 URL，再获取可用模型。");
      return;
    }
    setProbing(true);
    try {
      const res = await probeReportModels({
        provider_id: mode === "edit" ? initialId : providerId.trim() || undefined,
        protocol,
        base_url: baseUrl.trim(),
        credential_source: credentialSource,
        api_key_env: effectiveKeyEnv || undefined,
        api_key: keyDraft.trim() || undefined,
        dsh_home: dshHome.trim() || undefined,
        anthropic_version: anthropicVersion.trim() || undefined,
      });
      setProbedModels(res.models);
      const existingSet = new Set(models.map((m) => m.id));
      const initialChecked = new Set(res.models.filter((m) => existingSet.has(m.id)).map((m) => m.id));
      setProbeSelected(initialChecked);
      setProbeSearch("");
      if (res.models.length === 0) {
        setProbeError("端点返回了空的模型列表，你可以直接在下方手动添加模型 ID。");
      }
    } catch (cause) {
      setProbeError(String(cause));
    } finally {
      setProbing(false);
    }
  };

  const applyProbedSelection = () => {
    if (!probedModels) return;
    const probedMap = new Map(probedModels.map((m) => [m.id, m]));
    const kept = models.filter((m) => !probedMap.has(m.id) || probeSelected.has(m.id));
    const keptIds = new Set(kept.map((m) => m.id));
    const added = probedModels.filter((m) => probeSelected.has(m.id) && !keptIds.has(m.id));
    setModels([...kept, ...added]);
    setProbedModels(null);
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    const id = providerId.trim();
    if (!PROVIDER_ID_RE.test(id)) {
      setFormError("Provider ID 须为小写字母开头，仅含小写字母、数字和连字符（例如 acme、my-gateway）。");
      return;
    }
    if (mode === "create" && existingIds.includes(id)) {
      setFormError(`Provider ID "${id}" 已存在，请更换一个名称或编辑已有供应商。`);
      return;
    }
    if (!baseUrl.trim()) {
      setFormError("请填写 API 基础 URL。");
      return;
    }
    if (models.length === 0) {
      setFormError("请至少添加一个可用模型（可手动输入或点击“获取可用模型”探测）。");
      return;
    }
    const config: ProviderConfig = {
      display_name: displayName.trim() || id,
      protocol,
      base_url: baseUrl.trim(),
      credential_source: credentialSource,
      api_key_env: effectiveKeyEnv,
      dsh_home: credentialSource === "dsh_credentials" ? dshHome.trim() : "",
      openai_token_parameter: openaiTokenParam,
      anthropic_version: anthropicVersion.trim() || "2023-06-01",
      models,
    };
    await onSubmit(id, config, {
      api_key: credentialSource === "didwhat_credentials" && keyDraft.trim() ? keyDraft.trim() : undefined,
      clear_api_key: credentialSource === "didwhat_credentials" && clearStoredKey && !keyDraft.trim(),
      set_active: setAsActive ? "both" : undefined,
    });
  };

  return (
    <form onSubmit={(e) => void handleSubmit(e)} className="rounded-xl border border-blue-200 bg-slate-50/70 p-4 space-y-4">
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-sm font-semibold text-slate-800">
          {mode === "create" ? "添加自定义模型 API 供应商" : `编辑供应商：${initialConfig?.display_name || initialId}`}
        </h4>
        <button type="button" onClick={onCancel} aria-label="关闭供应商表单" className="rounded p-1 text-slate-500 hover:bg-slate-200/60">
          <X className="h-4 w-4" />
        </button>
      </div>

      {formError && <div role="alert" className="rounded-lg bg-red-50 p-2.5 text-sm text-red-700">{formError}</div>}

      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-sm text-slate-700">
          Provider ID{mode === "create" ? "（永久标识）" : "（不可修改）"}
          <input
            aria-label="Provider ID"
            value={providerId}
            disabled={mode === "edit" || busy}
            onChange={(e) => setProviderId(e.target.value.toLowerCase())}
            placeholder="例如 acme、deepseek、ollama"
            className={`${inputCls} ${mode === "edit" ? "bg-slate-100 text-slate-500" : ""}`}
          />
        </label>
        <label className="text-sm text-slate-700">
          显示名称
          <input
            aria-label="供应商显示名称"
            value={displayName}
            disabled={busy}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder="例如 Acme API、公司中转站"
            className={inputCls}
          />
        </label>
        <label className="text-sm text-slate-700">
          API 协议
          <select
            aria-label="自定义供应商协议"
            value={protocol}
            disabled={busy}
            onChange={(e) => setProtocol(e.target.value as "openai" | "anthropic")}
            className={inputCls}
          >
            <option value="openai">OpenAI Chat Completions</option>
            <option value="anthropic">Anthropic Messages</option>
          </select>
        </label>
        <label className="text-sm text-slate-700">
          API 基础 URL
          <input
            aria-label="自定义 API 基础 URL"
            value={baseUrl}
            disabled={busy}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder={protocol === "anthropic" ? "https://api.anthropic.com/v1" : "https://api.openai.com/v1"}
            className={inputCls}
          />
        </label>
      </div>

      {/* Write-only credential section (DSH pattern) */}
      <div className="rounded-lg border border-slate-200 bg-white p-3.5 space-y-3">
        <div className="flex items-center gap-2 text-sm font-medium text-slate-700">
          <KeyRound className="h-4 w-4 text-blue-600" />
          认证与只写凭据
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-sm text-slate-700">
            凭据来源
            <select
              aria-label="供应商凭据来源"
              value={credentialSource}
              disabled={busy}
              onChange={(e) => {
                const next = e.target.value as CredentialSource;
                setCredentialSource(next);
                setClearStoredKey(false);
                if (next !== "didwhat_credentials") setKeyDraft("");
              }}
              className={inputCls}
            >
              <option value="didwhat_credentials">DidWhat 本地只写存储（推荐）</option>
              <option value="environment">进程环境变量</option>
              <option value="dsh_credentials">DSH 本地凭据库（~/.dsh/.credentials.yaml）</option>
            </select>
          </label>
          <label className="text-sm text-slate-700">
            凭据引用名（环境变量名，本地免密可留空）
            <input
              aria-label="供应商凭据引用名"
              value={effectiveKeyEnv}
              disabled={busy}
              onChange={(e) => {
                setEnvTouched(true);
                setApiKeyEnv(e.target.value);
              }}
              placeholder="例如 ACME_API_KEY"
              className={inputCls}
            />
          </label>
        </div>

        {credentialSource === "didwhat_credentials" && (
          <div className="space-y-2">
            {hasStoredKey && !editingKey && !clearStoredKey ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
                <span>已保存只写密钥：<code className="font-mono">{credentialStatus?.masked_preview || "••••••••"}</code></span>
                <div className="flex gap-2">
                  <button type="button" onClick={() => setEditingKey(true)} className="underline">更换 API 密钥</button>
                  <button type="button" onClick={() => { setClearStoredKey(true); setEditingKey(true); setKeyDraft(""); }} className="text-red-700 underline">清除 API 密钥</button>
                </div>
              </div>
            ) : (
              <div>
                <div className="relative">
                  <input
                    aria-label="API 密钥输入"
                    type={showKey ? "text" : "password"}
                    value={keyDraft}
                    disabled={busy}
                    onChange={(e) => { setKeyDraft(e.target.value); setClearStoredKey(false); }}
                    placeholder={effectiveKeyEnv ? `输入密钥保存至本地只写存储，或留空回退环境变量 ${effectiveKeyEnv}` : "本地免密服务可留空"}
                    className={`${inputCls} pr-10`}
                    autoComplete="new-password"
                  />
                  {keyDraft && (
                    <button
                      type="button"
                      aria-label={showKey ? "隐藏密钥" : "显示密钥"}
                      onClick={() => setShowKey((s) => !s)}
                      className="absolute right-2.5 top-3 text-slate-500 hover:text-slate-700"
                    >
                      {showKey ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                    </button>
                  )}
                </div>
                {clearStoredKey && !keyDraft && (
                  <p className="mt-1 text-xs text-amber-700">保存后将从本地存储清除已保存密钥，并回退到环境变量认证。</p>
                )}
                {!keyDraft && !clearStoredKey && effectiveKeyEnv && (
                  <p className={`mt-1 text-xs ${credentialStatus?.env_present ? "text-emerald-700" : "text-amber-700"}`}>
                    {credentialStatus?.env_present
                      ? `已检测到环境变量 ${effectiveKeyEnv}，留空将直接使用环境变量认证。`
                      : `未检测到环境变量 ${effectiveKeyEnv}；请在此输入 API 密钥或配置该环境变量。`}
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {credentialSource === "dsh_credentials" && (
          <label className="block text-sm text-slate-700">
            DSH 目录（留空自动发现 ~/.dsh）
            <input aria-label="供应商 DSH 目录" value={dshHome} disabled={busy} onChange={(e) => setDshHome(e.target.value)} placeholder="~/.dsh" className={inputCls} />
          </label>
        )}

        {credentialSource === "environment" && effectiveKeyEnv && (
          <p className={`text-xs ${credentialStatus?.env_present ? "text-emerald-700" : "text-amber-700"}`}>
            {credentialStatus?.env_present ? `已检测到环境变量 ${effectiveKeyEnv}。` : `未检测到环境变量 ${effectiveKeyEnv}。`}
          </p>
        )}
      </div>

      {/* Model list + /models probe (DSH pattern) */}
      <div className="rounded-lg border border-slate-200 bg-white p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-medium text-slate-700">模型列表（至少 1 个）</span>
          <button type="button" disabled={busy || probing} onClick={() => void handleProbe()} className={btnCls}>
            <RefreshCw className={`h-3.5 w-3.5 ${probing ? "animate-spin" : ""}`} />
            {probing ? "正在探测…" : "获取可用模型"}
          </button>
        </div>

        {probeError && <p className="rounded bg-amber-50 p-2 text-xs text-amber-800">{probeError}</p>}

        {probedModels && probedModels.length > 0 && (
          <div className="rounded-lg border border-blue-200 bg-blue-50/50 p-3 space-y-2">
            <div className="flex items-center gap-2">
              <Search className="h-4 w-4 text-slate-500" />
              <input
                aria-label="搜索探测到的模型"
                value={probeSearch}
                onChange={(e) => setProbeSearch(e.target.value)}
                placeholder={`搜索 ${probedModels.length} 个端点模型…`}
                className="w-full rounded border border-slate-300 bg-white px-2.5 py-1 text-sm"
              />
            </div>
            <div className="max-h-44 overflow-auto space-y-1 rounded bg-white p-2 border border-slate-200">
              {filteredProbed.map((item) => (
                <label key={item.id} className="flex items-center gap-2 text-sm text-slate-700 cursor-pointer hover:bg-slate-50 px-1 py-0.5 rounded">
                  <input
                    type="checkbox"
                    checked={probeSelected.has(item.id)}
                    onChange={(e) => {
                      const next = new Set(probeSelected);
                      if (e.target.checked) next.add(item.id);
                      else next.delete(item.id);
                      setProbeSelected(next);
                    }}
                  />
                  <span className="font-mono text-xs">{item.id}</span>
                  {item.name !== item.id && <span className="text-xs text-slate-500">({item.name})</span>}
                </label>
              ))}
            </div>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setProbedModels(null)} className={btnCls}>取消</button>
              <button type="button" onClick={applyProbedSelection} className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700">
                更新列表（已选 {probeSelected.size}）
              </button>
            </div>
          </div>
        )}

        {models.length > 0 && (
          <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
            {models.map((item, idx) => (
              <li key={item.id} className="flex items-center justify-between gap-2 px-3 py-2 text-sm">
                <div className="min-w-0">
                  <span className="font-mono text-xs text-slate-800">{item.id}</span>
                  {item.name && item.name !== item.id && <span className="ml-2 text-xs text-slate-500">{item.name}</span>}
                </div>
                <div className="flex items-center gap-1">
                  <button type="button" aria-label={`上移 ${item.id}`} disabled={idx === 0} onClick={() => moveModel(idx, -1)} className="rounded p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-30">
                    <ArrowUp className="h-3.5 w-3.5" />
                  </button>
                  <button type="button" aria-label={`下移 ${item.id}`} disabled={idx === models.length - 1} onClick={() => moveModel(idx, 1)} className="rounded p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-30">
                    <ArrowDown className="h-3.5 w-3.5" />
                  </button>
                  <button type="button" aria-label={`删除模型 ${item.id}`} onClick={() => setModels(models.filter((_, i) => i !== idx))} className="rounded p-1 text-red-600 hover:bg-red-50">
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}

        <div className="flex flex-wrap gap-2">
          <input
            aria-label="新增模型 ID"
            value={newModelId}
            disabled={busy}
            onChange={(e) => setNewModelId(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addModelRow(); } }}
            placeholder="输入模型 ID（例如 glm-flash、deepseek-chat）"
            className="flex-1 min-w-44 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
          />
          <input
            aria-label="新增模型显示名"
            value={newModelName}
            disabled={busy}
            onChange={(e) => setNewModelName(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addModelRow(); } }}
            placeholder="显示名（可选）"
            className="w-36 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
          />
          <button type="button" disabled={busy || !newModelId.trim()} onClick={addModelRow} className={btnCls}>
            <Plus className="h-3.5 w-3.5" />添加模型
          </button>
        </div>
      </div>

      {/* Per-provider protocol compatibility */}
      <details className="rounded-lg border border-slate-200 bg-white p-3">
        <summary className="cursor-pointer text-xs font-medium text-slate-600">协议兼容选项</summary>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          {protocol === "openai" ? (
            <label className="text-sm text-slate-700">
              输出预算参数
              <select value={openaiTokenParam} disabled={busy} onChange={(e) => setOpenaiTokenParam(e.target.value as "max_completion_tokens" | "max_tokens")} className={inputCls}>
                <option value="max_completion_tokens">max_completion_tokens</option>
                <option value="max_tokens">max_tokens（旧网关）</option>
              </select>
            </label>
          ) : (
            <label className="text-sm text-slate-700">
              Anthropic API 版本
              <input value={anthropicVersion} disabled={busy} onChange={(e) => setAnthropicVersion(e.target.value)} className={inputCls} />
            </label>
          )}
        </div>
      </details>

      {mode === "create" && (
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input type="checkbox" checked={setAsActive} onChange={(e) => setSetAsActive(e.target.checked)} className="h-4 w-4" />
          保存后立即将提取与撰写模型切换到此供应商
        </label>
      )}

      <div className="flex flex-wrap justify-end gap-2">
        <button type="button" disabled={busy} onClick={onCancel} className={btnCls}>取消</button>
        <button type="submit" disabled={busy} className="rounded-lg bg-blue-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50">
          {busy ? "正在保存…" : "保存供应商"}
        </button>
      </div>
    </form>
  );
}
