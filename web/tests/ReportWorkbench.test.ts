import { createElement } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReportWorkbench } from "../src/components/ReportWorkbench";
import { ReportEvidenceIssues } from "../src/components/ReportEvidenceIssues";
import { ReportEditor } from "../src/components/ReportEditor";
import { ReportJobStatus } from "../src/components/ReportJobStatus";
import { fetchReportEvidence } from "../src/api";
import { fetchAllSnapshots, fetchReport, fetchReportJob, fetchReportJobs, fetchReportProjects, fetchReportSettings, fetchReports, generateReport, retryReportJob, saveReport, simplifyReport } from "../src/reportApi";
import { catalog, deferred, evidence, job, period, projects, report, settings, snapshots } from "./reportFixtures";
import type { ReportEvidence } from "../src/types";

vi.mock("../src/api", () => ({ fetchReportEvidence: vi.fn() }));
vi.mock("../src/reportApi", () => ({
  fetchAllSnapshots: vi.fn(), fetchReportJobs: vi.fn(), fetchReportProjects: vi.fn(), fetchReportSettings: vi.fn(), fetchReports: vi.fn(),
  generateReport: vi.fn(), rewriteReport: vi.fn(), simplifyReport: vi.fn(), saveReport: vi.fn(), fetchReport: vi.fn(), fetchReportJob: vi.fn(),
  cancelReportJob: vi.fn(), retryReportJob: vi.fn(), fetchSnapshot: vi.fn(), confirmSnapshots: vi.fn(),
}));
let renderer: ReactTestRenderer;
function text(node: ReactTestInstance): string { return node.children.map((child) => typeof child === "string" ? child : text(child)).join(""); }
const button = (label: string) => renderer.root.findAllByType("button").find((node) => text(node) === label)!;
const mount = async () => { await act(async () => { renderer = create(createElement(ReportWorkbench, {
  data: projects, busy: false, active: true, source: "", search: "", onSettings: vi.fn(), onOpen: vi.fn(),
})); }); };

beforeEach(() => {
  vi.resetAllMocks(); vi.useFakeTimers();
  vi.mocked(fetchReportEvidence).mockResolvedValue(evidence);
  vi.mocked(fetchReportSettings).mockResolvedValue(settings);
  vi.mocked(fetchReportProjects).mockResolvedValue({ projects: catalog });
  vi.mocked(fetchReports).mockResolvedValue({ reports: [] });
  vi.mocked(fetchReportJobs).mockResolvedValue({ jobs: [] });
  vi.mocked(generateReport).mockResolvedValue(job("queued"));
});
afterEach(() => { act(() => renderer?.unmount()); vi.useRealTimers(); });

it("uses the service's complete project selection even when snapshot-list paging fails", async () => {
  const pending = deferred<typeof snapshots>();
  vi.mocked(fetchAllSnapshots).mockReturnValueOnce(pending.promise).mockResolvedValueOnce(snapshots);
  await mount();
  act(() => renderer.root.findByProps({ "aria-label": "离线备注项目" }).props.onChange({ target: { value: catalog[0].project_id } }));
  act(() => button("添加").props.onClick());
  act(() => renderer.root.findByProps({ "aria-label": "Series 1 离线工作备注" }).props.onChange({ target: { value: "完成线下评审。" } }));
  expect(button("生成新草稿").props.disabled).toBe(false);
  await act(async () => { pending.reject(new Error("HTTP 500: second snapshot page")); await pending.promise.catch(() => {}); });
  expect(button("生成新草稿").props.disabled).toBe(false);
  expect(fetchAllSnapshots).toHaveBeenCalledTimes(1);
  await act(async () => { button("重新读取日快照").props.onClick(); });
  expect(renderer.root.findAllByType("input").filter((node) => node.props["aria-label"]?.startsWith("纳入项目 "))).toHaveLength(9);
  expect(button("生成新草稿").props.disabled).toBe(false);
  await act(async () => { button("生成新草稿").props.onClick(); });
  expect(generateReport).toHaveBeenCalledTimes(1);
  const selection = vi.mocked(generateReport).mock.calls[0][0];
  expect(selection.project_ids).toBeUndefined();
  expect(selection.excluded_project_ids).toEqual([]);
  expect(selection).toMatchObject({ date_from: period.date_from, date_to: period.date_to, report_type: "weekly",
    notes: [{ project_id: catalog[0].project_id, text: "完成线下评审。" }] });
});

