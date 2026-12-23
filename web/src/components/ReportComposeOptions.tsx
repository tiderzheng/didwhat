import { Settings2, Sparkles } from "lucide-react";
import type { ReportSettings, ReportStyle, ReportType } from "../reportTypes";

const input = "rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-blue-500 focus:outline-none";

export function ReportComposeOptions({ dateFrom, dateTo, timezone, reportType, style, settings, configError, onSettings, onTimezone, onType, onStyle, onPreset }: {
  dateFrom: string; dateTo: string; timezone: string; reportType: ReportType; style: ReportStyle;
  settings: ReportSettings | null; configError: string | null; onSettings: () => void;
  onTimezone: (value: string) => void; onType: (value: ReportType) => void; onStyle: (value: ReportStyle) => void;
  onPreset?: (preset: string) => void;
}) {
  return <>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 className="flex items-center gap-2 text-lg font-semibold"><Sparkles className="h-5 w-5 text-blue-600" />按项目生成工作报告</h2>
        <p className="mt-1 text-sm text-slate-500">{dateFrom && dateTo ? `${dateFrom} ～ ${dateTo} · 以已勾选会话为素材` : "请选择单日或日期范围。"}</p></div>
      <button onClick={onSettings} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-2 text-sm hover:bg-slate-50"><Settings2 className="h-4 w-4" />模型设置</button>
    </div>
    {configError && <p role="alert" className="mt-4 text-sm text-red-700">读取模型配置失败：{configError}</p>}
    {settings && !settings.ready && <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl bg-blue-50 p-4 text-sm text-blue-900"><span>先配置提取／撰写模型并开启证据发送。</span><button onClick={onSettings} className="font-medium underline">去设置模型</button></div>}
    {settings?.ready && <p className="mt-3 text-sm text-slate-500">提取：{settings.extraction_model} · 撰写：{settings.writing_model} · 调用上限 {settings.max_calls} 次</p>}
    <div className="mt-4 grid gap-3 sm:grid-cols-3">
      <label className="text-sm text-slate-700">类型<select aria-label="汇报类型" value={reportType} onChange={(e) => onType(e.target.value as ReportType)} className={input + " mt-1 w-full"}>
        <option value="daily" disabled={dateFrom !== dateTo}>日报</option><option value="weekly">周报</option><option value="monthly">月报</option><option value="quarterly">季报</option><option value="yearly">年报</option></select></label>
      <label className="text-sm text-slate-700">口吻<select aria-label="汇报口吻" value={style} onChange={(e) => onStyle(e.target.value as ReportStyle)} className={input + " mt-1 w-full"}><option value="balanced">标准均衡</option><option value="tech">技术负责人</option><option value="exec">管理层汇报</option></select></label>
      <label className="text-sm text-slate-700">报告时区<input aria-label="报告时区" value={timezone} onChange={(e) => onTimezone(e.target.value)} className={input + " mt-1 w-full"} placeholder="Asia/Shanghai 或 local" /></label>
    </div>
    {onPreset && <label className="mt-3 block text-sm text-slate-700">自然周期<select aria-label="报告自然周期" value="" onChange={(e) => { if (e.target.value) onPreset(e.target.value); }} className={input + " ml-2"}>
      <option value="">保留当前日期范围</option><option value="month">本月</option><option value="last_month">上月</option><option value="quarter">本季</option><option value="last_quarter">上季</option><option value="year">今年</option><option value="last_year">去年</option></select><span className="ml-2 text-slate-500">按报告时区解析，显示实际起止日</span></label>}
  </>;
}
