import { useState, type Dispatch, type SetStateAction } from "react";
import { Check, Copy, Sparkles, X } from "lucide-react";
import { applyBacklogPlan, planBacklogSpread } from "../reportApi";
import type { BacklogSpreadPlan, ReportStyle } from "../reportTypes";
import { buildWeekdayRange, weekdayLabel, formatWeeklyText } from "./backlogFormat";
import { ApiError } from "../api";

type Props = {
  open: boolean; selectedIds: Set<string>; pendingCount: number; ready: boolean;
  activePlan: BacklogSpreadPlan | null;
  setActivePlan: Dispatch<SetStateAction<BacklogSpreadPlan | null>>;
  setError: (value: string | null) => void; setNotice: (value: string | null) => void;
  load: () => Promise<void>; copyText: (text: string, label: string) => Promise<boolean>;
};

export function BacklogPlanner({ open, selectedIds, pendingCount, ready, activePlan, setActivePlan, setError, setNotice, load, copyText }: Props) {
  const counts = { pending: pendingCount };
  const [applying, setApplying] = useState(false);
  const [conflicts, setConflicts] = useState<Array<{ item_id: string; reason: string }>>([]);
  const [targetDates, setTargetDates] = useState<string[]>(() => buildWeekdayRange("rest_of_week"));
  const [addDateInput, setAddDateInput] = useState("");
  const [planStyle, setPlanStyle] = useState<ReportStyle>("balanced");
  const [planInstruction, setPlanInstruction] = useState("");
  const [planning, setPlanning] = useState(false);
  const [planTab, setPlanTab] = useState<"daily" | "weekly">("daily");


  const handleRunAiPlan = async () => {
    if (!ready || planning || applying) return;
    if (!targetDates.length) {
      setError("请至少保留 1 个目标汇报日期。");
      return;
    }
    setPlanning(true);
    setConflicts([]);
    setError(null);
    setNotice(null);
    try {
      const ids = selectedIds.size > 0 ? [...selectedIds] : undefined;
      const plan = await planBacklogSpread({
        target_dates: targetDates,
        item_ids: ids,
        style: planStyle,
        instruction: planInstruction.trim(),
        apply: false,
      });
      setActivePlan(plan);
      setPlanTab("daily");
      setNotice(`AI（${plan.model}）已完成 ${plan.item_ids.length} 条素材在 ${plan.target_dates.length} 天内的科学均摊与周报建议规划。`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "AI 规划失败");
    } finally {
      setPlanning(false);
    }
  };

  const handleApplyPlan = async (planId: string) => {
    if (applying || planning) return;
    setApplying(true);
    setError(null);
    setNotice(null);
    try {
      const res = await applyBacklogPlan(planId);
      setActivePlan((prev) => (prev && prev.plan_id === planId ? { ...prev, applied: true } : prev));
      setNotice(`已将计划日期与 AI 分配理由写入 ${res.applied_items} 条素材。`);
      await load();
    } catch (e) {
      if (e instanceof ApiError && e.detail?.code === "plan_conflict") {
        setConflicts(e.detail.conflicts || []);
        await load();
      }
      setError(e instanceof Error ? e.message : "应用计划失败");
    } finally {
      setApplying(false);
    }
  };

  const addTargetDate = () => {
    const val = addDateInput.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(val)) return;
    setTargetDates((prev) => [...new Set([...prev, val])].sort());
    setAddDateInput("");
  };

  if (!open) return null;
  return (
        <section className="rounded-xl border border-indigo-200 bg-white p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="flex items-center gap-1.5 text-base font-semibold text-indigo-950">
                <Sparkles className="h-4 w-4 text-indigo-600" />AI 科学均摊与周报汇报建议
              </h3>
              <p className="text-xs text-gray-500">
                {selectedIds.size > 0
                  ? `将针对当前勾选的 ${selectedIds.size} 条素材进行科学排期。`
                  : `未勾选具体条目时，将自动对全部 ${counts.pending} 条“待报”素材进行科学均摊。`}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <button onClick={() => setTargetDates(buildWeekdayRange("rest_of_week"))} className="rounded border border-gray-200 px-2 py-1 text-gray-600 hover:bg-gray-50">今天～周五</button>
              <button onClick={() => setTargetDates(buildWeekdayRange("tomorrow_to_fri"))} className="rounded border border-gray-200 px-2 py-1 text-gray-600 hover:bg-gray-50">明天～周五</button>
              <button onClick={() => setTargetDates(buildWeekdayRange("next_week"))} className="rounded border border-gray-200 px-2 py-1 text-gray-600 hover:bg-gray-50">下周一～周五</button>
            </div>
          </div>

          <div className="space-y-2">
            <div className="text-xs font-medium text-gray-600">目标汇报日期（{targetDates.length} 天）</div>
            <div className="flex flex-wrap items-center gap-2">
              {targetDates.map((d) => (
                <span key={d} className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700">
                  {d} {weekdayLabel(d)}
                  <button onClick={() => setTargetDates((prev) => prev.filter((x) => x !== d))} aria-label={`移除 ${d}`} className="text-indigo-400 hover:text-indigo-700">
                    <X className="h-3 w-3" />
                  </button>
                </span>
              ))}
              <div className="inline-flex items-center gap-1">
                <input type="date" value={addDateInput} onChange={(e) => setAddDateInput(e.target.value)} className="rounded border border-gray-200 px-2 py-1 text-xs" />
                <button onClick={addTargetDate} className="rounded border border-gray-200 px-2 py-1 text-xs text-gray-700 hover:bg-gray-50">加一天</button>
              </div>
            </div>
          </div>

          <div className="grid gap-3 md:grid-cols-[180px_1fr_auto]">
            <select value={planStyle} onChange={(e) => setPlanStyle(e.target.value as ReportStyle)} className="rounded-lg border border-gray-200 px-3 py-2 text-sm">
              <option value="balanced">标准均衡风格</option>
              <option value="tech">技术细节风格</option>
              <option value="exec">管理层结果风格</option>
            </select>
            <input
              value={planInstruction}
              onChange={(e) => setPlanInstruction(e.target.value)}
              placeholder="可选补充要求，例如：周二三重点突出核心改造，周五安排验收与收口…"
              className="rounded-lg border border-gray-200 px-3 py-2 text-sm"
            />
            <button disabled={!ready || planning || applying || !targetDates.length} onClick={() => void handleRunAiPlan()} className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
              <Sparkles className="h-4 w-4" />{planning ? "AI 规划中…" : "调用 AI 生成方案"}
            </button>
          </div>

          {/* AI Plan Output */}
          {conflicts.length > 0 && <div role="alert" className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
            <p>规划已过期，以下素材未应用；请重新生成方案。</p>
            <ul className="mt-2 list-disc pl-5">{conflicts.map((conflict) => {
              const item = activePlan?.daily_plan.flatMap((day) => day.assignments).find((a) => a.item_id === conflict.item_id);
              return <li key={conflict.item_id}>{item ? `${item.project_name}：${item.text}` : conflict.item_id}（{conflict.reason === "deleted" ? "已删除" : "已修改"}）</li>;
            })}</ul>
          </div>}
          {activePlan && (
            <div className="mt-4 rounded-xl border border-indigo-100 bg-indigo-50/30 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <button onClick={() => setPlanTab("daily")} className={`rounded-lg px-3 py-1.5 text-sm font-medium ${planTab === "daily" ? "bg-indigo-600 text-white" : "bg-white text-gray-700 border border-gray-200"}`}>
                    每日日报均摊（{activePlan.daily_plan.length} 天）
                  </button>
                  <button onClick={() => setPlanTab("weekly")} className={`rounded-lg px-3 py-1.5 text-sm font-medium ${planTab === "weekly" ? "bg-indigo-600 text-white" : "bg-white text-gray-700 border border-gray-200"}`}>
                    本周周报汇报建议
                  </button>
                  <span className="text-xs text-gray-500">模型：{activePlan.model}</span>
                </div>
                <div className="flex items-center gap-2">
                  {planTab === "weekly" && (
                    <button onClick={() => void copyText(formatWeeklyText(activePlan), "周报建议")} className="inline-flex items-center gap-1 rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-50">
                      <Copy className="h-3.5 w-3.5" />复制周报建议
                    </button>
                  )}
                  <button
                    disabled={activePlan.applied || applying || planning || conflicts.length > 0}
                    onClick={() => void handleApplyPlan(activePlan.plan_id)}
                    className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:bg-emerald-100 disabled:text-emerald-700"
                  >
                    <Check className="h-3.5 w-3.5" />{activePlan.applied ? "已应用计划日期到素材库" : "一键应用计划日期到素材库"}
                  </button>
                </div>
              </div>

              {planTab === "daily" ? (
                <div className="grid gap-3 md:grid-cols-2">
                  {activePlan.daily_plan.map((day) => (
                    <div key={day.date} className="rounded-lg border border-gray-200 bg-white p-3.5 space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <div>
                          <div className="text-sm font-semibold text-gray-900">{day.date} {weekdayLabel(day.date)} · {day.assignments.length} 项</div>
                          <div className="text-xs text-indigo-700">{day.focus}</div>
                        </div>
                        {day.content_md && (
                          <button onClick={() => void copyText(day.content_md, ` ${day.date} 日报`)} className="inline-flex items-center gap-1 rounded border border-gray-200 px-2 py-1 text-xs text-gray-700 hover:bg-gray-50">
                            <Copy className="h-3.5 w-3.5" />复制当天日报
                          </button>
                        )}
                      </div>
                      {day.assignments.length === 0 ? (
                        <p className="text-xs text-gray-400">当天无分配任务，建议聚焦补充进展或收尾。</p>
                      ) : (
                        <ul className="space-y-1.5">
                          {day.assignments.map((a) => (
                            <li key={a.item_id} className="rounded-md bg-gray-50 px-2.5 py-2 text-xs">
                              <div className="font-medium text-gray-800">【{a.project_name}】{a.text}</div>
                              {a.reason && <div className="mt-0.5 text-gray-500">AI 理由：{a.reason}</div>}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="rounded-lg border border-gray-200 bg-white p-4 space-y-3 text-sm">
                  <div>
                    <div className="text-xs font-medium text-gray-500">周度核心主线</div>
                    <div className="mt-0.5 text-base font-semibold text-gray-900">{activePlan.weekly_recommendation.headline}</div>
                  </div>
                  <div>
                    <div className="text-xs font-medium text-gray-500">整体汇报思路与口吻建议</div>
                    <p className="mt-0.5 text-gray-700 whitespace-pre-wrap">{activePlan.weekly_recommendation.strategy_summary}</p>
                  </div>
                  {activePlan.weekly_recommendation.themes.length > 0 && (
                    <div className="space-y-2">
                      <div className="text-xs font-medium text-gray-500">建议归并的交付主题</div>
                      <div className="grid gap-2 md:grid-cols-2">
                        {activePlan.weekly_recommendation.themes.map((th, i) => (
                          <div key={i} className="rounded-lg border border-gray-200 bg-gray-50 p-3">
                            <div className="font-medium text-gray-900">{i + 1}. {th.title}</div>
                            {th.project_names.length > 0 && <div className="mt-0.5 text-xs text-indigo-700">涉及项目：{th.project_names.join("、")}</div>}
                            <div className="mt-1 text-xs text-gray-600">{th.angle}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                  <div className="grid gap-3 md:grid-cols-2">
                    {activePlan.weekly_recommendation.highlights.length > 0 && (
                      <div className="rounded-lg border border-emerald-100 bg-emerald-50/50 p-3">
                        <div className="text-xs font-medium text-emerald-800">建议前置突出的亮点</div>
                        <ul className="mt-1 list-disc pl-4 space-y-1 text-xs text-emerald-950">
                          {activePlan.weekly_recommendation.highlights.map((h, i) => <li key={i}>{h}</li>)}
                        </ul>
                      </div>
                    )}
                    {activePlan.weekly_recommendation.risks_and_next.length > 0 && (
                      <div className="rounded-lg border border-amber-100 bg-amber-50/50 p-3">
                        <div className="text-xs font-medium text-amber-800">未完成项、风险与下周建议</div>
                        <ul className="mt-1 list-disc pl-4 space-y-1 text-xs text-amber-950">
                          {activePlan.weekly_recommendation.risks_and_next.map((r, i) => <li key={i}>{r}</li>)}
                        </ul>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
  );
}

