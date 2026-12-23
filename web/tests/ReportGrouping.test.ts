import { createElement } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, expect, it, vi } from "vitest";
import { ReportEditor } from "../src/components/ReportEditor";
import { chineseNumber, renderReportByDate, resolveReportByDateContent } from "../src/reportGrouping";
import { saveReport } from "../src/reportApi";
import { downloadReport, plainReport } from "../src/reportTransfers";
import type { GeneratedReport, ReportProject, ReportReference } from "../src/reportTypes";
import { catalog, report } from "./reportFixtures";

vi.mock("../src/reportApi", () => ({ saveReport: vi.fn(), confirmSnapshots: vi.fn(), fetchSnapshot: vi.fn(), importReportToBacklog: vi.fn() }));
vi.mock("../src/reportTransfers", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/reportTransfers")>();
  return { ...actual, downloadReport: vi.fn() };
});

let renderer: ReactTestRenderer;
function text(node: ReactTestInstance): string {
  return node.children.map((child) => typeof child === "string" ? child : text(child)).join("");
}
const button = (label: string) => renderer.root.findAllByType("button").find((node) => text(node) === label)!;
const reference = (date?: string, quote = "引用"): ReportReference => ({ kind: "manual", quote, date });
const sessionRef = (timestamp_ms: number, date?: string): ReportReference => ({ kind: "session", quote: "引用", timestamp_ms, date });
const tier = (content_md: string, content_by_date_md?: string) => ({
  level: 1, name: "精简", content_md, chars: 20, original_chars: 100, terminal: false, created_at_ms: 0,
  ...(content_by_date_md === undefined ? {} : { content_by_date_md }),
});
const project = (id: string, name: string, items: ReportProject["items"] = [], facts: ReportProject["facts"] = [],
  overrides: Partial<ReportProject> = {}): ReportProject => ({
  project_id: id, project_name: name, content_md: "", edited: false, priority: 0, items, facts, ...overrides,
});
const detailedReport = (projects: ReportProject[], overrides: Partial<GeneratedReport> = {}): GeneratedReport => ({
  ...report(), report_type: "daily", date_from: "2026-12-04", date_to: "2026-12-06",
  timezone: "Asia/Shanghai", projects, ...overrides,
});
const localNoon = (year: number, month: number, day: number) => new Date(year, month - 1, day, 12, 0, 0).getTime();
const occurrences = (haystack: string, needle: string) => haystack.split(needle).length - 1;

