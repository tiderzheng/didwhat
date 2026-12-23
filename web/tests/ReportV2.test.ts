import { createElement } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReportPartialResults } from "../src/components/ReportPartialResults";
import { ReportResumePanel } from "../src/components/ReportResumePanel";
import { ReportComposeOptions } from "../src/components/ReportComposeOptions";
import { ReportPreparationPanel } from "../src/components/ReportPreparationPanel";
import { ReportPreprocessingSettings, preprocessingDefaults } from "../src/components/ReportPreprocessingSettings";
import { fetchPartialReport, fetchReportJobProjects, fetchReportJob, preprocessReport, generateReport, retryReportJob, fetchReport, fetchPreprocessingStatus, previewReportResume } from "../src/reportApi";
import type { ReportProjectResult, ReportResumePreview, ReportType } from "../src/reportTypes";
import { job, report, settings } from "./reportFixtures";

vi.mock("../src/reportApi", () => ({ fetchPartialReport: vi.fn(), fetchReportJobProjects: vi.fn(), fetchReportJob: vi.fn(),
  preprocessReport: vi.fn(), generateReport: vi.fn(), retryReportJob: vi.fn(), fetchReport: vi.fn(), cancelReportJob: vi.fn(), pauseReportJob: vi.fn(), previewReportResume: vi.fn(), fetchPreprocessingStatus: vi.fn(), fetchReportProjects: vi.fn() }));
let renderer: ReactTestRenderer;
const text = (node: ReactTestInstance): string => node.children.map((c) => typeof c === "string" ? c : text(c)).join("");
const button = (label: string) => renderer.root.findAllByType("button").find((node) => text(node) === label)!;
const preview: ReportResumePreview = { selection: report().request, job_id: "stopped", chain_id: "chain", can_resume: true,
  active_project_days: 8, dated_message_count: 8, estimated_calls: [1, 5], max_calls: 20, allow_outbound: true, history_calls: 15,
  destination_confirmation_required: false, input_revision: [], destinations: { extraction: { protocol: "openai", base_url: "https://synthetic.invalid", model: "extract" }, writing: { protocol: "openai", base_url: "https://synthetic.invalid", model: "write" } },
  projects: Array.from({ length: 8 }, (_, i) => ({ project_id: `p${i}`, project_name: `P${i}`, active_days: 1, draft_ready: i < 7, fact_units_ready: 1, fact_units_missing: 0, can_reuse_completed: i < 7, estimated_calls: [0, 1] })) };
beforeEach(() => { vi.resetAllMocks(); });
afterEach(() => { act(() => renderer?.unmount()); vi.unstubAllGlobals(); vi.useRealTimers(); });

it("keeps seven readable projects and an explicit missing project when copy fails", async () => {
  const results: ReportProjectResult[] = Array.from({ length: 8 }, (_, i) => ({ project_id: `p${i}`, project_name: `P${i}`, state: i < 7 ? "written" : "failed",
    error: i < 7 ? null : { code: "call_budget", message: "Budget" }, project: i < 7 ? { ...report().projects[0], project_id: `p${i}`, project_name: `P${i}`, content_md: `P${i} saved` } : null }));
  vi.mocked(fetchReportJobProjects).mockResolvedValue({ projects: results });
  vi.mocked(fetchPartialReport).mockResolvedValue({ job_id: "stopped", partial: true, can_confirm: false, content_md: "# 部分报告\n\nP0 saved\nP7 缺失", missing_projects: [{ project_id: "p7", project_name: "P7", error: null }] });
  vi.stubGlobal("navigator", { clipboard: { writeText: vi.fn().mockRejectedValue(new Error("Clipboard denied")) } });
  const retry = vi.fn();
  await act(async () => { renderer = create(createElement(ReportPartialResults, { job: { ...job("failed"), can_resume: true, progress: { project_total: 8, project_current: 8 } }, onRetryProjects: retry })); });
  expect(text(renderer.root)).toContain("已成稿 7 / 8");
  await act(async () => { await button("复制部分报告").props.onClick(); });
  expect(text(renderer.root)).toContain("手动复制");
  expect(renderer.root.findByProps({ "aria-label": "部分报告 Markdown" }).props.value).toContain("P0 saved");
  act(() => renderer.root.findByProps({ "aria-label": "重试项目 P7" }).props.onChange({ target: { checked: true } }));
  act(() => button("仅重试勾选的缺失项目").props.onClick());
  expect(retry).toHaveBeenCalledWith(["p7"]);
  expect(generateReport).not.toHaveBeenCalled(); expect(retryReportJob).not.toHaveBeenCalled();
});

