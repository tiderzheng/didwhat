import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReportBacklogView } from "../src/components/ReportBacklogView";
import { ApiError } from "../src/api";
import {
  applyBacklogPlan,
  batchUpdateBacklog,
  composeBacklogMarkdown,
  createBacklogItem,
  deleteBacklogItems,
  fetchBacklog,
  planBacklogSpread,
  updateBacklogItem,
} from "../src/reportApi";

vi.mock("../src/reportApi", () => ({
  fetchBacklog: vi.fn(),
  createBacklogItem: vi.fn(),
  updateBacklogItem: vi.fn(),
  batchUpdateBacklog: vi.fn(),
  deleteBacklogItems: vi.fn(),
  composeBacklogMarkdown: vi.fn(),
  planBacklogSpread: vi.fn(),
  applyBacklogPlan: vi.fn(),
}));

const sampleList = {
  items: [
    {
      item_id: "item-1",
      project_id: "proj-a",
      project_name: "Acme Platform",
      text: "完成采集代理池热重载改造。",
      work_status: "completed",
      source_date: "2026-12-07",
      source_report_id: "rep-1",
      reported: false,
      reported_date: null,
      planned_date: null,
      plan_rationale: null,
      tags: [],
      references: [],
      created_at_ms: 1700000000000,
      updated_at_ms: 1700000000000,
    },
    {
      item_id: "item-2",
      project_id: "proj-b",
      project_name: "DidWhat",
      text: "实现日报素材库与 AI 均摊规划。",
      work_status: "completed",
      source_date: "2026-12-07",
      source_report_id: "rep-1",
      reported: false,
      reported_date: null,
      planned_date: null,
      plan_rationale: null,
      tags: [],
      references: [],
      created_at_ms: 1700000000001,
      updated_at_ms: 1700000000001,
    },
  ],
  counts: { total: 2, pending: 2, reported: 0 },
  projects: ["DidWhat", "Acme Platform"],
  planned_dates: [],
  latest_plan: null,
};

const samplePlan = {
  plan_id: "plan-1",
  target_dates: ["2026-12-08", "2026-12-09"],
  item_ids: ["item-1", "item-2"],
  applied: false,
  created_at_ms: 1700000001000,
  model: "glm-flash",
  requested_model: "glm-flash",
  provider_id: "acme-relay",
  daily_plan: [
    {
      date: "2026-12-08",
      focus: "核心采集改造",
      assignments: [{ item_id: "item-1", project_name: "Acme Platform", text: "完成采集代理池热重载改造。", work_status: "completed", reason: "优先交付生产高优任务" }],
      content_md: "# 工作日报 · 2026-12-08\n\n## 一、Acme Platform\n\n1. 完成采集代理池热重载改造。\n",
    },
    {
      date: "2026-12-09",
      focus: "汇报工具链建设",
      assignments: [{ item_id: "item-2", project_name: "DidWhat", text: "实现日报素材库与 AI 均摊规划。", work_status: "completed", reason: "错峰汇报工具侧产出" }],
      content_md: "# 工作日报 · 2026-12-09\n\n## 一、DidWhat\n\n1. 实现日报素材库与 AI 均摊规划。\n",
    },
  ],
  weekly_recommendation: {
    headline: "双线完成生产稳定性改造与汇报工具链升级",
    strategy_summary: "先突出生产高优交付，再补充提效工具成果。",
    themes: [{ title: "采集稳定性升级", project_names: ["Acme Platform"], item_ids: ["item-1"], angle: "强调无感热重载的复杂度" }],
    highlights: ["零停机完成代理池热重载"],
    risks_and_next: ["下周持续观察代理节点成功率"],
  },
};

function textOf(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (node && typeof node === "object" && "children" in node) {
    return textOf((node as { children?: unknown }).children);
  }
  return "";
}

function findButton(renderer: ReactTestRenderer, label: string) {
  return renderer.root.findAllByType("button").find((b) => textOf(b.children).includes(label));
}

