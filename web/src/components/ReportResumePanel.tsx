import { useState } from "react";
import type { ReportResumePreview, ReportRetryOptions } from "../reportTypes";

export function ReportResumePanel({ preview, projectIds, pending, onContinue, onClose }: {
  preview: ReportResumePreview; projectIds?: string[]; pending: boolean;
  onContinue: (options: ReportRetryOptions) => void; onClose: () => void;
}) {
  const [approvedKey, setApprovedKey] = useState<string | null>(null);
  const approvalKey = JSON.stringify({ job_id: preview.job_id, destinations: preview.destinations, project_ids: projectIds });
  const approve = approvedKey === approvalKey;
  const reusable = preview.projects.filter((p) => p.can_reuse_completed).length;
  const reconfirm = preview.projects.filter((p) => p.requires_snapshot_confirmation && (!projectIds || projectIds.includes(p.project_id)));
  if (preview.completed_job_id) return <section className="rounded-xl border border-emerald-200 bg-emerald-50 p-5 text-sm text-emerald-950">
    <h3 className="font-semibold">任务链已经完成</h3><p className="mt-2">读取已完成成果，不新增模型调用或重复保存报告。</p>
    <div className="mt-4 flex gap-3"><button disabled={pending} onClick={() => onContinue({})} className="rounded-lg bg-emerald-700 px-4 py-2 font-medium text-white">{preview.completed_report_id ? "打开完整草稿" : "查看已完成准备"}</button><button disabled={pending} onClick={onClose} className="underline">关闭</button></div>
  </section>;
  return <section className="rounded-xl border border-blue-200 bg-blue-50 p-5 text-sm text-blue-950">
    <h3 className="font-semibold">继续前核对本次消耗</h3>
    <p className="mt-2">此前已发送 {preview.history_calls} 次 · 本次新任务上限 {preview.max_calls} 次 · 可沿用 {reusable} 个完整项目成果。</p>
    {!!preview.uncertain_calls && <p className="mt-2 text-amber-900">其中 {preview.uncertain_calls} 次发送后结果未确认，可能已计费；继续时缺失步骤可能需要再次请求。</p>}
    <p className="mt-2">{projectIds ? `只补做勾选的 ${projectIds.length} 个缺失项目；其余已完成项目不重写。` : "只补做缺失或素材已变化的项目；有效成果不重写。"}</p>
    {!!reconfirm.length && <p role="alert" className="mt-3 text-amber-900">{reconfirm.map((p) => p.project_name).join("、")} 的人工快照含已退出本次范围的材料。请按当前会话生成并确认相关当日日报，再继续；历史改稿保留，不发送。其余项目仍可先完成。</p>}
    {preview.destination_confirmation_required && <div className="mt-3 space-y-2"><p>发送去向已变化：</p>{preview.destinations.extraction && <p>提取：{preview.destinations.extraction.base_url} · {preview.destinations.extraction.model}</p>}{preview.destinations.writing && <p>撰写：{preview.destinations.writing.base_url} · {preview.destinations.writing.model}</p>}<label className="flex items-start gap-2"><input type="checkbox" checked={approve} onChange={(e) => setApprovedKey(e.target.checked ? approvalKey : null)} />批准把本次缺失步骤的选中材料发送到以上新去向</label></div>}
    <div className="mt-4 flex gap-3"><button disabled={pending || preview.destination_confirmation_required && !approve} onClick={() => onContinue({ ...(projectIds ? { project_ids: projectIds } : {}), approve_destination_change: approve, expected_destinations: preview.destinations })} className="rounded-lg bg-blue-600 px-4 py-2 font-medium text-white disabled:opacity-50">确认继续，只补缺失</button><button disabled={pending} onClick={onClose} className="underline">暂不继续</button></div>
  </section>;
}
