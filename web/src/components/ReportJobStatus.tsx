import type { ReportJob } from "../reportTypes";
import { reportErrorMessage } from "../reportErrors";

const stages: Record<string, string> = { prepare: "整理素材", sync: "增量同步", extract: "提炼会话事实", write: "按项目成稿", save: "保存草稿" };

export function ReportJobStatus({ job, active, pending, onCancel, onRetry, onPause }: {
  job: ReportJob; active: boolean; pending: boolean; onCancel: () => void; onRetry: () => void; onPause?: () => void;
}) {
  const progress = job.progress;
  const label = job.state === "queued" ? "等待生成" : job.state === "running" ? stages[progress.stage || "prepare"]
    : job.state === "succeeded" ? "草稿已生成" : "生成已停止";
  return <section role="status" className={`rounded-xl border p-4 text-sm ${job.error ? "border-red-200 bg-red-50 text-red-800" : "border-blue-200 bg-blue-50 text-blue-900"}`}>
    <div className="flex flex-wrap items-center justify-between gap-3"><span>{job.selection?.date_from || "局部改写"} · {label}{progress.project_name && " · " + progress.project_name}</span>
      {active && <button disabled={pending || job.cancel_requested} onClick={onCancel} className="underline">{job.cancel_requested ? "等待当前调用结束后停止…" : "取消生成"}</button>}
      {active && onPause && <button disabled={pending || !!progress.pause_requested} onClick={onPause} className="underline">{progress.pause_requested ? "正在保存断点…" : "暂停生成"}</button>}
      {job.error && <button onClick={onRetry} disabled={pending} className="underline">{job.partial_available ? "继续缺失项目" : "重试此任务"}</button>}
    </div>
    {progress.stage === "sync" && progress.source_key && <p className="mt-2">{progress.source_key} · 来源 {progress.source_current} / {progress.source_total} · 已提交 {progress.sync_upserted || 0} · 跳过 {progress.sync_skipped || 0}</p>}
    <p className="mt-1">{progress.project_total !== undefined && `项目已处理 ${progress.project_current || 0} / ${progress.project_total} · `}模型调用 {progress.calls || 0} 次 · 提炼缓存 {progress.cache_hits || 0} 次 · 日快照复用 {progress.snapshot_hits || 0} 个
      {active && progress.heartbeat_at_ms && ` · 最近保活 ${new Date(progress.heartbeat_at_ms).toLocaleTimeString()}`}</p>
    {progress.sync_reused && <p className="mt-2">已复用同步断点，继续生成。</p>}
    {!!progress.sync_errors?.length && <p className="mt-2">部分来源尚未同步：{progress.sync_errors.join("、")}；继续使用已提交证据。</p>}
    {!!progress.provider_retries && <p className="mt-2">短暂供应商故障重试 {progress.provider_retries} 次。</p>}
    {!!progress.json_retries && <p className="mt-2">JSON 格式纠正重试 {progress.json_retries} 次。</p>}
    {!!progress.validation_retries && <p className="mt-2">字段／证据校验纠正重试 {progress.validation_retries} 次。</p>}
    {!!progress.packet_splits && <p className="mt-2">超大证据包自动拆分 {progress.packet_splits} 次。</p>}
    {progress.history_calls !== undefined && <p className="mt-2">此前任务链已发送 {progress.history_calls} 次；上面显示本次调用。</p>}
    {progress.json_failure && <details className="mt-3 rounded-lg border border-current/15 p-3">
      <summary className="cursor-pointer font-medium">模型输出格式诊断</summary>
      <p className="mt-2">第 {progress.json_failure.call} 次调用 · {progress.json_failure.requested_model}
        {progress.json_failure.line !== null && ` · 第 ${progress.json_failure.line} 行，第 ${progress.json_failure.column} 列`}</p>
      <p className="mt-1">{progress.json_failure.parse_error}</p>
      <p className="mt-2">回复片段{progress.json_failure.redacted && "（凭据已隐藏）"}</p>
      <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-white/60 p-3 text-sm">{progress.json_failure.response_excerpt}</pre>
    </details>}
    {progress.validation_failure && <details className="mt-3 rounded-lg border border-current/15 p-3">
      <summary className="cursor-pointer font-medium">字段与证据校验诊断（{progress.validation_failure.error_code}）</summary>
      <p className="mt-2">第 {progress.validation_failure.call} 次调用 · {progress.validation_failure.requested_model}</p>
      <ul className="mt-1 list-disc pl-5 text-xs">{progress.validation_failure.errors.map((err, idx) =>
        <li key={idx}><code>{err.path}</code>: {err.message}</li>)}</ul>
      <p className="mt-2">回复片段{progress.validation_failure.redacted && "（凭据已隐藏）"}</p>
      <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-white/60 p-3 text-sm">{progress.validation_failure.response_excerpt}</pre>
    </details>}
    {job.error && <p className="mt-2 break-words">{job.error.code} · {job.can_resume === undefined ? job.error.message : reportErrorMessage(job.error)}</p>}
    {job.error && job.recovery?.sync_checkpoint_available && <p className="mt-2">已保存同步断点，重试时校验复用。</p>}
    {job.error && job.runtime && <p className="mt-2 text-xs">构建 {job.runtime.build_id}</p>}
  </section>;
}