it("shows historical cost and requires explicit authorization for a new destination", async () => {
  const resume = vi.fn();
  await act(async () => { renderer = create(createElement(ReportResumePanel, { preview: { ...preview, destination_confirmation_required: true }, pending: false, onContinue: resume, onClose: vi.fn() })); });
  expect(text(renderer.root)).toContain("此前已发送 15 次");
  expect(text(renderer.root)).toContain("本次新任务上限 20 次");
  expect(button("确认继续，只补缺失").props.disabled).toBe(true);
  act(() => renderer.root.findByType("input").props.onChange({ target: { checked: true } }));
  act(() => button("确认继续，只补缺失").props.onClick());
  expect(resume).toHaveBeenCalledWith({ approve_destination_change: true, expected_destinations: preview.destinations });
});

it("confirms only the writing destination for a rewrite and binds the displayed destination", async () => {
  const resume = vi.fn();
  const destinations = { writing: { protocol: "openai", base_url: "https://rewrite-only.invalid", model: "write" } };
  await act(async () => { renderer = create(createElement(ReportResumePanel, { preview: { ...preview, destinations, destination_confirmation_required: true }, pending: false, onContinue: resume, onClose: vi.fn() })); });
  expect(text(renderer.root)).toContain("https://rewrite-only.invalid");
  expect(text(renderer.root)).not.toContain("提取：");
  expect(button("确认继续，只补缺失").props.disabled).toBe(true);
  act(() => renderer.root.findByType("input").props.onChange({ target: { checked: true } }));
  act(() => button("确认继续，只补缺失").props.onClick());
  expect(resume).toHaveBeenCalledWith({ approve_destination_change: true, expected_destinations: destinations });
});

it("makes uncertain paid attempts visible before resuming", async () => {
  await act(async () => { renderer = create(createElement(ReportResumePanel, { preview: { ...preview, uncertain_calls: 1 }, pending: false, onContinue: vi.fn(), onClose: vi.fn() })); });
  expect(text(renderer.root)).toContain("1 次发送后结果未确认，可能已计费");
});

it("explains scoped snapshot reconfirmation without treating it as a destination approval", async () => {
  const resume = vi.fn();
  const scoped = { ...preview, projects: preview.projects.map((p) => ({ ...p, requires_snapshot_confirmation: p.project_id === "p7" })) };
  await act(async () => { renderer = create(createElement(ReportResumePanel, { preview: scoped, projectIds: ["p7"], pending: false, onContinue: resume, onClose: vi.fn() })); });
  expect(text(renderer.root)).toContain("P7 的人工快照含已退出本次范围的材料");
  expect(text(renderer.root)).toContain("生成并确认相关当日日报，再继续");
  expect(text(renderer.root)).toContain("历史改稿保留，不发送");
  expect(renderer.root.findAllByType("input")).toHaveLength(0);
  expect(resume).not.toHaveBeenCalled();
});

it("withdraws checkbox approval when another destination preview arrives", async () => {
  const props = { preview: { ...preview, destination_confirmation_required: true }, pending: false, onContinue: vi.fn(), onClose: vi.fn() };
  await act(async () => { renderer = create(createElement(ReportResumePanel, props)); });
  act(() => renderer.root.findByType("input").props.onChange({ target: { checked: true } }));
  expect(button("确认继续，只补缺失").props.disabled).toBe(false);
  act(() => renderer.update(createElement(ReportResumePanel, { ...props, preview: { ...props.preview,
    destinations: { writing: { protocol: "openai", base_url: "https://second-change.invalid", model: "write" } } } })));
  expect(button("确认继续，只补缺失").props.disabled).toBe(true);
  expect(renderer.root.findByType("input").props.checked).toBe(false);
  expect(props.onContinue).not.toHaveBeenCalled();
});