function mixedEvidence(): ReportEvidence {
  const issues = [
    { ...catalog[0], uid: "a".repeat(20), title: "agy without dates", dated_message_count: 0, undated_message_count: 515, evidence_incomplete: false,
      sources: [{ source_id: "agy:fixture", tool: "agy", instance: "default", extraction: "protobuf_wire_heuristic", date_precision: "file-mtime", evidence_incomplete: false }] },
    { ...catalog[1], uid: "b".repeat(20), title: "missing transcript", dated_message_count: 0, undated_message_count: 0, evidence_incomplete: true,
      sources: [{ source_id: "dsh:fixture", tool: "dsh", instance: "default", extraction: null, date_precision: null, evidence_incomplete: true }] },
  ];
  return { ...evidence, input_complete: false, complete: false, has_more: true, next_offset: 0, next_char_offset: 500,
    total_message_count: 517, undated_message_count: 515, evidence_issues: issues,
    projects: issues.map((issue, index) => ({ ...catalog[index], project_key: `series${index}`, session_count: index ? 1 : 2,
      turn_count: 0, friction_events: 0, dated_message_count: index ? 0 : 2, undated_message_count: issue.undated_message_count,
      evidence_incomplete: issue.evidence_incomplete, evidence: [], sessions: [issue] })) };
}

it("generates dated work without an acknowledgement despite paged undated material and a missing transcript", async () => {
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue(mixedEvidence());
  await mount();
  expect(renderer.root.findAllByProps({ "aria-label": "允许待核对草稿" })).toHaveLength(0);
  expect(text(renderer.root)).toContain("待补充素材 · 2 条会话");
  expect(button("生成新草稿").props.disabled).toBe(false);
  await act(async () => { button("生成新草稿").props.onClick(); });
  const selection = vi.mocked(generateReport).mock.calls[0][0];
  expect(selection.project_ids).toBeUndefined();
  expect(selection.excluded_project_ids).toEqual([]);
  expect(selection).not.toHaveProperty("allow_incomplete");
});

it("limits the coverage list to selected projects without excluding other work in a mixed project", async () => {
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue(mixedEvidence());
  await mount();
  act(() => renderer.root.findByProps({ "aria-label": "纳入项目 Series 2" }).props.onChange({ target: { checked: false } }));
  expect(text(renderer.root)).toContain("待补充素材 · 1 条会话");
  expect(text(renderer.root.findByType(ReportEvidenceIssues))).not.toContain("missing transcript");
  expect(button("生成新草稿").props.disabled).toBe(false);
});

it("requires a dated source, snapshot or project note when all selected sessions lack dates", async () => {
  const value = mixedEvidence();
  value.projects.forEach((project) => { project.dated_message_count = 0; });
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue(value);
  await mount();
  expect(button("生成新草稿").props.disabled).toBe(true);
  act(() => renderer.root.findByProps({ "aria-label": "Series 1 离线工作备注" }).props.onChange({ target: { value: "2026-12-05：完成线下评审，发布待验证。" } }));
  expect(button("生成新草稿").props.disabled).toBe(false);
  await act(async () => { button("生成新草稿").props.onClick(); });
  expect(vi.mocked(generateReport).mock.calls[0][0].notes).toEqual([{ project_id: catalog[0].project_id, text: "2026-12-05：完成线下评审，发布待验证。" }]);
});

it("generates committed dated work while showing source sync coverage failures", async () => {
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue({ ...mixedEvidence(), source_sync_errors: { "dsh:default": "Transcript read failed" } });
  await mount();
  expect(button("生成新草稿").props.disabled).toBe(false);
  expect(text(renderer.root)).toContain("Transcript read failed");
  await act(async () => { button("生成新草稿").props.onClick(); });
  expect(generateReport).toHaveBeenCalledOnce();
});

