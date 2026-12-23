import type { EvidenceIssue } from "../types";

export function ReportEvidenceIssues({ issues, warnings = [], onOpen }: {
  issues: EvidenceIssue[]; warnings?: string[]; onOpen: (uid: string) => void;
}) {
  if (!issues.length && !warnings.length) return null;
  return <details className="mt-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-950">
    <summary className="cursor-pointer font-semibold">{issues.length ? `待补充素材 · ${issues.length} 条会话` : "生成提示"}</summary>
    <p className="mt-2 leading-6">{warnings.length ? warnings.join("；") : "有日期证据照常成稿。需要纳入遗漏工作时，可在对应项目中补充本期工作备注。"}</p>
    {!!issues.length && <ul className="mt-3 max-h-80 space-y-3 overflow-y-auto">
      {issues.map((issue) => <li key={issue.uid} className="border-t border-amber-200 pt-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <p className="min-w-0 flex-1 break-words"><span className="font-semibold">{issue.project_name}</span> · {issue.title || "未命名会话"}</p>
          <button onClick={() => onOpen(issue.uid)} className="font-medium text-blue-700 underline">查看会话</button>
        </div>
        <p className="mt-1 leading-6">
          {issue.dated_message_count ? `${issue.dated_message_count} 条本期有日期消息` : "无本期带日期消息，本会话不作为工作事实"}
          {issue.undated_message_count > 0 && ` · ${issue.undated_message_count} 条无日期消息已排除`}
          {issue.evidence_incomplete && " · 原文不完整"}
        </p>
        <p className="mt-1 text-amber-800">{issue.sources.map((source) => source.tool + (source.instance === "default" ? "" : `:${source.instance}`)).join(" / ")}</p>
      </li>)}
    </ul>}
  </details>;
}