it("opens the completed continuation instead of generating another report", async () => {
  const continueExisting = vi.fn();
  await act(async () => { renderer = create(createElement(ReportResumePanel, { preview: { ...preview, completed_job_id: "finished", completed_report_id: "saved", can_resume: false }, pending: false, onContinue: continueExisting, onClose: vi.fn() })); });
  expect(text(renderer.root)).toContain("不新增模型调用或重复保存报告");
  act(() => button("打开完整草稿").props.onClick());
  expect(continueExisting).toHaveBeenCalledWith({});
  expect(generateReport).not.toHaveBeenCalled();
});

it("resumes a stopped background preparation only after a cost preview and confirmation", async () => {
  const stopped = { ...job("cancelled"), job_id: "stopped", kind: "preprocess" as const, can_resume: true };
  vi.mocked(fetchPreprocessingStatus).mockResolvedValue({ daily_calls: 8, daily_max_calls: 20, jobs: [stopped] });
  vi.mocked(previewReportResume).mockResolvedValue(preview);
  vi.mocked(retryReportJob).mockResolvedValue({ ...stopped, state: "queued" });
  await act(async () => { renderer = create(createElement(ReportPreprocessingSettings, { value: preprocessingDefaults, disabled: false, onChange: vi.fn() })); });
  await act(async () => { await button("查看后台队列与用量").props.onClick(); });
  expect(retryReportJob).not.toHaveBeenCalled();
  await act(async () => { await button("继续准备缺口").props.onClick(); });
  expect(text(renderer.root)).toContain("此前已发送 15 次");
  expect(retryReportJob).not.toHaveBeenCalled();
  await act(async () => { await button("确认继续，只补缺失").props.onClick(); });
  expect(retryReportJob).toHaveBeenCalledWith("stopped", { approve_destination_change: false, expected_destinations: preview.destinations });
  expect(generateReport).not.toHaveBeenCalled();
});

it.each(["monthly", "quarterly", "yearly"] as ReportType[])("selects %s without silently expanding custom dates", async (kind) => {
  const change = vi.fn();
  await act(async () => { renderer = create(createElement(ReportComposeOptions, { dateFrom: "2026-12-01", dateTo: "2026-12-07", timezone: "UTC", reportType: "weekly", style: "balanced", settings,
    configError: null, onSettings: vi.fn(), onType: change, onStyle: vi.fn(), onTimezone: vi.fn() })); });
  act(() => renderer.root.findByProps({ "aria-label": "汇报类型" }).props.onChange({ target: { value: kind } }));
  expect(change).toHaveBeenCalledWith(kind); expect(text(renderer.root)).toContain("2026-12-01 ～ 2026-12-07");
});

it("prepares materials without fetching a report or publishing a snapshot", async () => {
  vi.useFakeTimers();
  const ready = vi.fn();
  vi.mocked(preprocessReport).mockResolvedValue({ ...job("queued"), kind: "preprocess" });
  vi.mocked(fetchReportJob).mockResolvedValue({ ...job("succeeded"), kind: "preprocess", report_id: null, progress: { project_total: 8, project_current: 8, calls: 8 } });
  await act(async () => { renderer = create(createElement(ReportPreparationPanel, { selection: report().request, disabled: false, onReady: ready })); });
  await act(async () => { await button("准备本期素材").props.onClick(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(150); });
  expect(ready).toHaveBeenCalledTimes(1); expect(text(renderer.root)).toContain("素材已就绪");
  expect(fetchReport).not.toHaveBeenCalled(); expect(generateReport).not.toHaveBeenCalled();
});
