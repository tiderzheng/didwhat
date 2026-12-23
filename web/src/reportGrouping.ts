import { reportLabels } from "./reportLabels";
import type { GeneratedReport, ReportProject, ReportReference } from "./reportTypes";

type ReportFact = ReportProject["facts"][number];
type DraftShape = { contents: Record<string, string>; order: string[] };

const UNDATED = "未注明日期";

export function chineseNumber(value: number): string {
  const digits = "零一二三四五六七八九";
  if (value < 10) return digits[value];
  if (value < 20) return "十" + (value % 10 ? digits[value % 10] : "");
  if (value < 100) return digits[Math.floor(value / 10)] + "十" + (value % 10 ? digits[value % 10] : "");
  return String(value);
}

function reportDateFormatter(timezone: string | undefined): Intl.DateTimeFormat {
  const zone = (timezone || "").trim();
  if (zone && zone.toLowerCase() !== "local") {
    try {
      return new Intl.DateTimeFormat("en-CA", { timeZone: zone });
    } catch {
      // Invalid or unsupported zones fall back to the local timezone.
    }
  }
  return new Intl.DateTimeFormat("en-CA");
}

function dateFromMs(ms: number | undefined, formatter: Intl.DateTimeFormat): string | null {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms === 0) return null;
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) return null;
  let year = "", month = "", day = "";
  for (const part of formatter.formatToParts(date)) {
    if (part.type === "year") year = part.value;
    else if (part.type === "month") month = part.value;
    else if (part.type === "day") day = part.value;
  }
  if (!year || !month || !day) return null;
  return `${year.padStart(4, "0")}-${month.padStart(2, "0")}-${day.padStart(2, "0")}`;
}

function referenceDates(reference: ReportReference | undefined, formatter: Intl.DateTimeFormat): string[] {
  const dates: string[] = [];
  const value = reference?.date;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (trimmed) dates.push(trimmed);
  }
  const timestampDate = dateFromMs(reference?.timestamp_ms, formatter);
  if (timestampDate) dates.push(timestampDate);
  return dates;
}

function factDates(fact: ReportFact, formatter: Intl.DateTimeFormat): string[] {
  const dates: string[] = [];
  const occurred = dateFromMs(fact.occurred_at_ms, formatter);
  if (occurred) dates.push(occurred);
  for (const reference of fact.references ?? []) {
    dates.push(...referenceDates(reference, formatter));
  }
  return dates;
}

function itemDates(item: ReportProject["items"][number], project: ReportProject, formatter: Intl.DateTimeFormat): string[] {
  const dates: string[] = [];
  for (const reference of item.references ?? []) {
    dates.push(...referenceDates(reference, formatter));
  }
  const factsById = new Map((project.facts ?? []).map((fact) => [fact.fact_id, fact]));
  for (const factId of item.fact_ids ?? []) {
    const fact = factsById.get(factId);
    if (fact) dates.push(...factDates(fact, formatter));
  }
  return dates;
}

function projectDates(project: ReportProject, formatter: Intl.DateTimeFormat): string[] {
  const dates: string[] = [];
  for (const reference of project.references ?? []) {
    dates.push(...referenceDates(reference, formatter));
  }
  for (const item of project.items ?? []) {
    for (const reference of item.references ?? []) {
      dates.push(...referenceDates(reference, formatter));
    }
  }
  for (const fact of project.facts ?? []) dates.push(...factDates(fact, formatter));
  return dates;
}

function latestDate(dates: Iterable<string>): string | null {
  let latest: string | null = null;
  for (const date of dates) {
    if (latest === null || date > latest) latest = date;
  }
  return latest;
}

type DateEntry = { project: ReportProject; items: string[] | null; content: string | null };

export function renderReportByDate(report: GeneratedReport): string {
  const formatter = reportDateFormatter(report.timezone);
  const period = report.date_from === report.date_to ? report.date_from : `${report.date_from} ～ ${report.date_to}`;
  const title = `# 工作${reportLabels[report.report_type]} · ${period}`;
  const buckets = new Map<string, DateEntry[]>();
  const addEntry = (date: string, entry: DateEntry) => {
    const entries = buckets.get(date);
    if (entries) entries.push(entry);
    else buckets.set(date, [entry]);
  };

  for (const project of report.projects ?? []) {
    const items = project.items ?? [];
    const contentMd = project.content_md ?? "";
    if (!project.edited && items.length) {
      const byDate = new Map<string, string[]>();
      for (const item of items) {
        const date = latestDate(itemDates(item, project, formatter)) ?? UNDATED;
        const texts = byDate.get(date);
        if (texts) texts.push(item.text);
        else byDate.set(date, [item.text]);
      }
      for (const [date, texts] of byDate) addEntry(date, { project, items: texts, content: null });
    } else if (project.edited || contentMd.trim()) {
      const date = latestDate(projectDates(project, formatter)) ?? (report.date_to || UNDATED);
      addEntry(date, { project, items: null, content: contentMd });
    }
  }

  const dates = [...buckets.keys()].sort((a, b) => {
    if (a === UNDATED) return b === UNDATED ? 0 : 1;
    if (b === UNDATED) return -1;
    return a < b ? -1 : a > b ? 1 : 0;
  });
  const parts = [title];
  for (const date of dates) {
    parts.push(`## ${date}`);
    for (const [index, entry] of buckets.get(date)!.entries()) {
      parts.push(`### ${chineseNumber(index + 1)}、${entry.project.project_name}`);
      if (entry.items) {
        if (entry.items.length) {
          parts.push(entry.items.map((text, itemIndex) => `${itemIndex + 1}. ${text}`).join("\n\n"));
        }
      } else if (entry.content) {
        parts.push(entry.content);
      }
    }
  }
  return parts.join("\n\n") + "\n";
}

function applyDraft(report: GeneratedReport, draft: DraftShape): GeneratedReport {
  const byId = new Map(report.projects.map((project) => [project.project_id, project]));
  const ordered: ReportProject[] = [];
  const seen = new Set<string>();
  for (const id of draft.order ?? []) {
    const project = byId.get(id);
    if (project && !seen.has(id)) {
      seen.add(id);
      ordered.push(project);
    }
  }
  for (const project of report.projects) {
    if (!seen.has(project.project_id)) ordered.push(project);
  }
  return {
    ...report,
    projects: ordered.map((project) => {
      const draftContent = draft.contents?.[project.project_id];
      const content = draftContent !== undefined ? draftContent : project.content_md;
      return {
        ...project,
        content_md: content,
        edited: project.edited || (draftContent !== undefined && draftContent !== project.content_md),
      };
    }),
  };
}

export function resolveReportByDateContent(report: GeneratedReport, dirty: boolean, draft?: DraftShape): string {
  if (!dirty && report.content_by_date_md) return report.content_by_date_md;
  return renderReportByDate(draft ? applyDraft(report, draft) : report);
}