it("sends exclusions rather than losing unseen snapshot projects when their list fails", async () => {
  vi.mocked(fetchAllSnapshots).mockRejectedValue(new Error("Snapshot list unavailable"));
  vi.mocked(fetchReportEvidence).mockResolvedValue(mixedEvidence());
  await mount();
  act(() => renderer.root.findByProps({ "aria-label": "纳入项目 Series 1" }).props.onChange({ target: { checked: false } }));
  expect(button("生成新草稿").props.disabled).toBe(false);
  await act(async () => { button("生成新草稿").props.onClick(); });
  const selection = vi.mocked(generateReport).mock.calls[0][0];
  expect(selection.project_ids).toBeUndefined();
  expect(selection.excluded_project_ids).toEqual([catalog[0].project_id]);
});

it("restores a stopped task after reload without retrying until the user requests it", async () => {
  const stopped = job("interrupted");
  stopped.selection!.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "local";
  stopped.error = { code: "worker_lease_lost", message: "Ownership lost" };
  stopped.recovery = { action: "retry", resume_stage: "validate_sync", sync_checkpoint_available: true };
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportJobs).mockResolvedValue({ jobs: [stopped] });
  vi.mocked(retryReportJob).mockResolvedValue(job("queued"));
  await mount();
  expect(retryReportJob).not.toHaveBeenCalled();
  act(() => button("查看中断任务 · " + stopped.job_id.slice(0, 8)).props.onClick());
  expect(text(renderer.root)).toContain("worker_lease_lost · Ownership lost");
  expect(retryReportJob).not.toHaveBeenCalled();
  await act(async () => { button("重试此任务").props.onClick(); });
  expect(retryReportJob).toHaveBeenCalledWith(stopped.job_id);
  expect(generateReport).not.toHaveBeenCalled();
});