let renderer: ReactTestRenderer | null = null;

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchBacklog).mockResolvedValue(sampleList);
  vi.mocked(planBacklogSpread).mockResolvedValue(samplePlan);
  vi.mocked(applyBacklogPlan).mockResolvedValue({ ok: true, plan_id: "plan-1", applied_items: 2 });
  vi.mocked(updateBacklogItem).mockResolvedValue({ ...sampleList.items[0], reported: true, reported_date: "2026-12-08" });
  vi.mocked(batchUpdateBacklog).mockResolvedValue({ updated_count: 1 });
  vi.mocked(deleteBacklogItems).mockResolvedValue({ deleted_count: 1 });
  vi.mocked(createBacklogItem).mockResolvedValue(sampleList.items[0]);
  vi.mocked(composeBacklogMarkdown).mockResolvedValue({ content_md: "# 工作日报", item_ids: ["item-1"], item_count: 1, marked_reported: 0, report_date: "2026-12-08" });
});

afterEach(async () => {
  vi.unstubAllGlobals();
  if (renderer) {
    await act(async () => { renderer?.unmount(); });
    renderer = null;
  }
});

it("renders backlog items, runs AI scientific spread planner, switches to weekly advice, and applies plan", async () => {
  await act(async () => {
    renderer = create(createElement(ReportBacklogView));
  });
  const allText = () => textOf(renderer!.toJSON());
  expect(allText()).toContain("完成采集代理池热重载改造。");
  expect(allText()).toContain("实现日报素材库与 AI 均摊规划。");

  // Open AI spread planner & call AI
  await act(async () => {
    findButton(renderer!, "AI 科学均摊与周报建议")!.props.onClick();
  });
  await act(async () => {
    await findButton(renderer!, "调用 AI 生成方案")!.props.onClick();
  });

  expect(planBacklogSpread).toHaveBeenCalledTimes(1);
  expect(allText()).toContain("核心采集改造");
  expect(allText()).toContain("优先交付生产高优任务");

  // Switch to weekly recommendation tab
  await act(async () => {
    findButton(renderer!, "本周周报汇报建议")!.props.onClick();
  });
  expect(allText()).toContain("双线完成生产稳定性改造与汇报工具链升级");
  expect(allText()).toContain("零停机完成代理池热重载");

  // Apply plan to backlog items
  await act(async () => {
    await findButton(renderer!, "一键应用计划日期到素材库")!.props.onClick();
  });
  expect(applyBacklogPlan).toHaveBeenCalledWith("plan-1");
});

// Append to a copy of web/tests/ReportBacklog.test.ts in web/tests/ for this review.
it("R06: clipboard failure must leave material pending and show the fallback", async () => {
  const writeText = vi.fn().mockRejectedValue(new Error("Clipboard unavailable"));
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  try {
    await act(async () => { renderer = create(createElement(ReportBacklogView)); });
    await act(async () => { findButton(renderer!, "全选当前")!.props.onClick(); });
    await act(async () => { findButton(renderer!, "拼成今日日报并复制")!.props.onClick(); });
    const message = textOf(renderer!.toJSON());
    console.log("R06", { request: vi.mocked(composeBacklogMarkdown).mock.calls[0][0],
      copiedNotice: message.includes("已复制"), fallback: message.includes("手动复制") });
    expect(writeText).toHaveBeenCalledTimes(1);
    expect(vi.mocked(composeBacklogMarkdown).mock.calls[0][0].mark_reported).not.toBe(true);
    expect(batchUpdateBacklog).not.toHaveBeenCalled();
    expect(message).not.toContain("已复制");
    expect(message).toContain("手动复制");
  } finally {
    vi.unstubAllGlobals();
  }
});

it("R13: stale search results must not replace the newest response", async () => {
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  let finishOld!: (data: typeof sampleList) => void;
  const old = new Promise<typeof sampleList>((resolve) => { finishOld = resolve; });
  vi.mocked(fetchBacklog).mockReturnValueOnce(old)
    .mockResolvedValueOnce({ ...sampleList, items: [sampleList.items[1]] });
  const search = () => renderer!.root.findByProps({ placeholder: "搜索任务关键词…" });
  await act(async () => { search().props.onChange({ target: { value: "采集" } }); });
  await act(async () => { search().props.onChange({ target: { value: "均摊" } }); });
  await act(async () => { finishOld({ ...sampleList, items: [sampleList.items[0]] }); });
  expect(search().props.value).toBe("均摊");
  expect(textOf(renderer!.toJSON())).toContain(sampleList.items[1].text);
  expect(textOf(renderer!.toJSON())).not.toContain(sampleList.items[0].text);
});

