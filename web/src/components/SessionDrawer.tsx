import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Check, Clock, FolderGit2, Layers, X } from "lucide-react";
import { fetchSessionDetail, patchSession } from "../api";
import { appendEvidence } from "../evidence";
import type { SessionDetail } from "../types";
import type { Mutate } from "../useProjects";
import { SourceBadge } from "./SourceBadge";

function time(ms: number | null): string {
  return ms ? new Date(ms).toLocaleString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "时间未记录";
}

export function SessionDrawer({ uid, onClose, mutate, busy }: {
  uid: string | null; onClose: () => void; mutate: Mutate; busy: boolean;
}) {
  const [sourceId, setSourceId] = useState("");
  const [reload, setReload] = useState(0);
  const [record, setRecord] = useState<{ key: string; data: SessionDetail } | null>(null);
  const [loading, setLoading] = useState(false);
  const [more, setMore] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [project, setProject] = useState("");
  const key = (uid || "") + "|" + sourceId + "|" + reload;
  const current = useRef(key);
  current.current = key;
  const controller = useRef<AbortController | null>(null);
  const detail = record?.key === key ? record.data : null;

  useEffect(() => { setSourceId(""); }, [uid]);
  useEffect(() => {
    controller.current?.abort();
    setRecord(null);
    setError(null);
    setPending(false);
    setMore(false);
    setEditing(false);
    if (!uid) { setLoading(false); return; }
    const abort = new AbortController();
    controller.current = abort;
    setLoading(true);
    fetchSessionDetail(uid, sourceId ? { source_id: sourceId } : undefined, abort.signal)
      .then((data) => {
        if (current.current === key && !abort.signal.aborted) { setRecord({ key, data }); setProject(data.project_name); }
      })
      .catch((cause) => { if (current.current === key && !abort.signal.aborted) setError(String(cause)); })
      .finally(() => { if (current.current === key) setLoading(false); });
    return () => abort.abort();
  }, [uid, sourceId, key]);

  const change = async (payload: Parameters<typeof patchSession>[1], inclusion?: boolean) => {
    if (!detail || pending || busy) return;
    const target = detail.uid;
    setPending(true);
    setError(null);
    try {
      await mutate(() => patchSession(target, payload));
      if (current.current !== key) return;
      if (inclusion != null) setRecord({ key, data: { ...detail, included_in_report: inclusion } });
      else {
        const data = await fetchSessionDetail(target, sourceId ? { source_id: sourceId } : undefined);
        if (current.current === key) { setRecord({ key, data }); setProject(data.project_name); setEditing(false); }
      }
    } catch (cause) { if (current.current === key) setError(String(cause)); }
    finally { if (current.current === key) setPending(false); }
  };

  const loadMore = async () => {
    if (!detail?.has_more || more || busy || pending) return;
    const abort = new AbortController();
    controller.current = abort;
    setMore(true);
    setError(null);
    try {
      const next = await fetchSessionDetail(detail.uid, {
        offset: detail.next_offset ?? 0, char_offset: detail.next_char_offset ?? 0, source_id: sourceId || undefined,
      }, abort.signal);
      if (current.current !== key || abort.signal.aborted) return;
      if (next.evidence_revision !== detail.evidence_revision) throw new Error("会话已更新，请重新加载后继续阅读");
      const messages = appendEvidence(detail.messages, next.messages, (message) => String(message.seq));
      setRecord({ key, data: { ...next, messages,
        messages_truncated: next.has_more || next.evidence_incomplete || messages.some((message) => message.continues),
      } });
    } catch (cause) { if (current.current === key && !abort.signal.aborted) setError(String(cause)); }
    finally { if (current.current === key) setMore(false); }
  };

  if (!uid) return null;
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/30 backdrop-blur-[1px]" onClick={onClose}>
      <div className="flex h-full w-full max-w-3xl flex-col bg-white shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-6 py-4">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              {detail?.sources.map((tag) => <SourceBadge key={tag} tag={tag} />)}
              {detail?.is_merged && <span className="inline-flex items-center gap-1 rounded-md border border-teal-200 bg-teal-50 px-2 py-0.5 text-xs text-teal-700"><Layers className="h-3 w-3" />跨源已合并</span>}
            </div>
            <h2 className="mt-2 text-base font-semibold text-slate-900">{loading ? "加载会话详情..." : detail?.title || uid}</h2>
          </div>
          <button aria-label="关闭详情" onClick={onClose} className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100"><X className="h-5 w-5" /></button>
        </div>
        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-4">
          {error && <div role="alert" className="flex items-center justify-between gap-3 rounded-lg bg-red-50 p-3 text-sm text-red-700">
            <span>{error}</span><button onClick={() => setReload((n) => n + 1)} disabled={busy || pending} className="underline">重新加载</button>
          </div>}
          {pending && <p role="status" className="text-sm text-blue-700">正在保存...</p>}
          {detail && <>
            <div className="space-y-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4 text-sm text-slate-600">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <FolderGit2 className="h-4 w-4 text-slate-400" />
                  <span>所属项目：</span>
                  {editing ? <>
                    <input aria-label="会话项目归属" value={project} onChange={(e) => setProject(e.target.value)} disabled={busy || pending}
                      onKeyDown={(e) => e.key === "Enter" && void change({ project_name: project.trim() })}
                      className="rounded border border-slate-300 bg-white px-2 py-1 text-sm" />
                    <button aria-label="保存会话项目归属" disabled={busy || pending} onClick={() => void change({ project_name: project.trim() })} className="rounded bg-blue-600 px-2 py-1 text-white"><Check className="h-3.5 w-3.5" /></button>
                    <button onClick={() => setEditing(false)} disabled={pending} className="text-slate-500">取消</button>
                  </> : <>
                    <b className="text-slate-900">{detail.project_name}</b>
                    <button onClick={() => setEditing(true)} disabled={busy || pending} className="text-blue-600">调整归属</button>
                    {detail.project_override && <button onClick={() => void change({ clear_project_override: true })} disabled={busy || pending} className="text-blue-600">恢复自动归属</button>}
                  </>}
                </div>
                <label className="inline-flex items-center gap-2">
                  <input type="checkbox" checked={detail.included_in_report} disabled={busy || pending}
                    onChange={() => void change({ included_in_report: !detail.included_in_report }, !detail.included_in_report)}
                    className="h-4 w-4 rounded border-slate-300 text-blue-600" />
                  纳入日报/周报素材
                </label>
              </div>
              <div className="flex items-center gap-2 text-xs"><Clock className="h-3.5 w-3.5" />{time(detail.started_at_ms)} → {time(detail.ended_at_ms)}</div>
              {detail.cwd && <div className="break-all font-mono text-xs text-slate-500">CWD: {detail.cwd}</div>}
              <div className="flex flex-wrap gap-3 text-xs">
                <span>全程轮次：<b>{detail.turn_count}</b></span><span>工具调用：<b>{detail.tool_call_count}</b></span>
                <span>报错：<b>{detail.friction.tool_error_count || 0}</b></span><span>重试：<b>{detail.friction.retry_count || 0}</b></span>
                {detail.git_branch && <span className="font-mono">{detail.git_branch}</span>}
              </div>
              {detail.provenance.length > 1 && <label className="flex flex-wrap items-center gap-2 text-xs">
                证据来源
                <select aria-label="证据来源" value={sourceId} onChange={(e) => setSourceId(e.target.value)} disabled={busy || pending} className="max-w-full rounded border border-slate-300 bg-white px-2 py-1">
                  <option value="">统一展示轨迹</option>
                  {detail.provenance.map((source) => <option key={source.source_id} value={source.source_id}>{source.source_tool} · {source.native_session_id.slice(0, 12)}</option>)}
                </select>
              </label>}
              {detail.transcript_raw_ref && <div className="break-all font-mono text-xs text-slate-500">原文引用：{detail.transcript_raw_ref}</div>}
            </div>
            {detail.evidence_incomplete && <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">原始证据不完整，请同步并核对来源后再用于汇报。</div>}
            {!!detail.friction.highlights?.length && <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-4">
              <h3 className="flex items-center gap-1.5 text-sm font-semibold text-amber-800"><AlertTriangle className="h-4 w-4" />排查 / 攻坚痕迹</h3>
              <ul className="mt-2 list-disc space-y-1 pl-4 text-sm text-amber-900">{detail.friction.highlights.map((highlight, index) => <li key={index} className="break-words">{highlight}</li>)}</ul>
            </div>}
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
                <h3>对话轨迹：已显示 {detail.messages.length} / {detail.stored_message_count} 条</h3>
                <span className="font-mono">uid: {detail.uid}</span>
              </div>
              {detail.messages.length === 0 && <p className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">该来源没有文本消息记录。</p>}
              {detail.messages.map((message) => <div key={message.seq} className={"rounded-xl border p-3.5 text-sm " + (message.role === "user" ? "border-blue-200 bg-blue-50/50" : "border-slate-200 bg-white")}>
                <div className="mb-1.5 flex items-center justify-between text-xs text-slate-500">
                  <span className="font-semibold">{message.role === "user" ? "我 (User)" : message.role}{message.tool_name ? " · " + message.tool_name : ""}</span>
                  <span>{time(message.timestamp_ms)}</span>
                </div>
                <pre className="whitespace-pre-wrap break-words font-sans text-[13px] leading-relaxed text-slate-800">{message.content}</pre>
                {message.continues && <p className="mt-2 text-xs text-amber-700">此条内容尚未读完，继续加载可查看剩余部分。</p>}
              </div>)}
              {detail.has_more && <button onClick={() => void loadMore()} disabled={more || busy || pending} className="w-full rounded-xl border border-slate-300 bg-white py-2.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50">{more ? "正在加载..." : "继续加载完整轨迹"}</button>}
            </div>
          </>}
        </div>
      </div>
    </div>
  );
}