it("shows a terminal failure once while preserving independent read failures", async () => {
  const failed = job("failed");
  failed.error = { code: "invalid_citation", message: "One terminal failure" };
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue(mixedEvidence());
  vi.mocked(fetchReportJob).mockResolvedValue(failed);
  await mount();
  await act(async () => { button("生成新草稿").props.onClick(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(150); });
  expect(text(renderer.root).match(/One terminal failure/g)).toHaveLength(1);
});

it("saves existing draft edits before retrying a restored task", async () => {
  const previous = report(), stopped = job("interrupted");
  previous.timezone = previous.request.timezone = stopped.selection!.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "local";
  previous.projects = [{ ...catalog[0], content_md: "旧稿", edited: false, priority: 90, items: [], facts: [] }];
  stopped.error = { code: "worker_lease_lost", message: "Ownership lost" };
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue(mixedEvidence());
  vi.mocked(fetchReports).mockResolvedValue({ reports: [previous] });
  vi.mocked(fetchReportJobs).mockResolvedValue({ jobs: [stopped] });
  vi.mocked(fetchReport).mockResolvedValue(previous);
  vi.mocked(saveReport).mockResolvedValue({ ...previous, revision: 2 });
  vi.mocked(retryReportJob).mockResolvedValue(job("queued"));
  await mount();
  const history = renderer.root.findAllByType("button").find((node) => text(node).startsWith("周报 ·"))!;
  await act(async () => { history.props.onClick(); });
  act(() => renderer.root.findByType(ReportEditor).props.onDraftChange({ report_id: previous.report_id, revision: previous.revision,
    project_contents: { [catalog[0].project_id]: "人工修改" }, project_order: [catalog[0].project_id], dirty: true }));
  act(() => button("查看中断任务 · " + stopped.job_id.slice(0, 8)).props.onClick());
  await act(async () => { button("重试此任务").props.onClick(); });
  expect(saveReport).toHaveBeenCalledWith(expect.objectContaining({ project_contents: { [catalog[0].project_id]: "人工修改" } }));
  expect(vi.mocked(saveReport).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(retryReportJob).mock.invocationCallOrder[0]);
});

it("opens matching saved drafts even when the current evidence preview fails", async () => {
  const previous = report();
  previous.timezone = previous.request.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "local";
  previous.stale = true;
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockRejectedValue(new Error("Preview unavailable"));
  vi.mocked(fetchReports).mockResolvedValue({ reports: [previous] });
  vi.mocked(fetchReport).mockResolvedValue(previous);
  await mount();
  const history = renderer.root.findAllByType("button").find((node) => text(node).startsWith("周报 ·"))!;
  await act(async () => { history.props.onClick(); });
  expect(renderer.root.findByType(ReportEditor).parent!.props.hidden).toBe(false);
  expect(button("复制 Markdown").props.disabled).toBe(false);
  expect(button("生成新草稿").props.disabled).toBe(true);
  expect(text(renderer.root)).toContain("Preview unavailable");
});

it("keeps an open draft visible during evidence refresh and a failed freshness read", async () => {
  const previous = report();
  previous.timezone = previous.request.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "local";
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue(mixedEvidence());
  vi.mocked(fetchReports).mockResolvedValue({ reports: [previous] });
  vi.mocked(fetchReport).mockResolvedValueOnce(previous).mockRejectedValue(new Error("Draft verification unavailable"));
  await mount();
  const history = renderer.root.findAllByType("button").find((node) => text(node).startsWith("周报 ·"))!;
  await act(async () => { history.props.onClick(); });
  const pending = deferred<ReportEvidence>();
  vi.mocked(fetchReportEvidence).mockReturnValue(pending.promise);
  await act(async () => { renderer.update(createElement(ReportWorkbench, { data: { ...projects }, busy: false, active: true,
    source: "", search: "", onSettings: vi.fn(), onOpen: vi.fn() })); });
  expect(renderer.root.findByType(ReportEditor).parent!.props.hidden).toBe(false);
  expect(button("生成新草稿").props.disabled).toBe(true);
  expect(button("复制 Markdown").props.disabled).toBe(false);
  await act(async () => { pending.resolve({ ...mixedEvidence(), input_revision: [["a".repeat(20), 2, catalog[0].project_id]] }); });
  expect(renderer.root.findByType(ReportEditor).parent!.props.hidden).toBe(false);
  expect(button("复制 Markdown").props.disabled).toBe(false);
  expect(fetchReport).toHaveBeenCalledTimes(2);
  expect(text(renderer.root)).toContain("Draft verification unavailable");
});

it("retains stopped jobs when report-history loading fails independently", async () => {
  const stopped = job("failed");
  stopped.selection!.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "local";
  stopped.error = { code: "call_budget", message: "Configured budget reached" };
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReports).mockRejectedValue(new Error("Report history unavailable"));
  vi.mocked(fetchReportJobs).mockResolvedValue({ jobs: [stopped] });
  await mount();
  await act(async () => { button("查看失败任务 · " + stopped.job_id.slice(0, 8)).props.onClick(); });
  expect(text(renderer.root)).toContain("Configured budget reached");
  expect(text(renderer.root)).toContain("Report history unavailable");
  expect(retryReportJob).not.toHaveBeenCalled();
});