it("marks only the composed IDs after a successful clipboard write", async () => {
  const writeText = vi.fn(async () => { expect(batchUpdateBacklog).not.toHaveBeenCalled(); });
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  await act(async () => { findButton(renderer!, "全选当前")!.props.onClick(); });
  await act(async () => { await findButton(renderer!, "拼成今日日报并复制")!.props.onClick(); });
  expect(writeText).toHaveBeenCalledWith("# 工作日报");
  expect(composeBacklogMarkdown).toHaveBeenCalledWith(expect.objectContaining({ mark_reported: false }));
  expect(batchUpdateBacklog).toHaveBeenCalledWith({ item_ids: ["item-1"], reported: true, reported_date: "2026-12-08" });
  expect(textOf(renderer!.toJSON())).toContain("并将这 1 条标为已写入日报");
});

it("keeps the explicit copy-without-marking option", async () => {
  vi.stubGlobal("navigator", { clipboard: { writeText: vi.fn().mockResolvedValue(undefined) } });
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  const automatic = renderer!.root.findAllByType("input").find((i) => i.props.type === "checkbox" && i.props.checked);
  await act(async () => { automatic!.props.onChange({ target: { checked: false } }); });
  await act(async () => { findButton(renderer!, "全选当前")!.props.onClick(); });
  await act(async () => { await findButton(renderer!, "拼成今日日报并复制")!.props.onClick(); });
  expect(batchUpdateBacklog).not.toHaveBeenCalled();
  expect(textOf(renderer!.toJSON())).toContain("已复制");
});

it("retries failed clipboard writes from the full manual-copy preview and marks once", async () => {
  const writeText = vi.fn().mockRejectedValueOnce(new Error("Unavailable")).mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  await act(async () => { findButton(renderer!, "全选当前")!.props.onClick(); });
  await act(async () => { await findButton(renderer!, "拼成今日日报并复制")!.props.onClick(); });
  expect(batchUpdateBacklog).not.toHaveBeenCalled();
  expect(renderer!.root.findByProps({ "aria-label": "日报 Markdown 手动复制" }).props.value).toBe("# 工作日报");
  await act(async () => { await findButton(renderer!, "再次复制")!.props.onClick(); });
  await act(async () => { await findButton(renderer!, "再次复制")!.props.onClick(); });
  expect(writeText).toHaveBeenCalledTimes(3);
  expect(batchUpdateBacklog).toHaveBeenCalledTimes(1);
});

it("separates mark failure from copy success and retries marking without another copy", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  vi.mocked(batchUpdateBacklog).mockRejectedValueOnce(new Error("mark failed"));
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  await act(async () => { findButton(renderer!, "全选当前")!.props.onClick(); });
  await act(async () => { await findButton(renderer!, "拼成今日日报并复制")!.props.onClick(); });
  expect(textOf(renderer!.toJSON())).toContain("日报已复制，素材打标失败");
  expect(textOf(renderer!.toJSON())).not.toContain("并将这 1 条");
  await act(async () => { await findButton(renderer!, "重试打标")!.props.onClick(); });
  expect(writeText).toHaveBeenCalledTimes(1);
  expect(batchUpdateBacklog).toHaveBeenCalledTimes(2);
  expect(findButton(renderer!, "重试打标")).toBeUndefined();
});

it("ignores a stale rejection after the newest list and selection are ready", async () => {
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  let rejectOld!: (error: Error) => void;
  vi.mocked(fetchBacklog).mockReturnValueOnce(new Promise((_, reject) => { rejectOld = reject; }))
    .mockResolvedValueOnce({ ...sampleList, items: [sampleList.items[1]] });
  const search = () => renderer!.root.findByProps({ placeholder: "搜索任务关键词…" });
  await act(async () => { search().props.onChange({ target: { value: "old" } }); });
  await act(async () => { search().props.onChange({ target: { value: "new" } }); });
  await act(async () => { findButton(renderer!, "全选当前")!.props.onClick(); });
  await act(async () => { rejectOld(new Error("STALE_ERROR")); });
  expect(textOf(renderer!.toJSON())).not.toContain("STALE_ERROR");
  expect(textOf(renderer!.toJSON())).toContain(sampleList.items[1].text);
  expect(findButton(renderer!, "拼成今日日报并复制")!.props.disabled).toBe(false);
});

