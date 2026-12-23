import type { BacklogSpreadPlan } from "../reportTypes";

const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

function formatDateLocal(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function todayStr(): string {
  return formatDateLocal(new Date());
}

export function weekdayLabel(iso: string): string {
  const [y, m, d] = iso.split("-").map(Number);
  if (!y || !m || !d) return "";
  return WEEKDAYS[new Date(y, m - 1, d).getDay()] || "";
}

export function buildWeekdayRange(mode: "rest_of_week" | "tomorrow_to_fri" | "next_week"): string[] {
  const now = new Date();
  const base = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const dow = base.getDay(); // 0 Sun .. 6 Sat
  const dates: string[] = [];
  if (mode === "next_week") {
    const daysToNextMon = dow === 0 ? 1 : 8 - dow;
    for (let i = 0; i < 5; i++) {
      const d = new Date(base);
      d.setDate(base.getDate() + daysToNextMon + i);
      dates.push(formatDateLocal(d));
    }
    return dates;
  }
  const startOffset = mode === "tomorrow_to_fri" ? 1 : 0;
  const start = new Date(base);
  start.setDate(base.getDate() + startOffset);
  const startDow = start.getDay();
  if (startDow === 0 || startDow === 6) {
    return buildWeekdayRange("next_week");
  }
  for (let d = startDow; d <= 5; d++) {
    const cur = new Date(start);
    cur.setDate(start.getDate() + (d - startDow));
    dates.push(formatDateLocal(cur));
  }
  return dates.length ? dates : buildWeekdayRange("next_week");
}

export function formatWeeklyText(plan: BacklogSpreadPlan): string {
  const w = plan.weekly_recommendation;
  const lines = [
    `# 本周周报汇报建议`,
    ``,
    `**核心主线**：${w.headline}`,
    ``,
    `**汇报策略**：${w.strategy_summary}`,
  ];
  if (w.themes.length) {
    lines.push("", "## 建议归并主题");
    w.themes.forEach((th, i) => {
      lines.push(`${i + 1}. **${th.title}**（${th.project_names.join("、") || "跨项目"}）：${th.angle}`);
    });
  }
  if (w.highlights.length) {
    lines.push("", "## 建议前置亮点");
    w.highlights.forEach((h) => lines.push(`- ${h}`));
  }
  if (w.risks_and_next.length) {
    lines.push("", "## 风险与下周计划建议");
    w.risks_and_next.forEach((r) => lines.push(`- ${r}`));
  }
  return lines.join("\n") + "\n";
}