it("runs a simplification job, switches to the new tier and hides generation-only retry controls", async () => {
  const previous = report();
  previous.timezone = previous.request.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "local";
  const tier = { level: 1, name: "精简", content_md: "# 工作周报\n\n精简正文", chars: 20, original_chars: 60, terminal: false, created_at_ms: 0 };
  const simplified = { ...previous, simplifications: { levels: [tier] } };
  const queued = job("queued", "simplify");
  queued.selection = { ...previous.request };
  queued.target_report_id = previous.report_id;
  const done = { ...queued, state: "succeeded" as const, report_id: previous.report_id };
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  vi.mocked(fetchReportEvidence).mockResolvedValue(mixedEvidence());
  vi.mocked(fetchReports).mockResolvedValue({ reports: [previous] });
  vi.mocked(fetchReport).mockResolvedValueOnce(previous).mockResolvedValueOnce(simplified);
  vi.mocked(simplifyReport).mockResolvedValue(queued);
  vi.mocked(fetchReportJob).mockResolvedValue(done);
  await mount();
  const history = renderer.root.findAllByType("button").find((node) => text(node).startsWith("周报 ·"))!;
  await act(async () => { history.props.onClick(); });
  await act(async () => { button("一键简化").props.onClick(); });
  expect(simplifyReport).toHaveBeenCalledWith(previous.report_id, previous.revision, 1);
  await act(async () => { await vi.advanceTimersByTimeAsync(200); });
  expect(fetchReportJob).toHaveBeenCalledWith(queued.job_id, expect.anything());
  expect(text(renderer.root)).toContain("精简正文");
  expect(renderer.root.findAllByType(ReportJobStatus)).toHaveLength(0);
  expect(renderer.root.findAllByType(ReportEditor).length).toBeGreaterThan(0);
});

it("reads full raw material only after opening it and copies the selected long-period prompt", async () => {
  vi.mocked(fetchAllSnapshots).mockResolvedValue([]);
  const full: ReportEvidence = { ...evidence, total_message_count: 1, projects: [{ ...catalog[0], project_key: "series1",
    session_count: 1, turn_count: 1, friction_events: 0, dated_message_count: 1, undated_message_count: 0, evidence_incomplete: false,
    sessions: [], evidence: [{ uid: "a".repeat(20), project_id: catalog[0].project_id, source_id: "synthetic-only", evidence_id: "synthetic:1",
      scope: "period", seq: 1, role: "assistant", content: "Synthetic monthly evidence", timestamp_ms: Date.parse("2026-12-05T10:00:00Z"),
      tool_name: null, is_error: false, meta: {} }] }] };
  full.projects.push({ ...full.projects[0], ...catalog[1], project_key: "series2", evidence: [{ ...full.projects[0].evidence[0], project_id: catalog[1].project_id, uid: "b".repeat(20), content: "UNSELECTED_BODY" }] });
  full.total_message_count = 2;
  full.input_revision = [["a".repeat(20), 1, catalog[0].project_id], ["b".repeat(20), 1, catalog[1].project_id]];
  vi.mocked(fetchReportEvidence).mockResolvedValue(full);
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  try {
    await mount();
    expect(fetchReportEvidence).toHaveBeenCalledTimes(1);
    expect(vi.mocked(fetchReportEvidence).mock.calls[0][0].metadata_only).toBe(true);
    act(() => renderer.root.findByProps({ "aria-label": "纳入项目 Series 2" }).props.onChange({ target: { checked: false } }));
    const raw = renderer.root.findAllByType("details").find((node) => node.props.onToggle)!;
    await act(async () => { raw.props.onToggle({ currentTarget: { open: true } }); });
    expect(fetchReportEvidence).toHaveBeenCalledTimes(2);
    expect(vi.mocked(fetchReportEvidence).mock.calls[1][0].metadata_only).toBeUndefined();
    act(() => button("月报模式").props.onClick());
    await act(async () => { await button("复制素材与汇报指令").props.onClick(); });
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining("工作月报草稿"));
    expect(writeText.mock.calls[0][0]).not.toContain("UNSELECTED_BODY");
    expect(writeText.mock.calls[0][0]).not.toContain(catalog[1].project_id);
    await act(async () => { raw.props.onToggle({ currentTarget: { open: false } }); });
    expect(fetchReportEvidence).toHaveBeenCalledTimes(2);
    act(() => renderer.root.findByProps({ "aria-label": "纳入项目 Series 1" }).props.onChange({ target: { checked: false } }));
    await act(async () => { raw.props.onToggle({ currentTarget: { open: true } }); });
    expect(fetchReportEvidence).toHaveBeenCalledTimes(2);
  } finally { vi.unstubAllGlobals(); }
});