it("keeps the newest error and disables bulk actions when an older success arrives", async () => {
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  let finishOld!: (data: typeof sampleList) => void;
  vi.mocked(fetchBacklog).mockReturnValueOnce(new Promise((resolve) => { finishOld = resolve; }))
    .mockRejectedValueOnce(new Error("NEWEST_ERROR"));
  const search = () => renderer!.root.findByProps({ placeholder: "搜索任务关键词…" });
  await act(async () => { search().props.onChange({ target: { value: "old" } }); });
  await act(async () => { search().props.onChange({ target: { value: "new" } }); });
  await act(async () => { finishOld({ ...sampleList, items: [sampleList.items[0]] }); });
  expect(textOf(renderer!.toJSON())).toContain("NEWEST_ERROR");
  expect(textOf(renderer!.toJSON())).toContain(sampleList.items[1].text);
  expect(findButton(renderer!, "全选当前")!.props.disabled).toBe(true);
});

it("does not allow stale bulk selection or default-all planning while filtering", async () => {
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  await act(async () => { findButton(renderer!, "全选当前")!.props.onClick(); });
  let finish!: (data: typeof sampleList) => void;
  vi.mocked(fetchBacklog).mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  await act(async () => { renderer!.root.findByProps({ placeholder: "搜索任务关键词…" }).props.onChange({ target: { value: "pending" } }); });
  expect(findButton(renderer!, "全选当前")!.props.disabled).toBe(true);
  expect(findButton(renderer!, "拼成今日日报并复制")!.props.disabled).toBe(true);
  await act(async () => { await findButton(renderer!, "拼成今日日报并复制")!.props.onClick(); });
  await act(async () => { findButton(renderer!, "AI 科学均摊与周报建议")!.props.onClick(); });
  expect(findButton(renderer!, "调用 AI 生成方案")!.props.disabled).toBe(true);
  await act(async () => { await findButton(renderer!, "调用 AI 生成方案")!.props.onClick(); });
  expect(composeBacklogMarkdown).not.toHaveBeenCalled();
  expect(planBacklogSpread).not.toHaveBeenCalled();
  await act(async () => { finish({ ...sampleList, items: [sampleList.items[1]] }); });
  expect(findButton(renderer!, "拼成今日日报并复制")!.props.disabled).toBe(false);
});

it("shows changed and deleted materials when a plan conflicts and permits replanning", async () => {
  vi.mocked(applyBacklogPlan).mockRejectedValueOnce(new ApiError(409, "plan conflict", { code: "plan_conflict", conflicts: [
    { item_id: "item-1", reason: "changed" }, { item_id: "item-2", reason: "deleted" },
  ] }));
  await act(async () => { renderer = create(createElement(ReportBacklogView)); });
  await act(async () => { findButton(renderer!, "AI 科学均摊与周报建议")!.props.onClick(); });
  await act(async () => { await findButton(renderer!, "调用 AI 生成方案")!.props.onClick(); });
  await act(async () => { await findButton(renderer!, "一键应用计划日期到素材库")!.props.onClick(); });
  expect(textOf(renderer!.toJSON())).toContain("规划已过期");
  expect(textOf(renderer!.toJSON())).toContain("已修改");
  expect(textOf(renderer!.toJSON())).toContain("已删除");
  expect(findButton(renderer!, "一键应用计划日期到素材库")!.props.disabled).toBe(true);
  await act(async () => { await findButton(renderer!, "调用 AI 生成方案")!.props.onClick(); });
  expect(textOf(renderer!.toJSON())).not.toContain("规划已过期");
  expect(findButton(renderer!, "一键应用计划日期到素材库")!.props.disabled).toBe(false);
});