afterEach(() => {
  act(() => renderer?.unmount());
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("matches the backend Chinese numbering and renders the exact date-grouped Markdown", () => {
  expect([1, 2, 9, 10, 11, 20, 21, 99, 100].map(chineseNumber))
    .toEqual(["一", "二", "九", "十", "十一", "二十", "二十一", "九十九", "100"]);

  const sharedFact = { fact_id: "shared", work: "跨天事实", status: "done",
    occurred_at_ms: Date.UTC(2026, 11, 4, 17, 0, 0), references: [reference("2026-12-03")] };
  const earlyFact = { fact_id: "early", work: "早事实", status: "done",
    occurred_at_ms: Date.UTC(2026, 11, 3, 16, 0, 0), references: [] };
  const value = detailedReport([
    project("a", "项目A", [
      { text: "项目A跨天", fact_ids: ["shared"], references: [reference("2026-12-04")] },
      { text: "项目A早", fact_ids: ["early"], references: [] },
      { text: "项目A无日期", fact_ids: [], references: [] },
    ], [sharedFact, earlyFact]),
    project("b", "项目B", [
      { text: "项目B同日", fact_ids: [], references: [reference("2026-12-05")] },
    ]),
    project("c", "项目C", [
      { text: "编辑项目被忽略的事项", fact_ids: [], references: [reference("2026-12-06")] },
    ], [], { edited: true, content_md: "人工编辑内容\n\n保留格式" }),
  ]);
  const output = renderReportByDate(value);
  expect(output).toBe([
    "# 工作日报 · 2026-12-04 ～ 2026-12-06",
    "",
    "## 2026-12-04",
    "",
    "### 一、项目A",
    "",
    "1. 项目A早",
    "",
    "## 2026-12-05",
    "",
    "### 一、项目A",
    "",
    "1. 项目A跨天",
    "",
    "### 二、项目B",
    "",
    "1. 项目B同日",
    "",
    "## 2026-12-06",
    "",
    "### 一、项目C",
    "",
    "人工编辑内容",
    "",
    "保留格式",
    "",
    "## 未注明日期",
    "",
    "### 一、项目A",
    "",
    "1. 项目A无日期",
    "",
  ].join("\n"));
  for (const item of ["项目A早", "项目A跨天", "项目A无日期", "项目B同日"]) {
    expect(occurrences(output, item)).toBe(1);
  }
  expect(occurrences(output, "编辑项目被忽略的事项")).toBe(0);
});

it("conserves every item once using max dates across references and facts, including local timezones", () => {
  const localFact = { fact_id: "local", work: "本地事实", status: "done",
    occurred_at_ms: localNoon(2026, 12, 5), references: [] };
  const laterFact = { fact_id: "later", work: "更晚事实", status: "done",
    occurred_at_ms: localNoon(2026, 12, 6), references: [] };
  const value = detailedReport([
    project("p", "本地项目", [
      { text: "事实覆盖较早引用", fact_ids: ["local"], references: [reference("2026-12-04")] },
      { text: "多引用取最大", fact_ids: [], references: [reference("2026-12-03"), reference("2026-12-04")] },
      { text: "事实更晚", fact_ids: ["later"], references: [reference("2026-12-04")] },
    ], [localFact, laterFact]),
  ], { timezone: "local" });
  const output = renderReportByDate(value);
  expect(output.indexOf("## 2026-12-04")).toBeLessThan(output.indexOf("## 2026-12-05"));
  expect(output.indexOf("## 2026-12-05")).toBeLessThan(output.indexOf("## 2026-12-06"));
  expect(output.indexOf("1. 多引用取最大")).toBeGreaterThan(output.indexOf("## 2026-12-04"));
  expect(output.indexOf("1. 多引用取最大")).toBeLessThan(output.indexOf("## 2026-12-05"));
  expect(output.indexOf("1. 事实覆盖较早引用")).toBeGreaterThan(output.indexOf("## 2026-12-05"));
  expect(output.indexOf("1. 事实覆盖较早引用")).toBeLessThan(output.indexOf("## 2026-12-06"));
  expect(output.indexOf("1. 事实更晚")).toBeGreaterThan(output.indexOf("## 2026-12-06"));
  for (const item of ["事实覆盖较早引用", "多引用取最大", "事实更晚"]) {
    expect(occurrences(output, item)).toBe(1);
  }
  expect(() => renderReportByDate({ ...value, timezone: "Invalid/Zone" })).not.toThrow();
  expect(() => renderReportByDate({ ...value, timezone: "" })).not.toThrow();
});

it("keeps edited content verbatim, falls back to date_to, and renders a title-only empty report", () => {
  const edited = detailedReport([
    project("p", "人工项目", [], [], { edited: true, content_md: "人工全文\n\n第二段" }),
  ], { timezone: "local" });
  expect(renderReportByDate(edited)).toBe(
    "# 工作日报 · 2026-12-04 ～ 2026-12-06\n\n## 2026-12-06\n\n### 一、人工项目\n\n人工全文\n\n第二段\n",
  );
  const singleDay = detailedReport([], { date_from: "2026-12-04", date_to: "2026-12-04" });
  expect(renderReportByDate(singleDay)).toBe("# 工作日报 · 2026-12-04\n");
});

it("prefers backend date content when clean and recomputes draft order and edited content when dirty", () => {
  const value = detailedReport([
    project("p1", "项目一", [
      { text: "一的事项", fact_ids: [], references: [reference("2026-12-04")] },
    ], [], { content_md: "旧稿" }),
    project("p2", "项目二", [
      { text: "二的事项", fact_ids: [], references: [reference("2026-12-04")] },
    ], [], { content_md: "原样" }),
  ], { content_by_date_md: "后端缓存的按日期稿" });
  const draft = { contents: { p1: "改稿", p2: "原样" }, order: ["p2", "p1"] };
  expect(resolveReportByDateContent(value, false, draft)).toBe("后端缓存的按日期稿");
  const recomputed = resolveReportByDateContent(value, true, draft);
  expect(recomputed).toContain("## 2026-12-04");
  expect(recomputed.indexOf("### 一、项目二")).toBeLessThan(recomputed.indexOf("### 二、项目一"));
  expect(recomputed).toContain("1. 二的事项");
  expect(recomputed).toContain("二、项目一\n\n改稿");
  expect(recomputed).not.toContain("旧稿");
  expect(recomputed).not.toContain("一的事项");
});

it("switches the default project view to read-only date view and operates on that active view", async () => {
  const backendDateMd = [
    "# 工作日报 · 2026-12-04 ～ 2026-12-06",
    "",
    "## 2026-12-05",
    "",
    "### 一、Series 1",
    "",
    "1. 后端按日期视图事项",
    "",
  ].join("\n");
  const value = detailedReport([
    { ...catalog[0], content_md: "项目正文", edited: false, priority: 90, items: [], facts: [] },
  ], { content_by_date_md: backendDateMd });
  const clipboard = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  const props = { report: value, busy: false, blocked: false, onUpdate: vi.fn(), onRewrite: vi.fn(),
    onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn() };
  await act(async () => { renderer = create(createElement(ReportEditor, props)); });

  expect(button("按项目").props["aria-pressed"]).toBe(true);
  expect(button("按日期").props["aria-pressed"]).toBe(false);
  expect(renderer.root.findByProps({ role: "group", "aria-label": "报告分析维度" })).toBeDefined();
  expect(text(renderer.root)).toContain("项目正文");
  expect(text(renderer.root)).not.toContain("后端按日期视图事项");
  expect(text(renderer.root)).not.toContain("按日期视图为只读");

  act(() => button("按日期").props.onClick());
  expect(button("按日期").props["aria-pressed"]).toBe(true);
  expect(button("按项目").props["aria-pressed"]).toBe(false);
  expect(text(renderer.root)).toContain("按日期视图为只读（日期 → 项目 → 编号列表）；切回“按项目”即可编辑、调序、重写或确认日快照。");
  expect(text(renderer.root)).toContain("后端按日期视图事项");
  expect(renderer.root.findAllByType("h2").map(text)).toContain("2026-12-05");
  expect(renderer.root.findAllByType("h3").map(text)).toContain("一、Series 1");
  expect(renderer.root.findAllByType("ol").length).toBeGreaterThan(0);
  expect(renderer.root.findAllByType("textarea")).toHaveLength(0);
  expect(button("重写这个项目")).toBeUndefined();
  expect(button("保存修改")).toBeUndefined();
  expect(button("确认并保存日快照")).toBeUndefined();

  await act(async () => { await button("复制 Markdown").props.onClick(); });
  expect(clipboard).toHaveBeenCalledWith(backendDateMd);
  expect(saveReport).not.toHaveBeenCalled();
  await act(async () => { await button("复制纯文本").props.onClick(); });
  expect(clipboard).toHaveBeenLastCalledWith(plainReport(backendDateMd));
  expect(saveReport).not.toHaveBeenCalled();
  await act(async () => { await button("导出 Markdown").props.onClick(); });
  expect(downloadReport).toHaveBeenCalledWith(backendDateMd, "DidWhat-2026-12-04-daily-by-date.md");
  expect(saveReport).not.toHaveBeenCalled();

  act(() => button("返回按项目").props.onClick());
  expect(button("按项目").props["aria-pressed"]).toBe(true);
  expect(text(renderer.root)).toContain("项目正文");
  expect(text(renderer.root)).not.toContain("按日期视图为只读");

  act(() => button("按日期").props.onClick());
  expect(button("按日期").props["aria-pressed"]).toBe(true);
  await act(async () => {
    renderer.update(createElement(ReportEditor, { ...props, report: { ...value, revision: 2 } }));
  });
  expect(button("按项目").props["aria-pressed"]).toBe(true);
  expect(button("按日期").props["aria-pressed"]).toBe(false);
  expect(text(renderer.root)).not.toContain("按日期视图为只读");
});

it("persists dirty edits before date-view copy and export and recomputes instead of using backend cache", async () => {
  const value = detailedReport([
    { ...catalog[0], content_md: "旧内容", edited: false, priority: 90, items: [], facts: [] },
  ], { content_by_date_md: "后端旧视图" });
  const clipboard = vi.fn().mockResolvedValue(undefined), update = vi.fn();
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  vi.mocked(saveReport).mockResolvedValue({ ...value, revision: 2 });
  await act(async () => {
    renderer = create(createElement(ReportEditor, { report: value, busy: false, blocked: false,
      onUpdate: update, onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn() }));
  });
  act(() => button("编辑 Markdown").props.onClick());
  act(() => renderer.root.findByType("textarea").props.onChange({ target: { value: "人工修改" } }));
  act(() => button("按日期").props.onClick());
  expect(text(renderer.root)).toContain("人工修改");
  expect(text(renderer.root)).not.toContain("后端旧视图");
  expect(renderer.root.findAllByType("h2").map(text)).toContain("2026-12-06");

  await act(async () => { await button("复制 Markdown").props.onClick(); });
  expect(saveReport).toHaveBeenCalledTimes(1);
  expect(saveReport).toHaveBeenCalledWith(expect.objectContaining({
    project_contents: { [catalog[0].project_id]: "人工修改" }, dirty: true,
  }));
  expect(clipboard).toHaveBeenCalledWith(expect.stringContaining("人工修改"));
  expect(update).toHaveBeenCalledWith(expect.objectContaining({ revision: 2 }));

  await act(async () => { await button("导出 Markdown").props.onClick(); });
  expect(saveReport).toHaveBeenCalledTimes(2);
  expect(downloadReport).toHaveBeenCalledWith(expect.stringContaining("人工修改"), "DidWhat-2026-12-04-daily-by-date.md");
});

it("uses reference timestamps for real-DB facts and items without occurred_at_ms", () => {
  const value = detailedReport([
    project("p", "时间戳项目", [
      { text: "事实引用时间戳", fact_ids: ["f1"], references: [] },
      { text: "条目引用时间戳", fact_ids: [], references: [sessionRef(Date.UTC(2026, 11, 22, 17, 0, 0))] },
    ], [{ fact_id: "f1", work: "无 occurred_at_ms", status: "done",
      references: [sessionRef(Date.UTC(2026, 11, 21, 17, 0, 0))] }]),
  ], { timezone: "Asia/Shanghai", date_from: "2026-12-21", date_to: "2026-12-23" });
  const output = renderReportByDate(value);
  const dec22 = output.slice(output.indexOf("## 2026-12-22"), output.indexOf("## 2026-12-23"));
  const dec23 = output.slice(output.indexOf("## 2026-12-23"));
  expect(dec22).toContain("1. 事实引用时间戳");
  expect(dec22).not.toContain("条目引用时间戳");
  expect(dec23).toContain("1. 条目引用时间戳");
  expect(output).not.toContain("## 2026-12-21");
});

it("selects the later date between reference.date and reference.timestamp_ms", () => {
  const value = detailedReport([
    project("p", "双日期项目", [
      { text: "时间戳晚于日期", fact_ids: [], references: [sessionRef(Date.UTC(2026, 11, 5, 2, 0, 0), "2026-12-04")] },
      { text: "日期晚于时间戳", fact_ids: [], references: [sessionRef(Date.UTC(2026, 11, 4, 2, 0, 0), "2026-12-06")] },
    ]),
  ], { timezone: "UTC", date_from: "2026-12-04", date_to: "2026-12-06" });
  const output = renderReportByDate(value);
  const dec05 = output.slice(output.indexOf("## 2026-12-05"), output.indexOf("## 2026-12-06"));
  const dec06 = output.slice(output.indexOf("## 2026-12-06"));
  expect(dec05).toContain("1. 时间戳晚于日期");
  expect(dec05).not.toContain("日期晚于时间戳");
  expect(dec06).toContain("1. 日期晚于时间戳");
  expect(output).not.toContain("## 2026-12-04");
});

it("treats timestamp_ms zero as undated for facts and references", () => {
  const value = detailedReport([
    project("p", "零时间戳项目", [
      { text: "事实零时间戳", fact_ids: ["zero"], references: [] },
      { text: "引用零时间戳", fact_ids: [], references: [sessionRef(0)] },
    ], [{ fact_id: "zero", work: "零", status: "done", occurred_at_ms: 0, references: [] }]),
  ], { timezone: "UTC" });
  const output = renderReportByDate(value);
  const undated = output.slice(output.indexOf("## 未注明日期"));
  expect(undated).toContain("1. 事实零时间戳");
  expect(undated).toContain("2. 引用零时间戳");
  expect(output).not.toContain("1970");
});

it("uses project references for edited projects and skips whitespace-only unedited projects", () => {
  const value = detailedReport([
    project("edited", "人工项目", [], [], { edited: true, content_md: "", references: [reference("2026-12-05")] }),
    project("skip", "空项目", [], [], { edited: false, content_md: " \n\t " }),
  ], { timezone: "UTC" });
  const output = renderReportByDate(value);
  expect(output).toBe("# 工作日报 · 2026-12-04 ～ 2026-12-06\n\n## 2026-12-05\n\n### 一、人工项目\n");
  expect(output.endsWith("### 一、人工项目\n")).toBe(true);
  expect(output).not.toContain("\n\n\n");
  expect(output).not.toContain("空项目");
});

it("keeps both duplicate project entries and items in the same date bucket", () => {
  const value = detailedReport([
    project("dup", "重复甲", [{ text: "甲事项", fact_ids: [], references: [reference("2026-12-04")] }]),
    project("dup", "重复乙", [{ text: "乙事项", fact_ids: [], references: [reference("2026-12-04")] }]),
  ], { timezone: "UTC" });
  const output = renderReportByDate(value);
  expect(output).toContain("### 一、重复甲\n\n1. 甲事项");
  expect(output).toContain("### 二、重复乙\n\n1. 乙事项");
  expect(occurrences(output, "甲事项")).toBe(1);
  expect(occurrences(output, "乙事项")).toBe(1);
});

it("shows and operates on simplified date content without saving", async () => {
  const dateTierMd = "简化按日期正文";
  const value = detailedReport([
    { ...catalog[0], content_md: "项目正文", edited: false, priority: 90, items: [], facts: [] },
  ], { content_md: "详细正文", content_by_date_md: "详细按日期", simplifications: { levels: [tier("精简正文", dateTierMd)] } });
  const clipboard = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  await act(async () => {
    renderer = create(createElement(ReportEditor, { report: value, busy: false, blocked: false,
      onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn() }));
  });
  act(() => button("精简").props.onClick());
  expect(button("阅读")).toBeUndefined();
  expect(button("编辑 Markdown")).toBeUndefined();
  expect(renderer.root.findAllByProps({ role: "group", "aria-label": "视图模式" })).toHaveLength(0);
  expect(renderer.root.findByProps({ role: "group", "aria-label": "报告分析维度" })).toBeDefined();
  act(() => button("按日期").props.onClick());
  expect(text(renderer.root)).toContain(dateTierMd);
  expect(text(renderer.root)).not.toContain("精简正文");
  expect(text(renderer.root)).toContain("简化版按日期视图为只读，切回“详细版”或“按项目”可编辑原文。");
  await act(async () => { await button("复制 Markdown").props.onClick(); });
  expect(clipboard).toHaveBeenCalledWith(dateTierMd);
  await act(async () => { await button("导出 Markdown").props.onClick(); });
  expect(downloadReport).toHaveBeenCalledWith(dateTierMd, "DidWhat-2026-12-04-daily-精简-by-date.md");
  expect(saveReport).not.toHaveBeenCalled();
});

it("falls back to simplified project content when date content is absent", async () => {
  const fallbackMd = "精简项目正文";
  const value = detailedReport([
    { ...catalog[0], content_md: "项目正文", edited: false, priority: 90, items: [], facts: [] },
  ], { content_md: "详细正文", simplifications: { levels: [tier(fallbackMd)] } });
  const clipboard = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  await act(async () => {
    renderer = create(createElement(ReportEditor, { report: value, busy: false, blocked: false,
      onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn() }));
  });
  act(() => button("精简").props.onClick());
  act(() => button("按日期").props.onClick());
  expect(text(renderer.root)).toContain(fallbackMd);
  expect(text(renderer.root)).toContain("当前简化版暂未提供按日期视图，已按项目展示。");
  await act(async () => { await button("复制 Markdown").props.onClick(); });
  expect(clipboard).toHaveBeenCalledWith(fallbackMd);
  await act(async () => { await button("导出 Markdown").props.onClick(); });
  expect(downloadReport).toHaveBeenCalledWith(fallbackMd, "DidWhat-2026-12-04-daily-精简.md");
  expect(saveReport).not.toHaveBeenCalled();
});

it("groups read/edit toggles and disables them only in date view", async () => {
  const value = detailedReport([
    { ...catalog[0], content_md: "项目正文", edited: false, priority: 90, items: [], facts: [] },
  ], { content_by_date_md: "按日期正文" });
  await act(async () => {
    renderer = create(createElement(ReportEditor, { report: value, busy: false, blocked: false,
      onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn() }));
  });
  expect(renderer.root.findByProps({ role: "group", "aria-label": "视图模式" })).toBeDefined();
  expect(button("阅读").props["aria-pressed"]).toBe(true);
  expect(button("编辑 Markdown").props["aria-pressed"]).toBe(false);
  expect(button("阅读").props.disabled).toBe(false);
  expect(button("编辑 Markdown").props.disabled).toBe(false);
  act(() => button("按日期").props.onClick());
  expect(button("阅读").props.disabled).toBe(true);
  expect(button("编辑 Markdown").props.disabled).toBe(true);
  expect(button("阅读").props.title).toBeTruthy();
  expect(button("编辑 Markdown").props.title).toBeTruthy();
  act(() => button("按项目").props.onClick());
  expect(button("阅读").props.disabled).toBe(false);
  expect(button("编辑 Markdown").props.disabled).toBe(false);
  expect(button("阅读").props.title).toBeUndefined();
});
