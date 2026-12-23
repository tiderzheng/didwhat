import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ModelUsageView } from "../src/components/ModelUsageView";
import { fetchModelUsage, type ModelUsage, type UsageMetrics, compactNumber, tokenNumber } from "../src/usageApi";

vi.mock("../src/usageApi", async original => ({ ...await original<typeof import("../src/usageApi")>(), fetchModelUsage: vi.fn() }));
const totals: UsageMetrics = { input_tokens: 1000, output_tokens: 250, cache_read_tokens: 500, cache_write_tokens: 0,
  other_tokens: 0, total_tokens: 1250, record_count: 2, failed_count: 0, session_count: 1,
  usage_covered_records: 2, avg_duration_ms: 500, cache_hit_rate: .5, cache_covered_records: 2 };
const value: ModelUsage = { scope: "sessions", date_from: "2026-12-09", date_to: "2026-12-09", timezone: "Asia/Shanghai",
  granularity: "day", summary: totals, series: [{ date: "2026-12-09", ...totals,
    token_parts: { input_tokens: 1000, output_tokens: 250, cache_read_tokens: 500, other_tokens: 0 } }],
  models: [{ model: "qwen", sources: ["dsh"], actual_models: [], ...totals }],
  sources: [{ source: "dsh", sources: ["dsh"], actual_models: [], ...totals }], stages: [],
  projects: [{ project_id: "project-one", project_name: "Core", sources: ["dsh"], actual_models: [], ...totals }],
  model_options: ["qwen"], source_options: ["dsh"], project_options: [{ project_id: "project-one", project_name: "Core" }],
  legacy_report_records: 0, historical_job_attempts: 0, unallocated_report_usage: { ...totals, record_count: 0 },
  unallocated: { total_tokens: 0, session_count: 0, unmetered_sessions: 0, backfill_session_count: 0, models: [] } };
let renderer: ReactTestRenderer;
const backfill = vi.fn(async () => undefined);
const props = { params: { date: "2026-12-09", source: "codex", search: "old search", included_only: true },
  selectionError: null, refreshVersion: 0, syncing: false, onBackfill: backfill };
const text = () => JSON.stringify(renderer.toJSON());
const button = (label: string) => renderer.root.findAllByType("button").find(node => node.children.includes(label))!;

beforeEach(() => { vi.resetAllMocks(); vi.mocked(fetchModelUsage).mockResolvedValue(value); });
afterEach(() => { act(() => renderer?.unmount()); });

it("uses its own model/source filters and preserves the shared date", async () => {
  await act(async () => { renderer = create(createElement(ModelUsageView, props)); });
  expect(fetchModelUsage).toHaveBeenLastCalledWith({ scope: "sessions", timezone: "Asia/Shanghai", date: "2026-12-09",
    source: undefined, model: undefined, project_id: undefined }, expect.any(AbortSignal));
  expect(text()).toContain("1.3K");
  expect(text()).toContain("50.0%");
  act(() => renderer.root.findByProps({ "aria-label": "用量模型" }).props.onChange({ target: { value: "qwen" } }));
  await act(async () => undefined);
  expect(vi.mocked(fetchModelUsage).mock.calls.at(-1)?.[0].model).toBe("qwen");
  await act(async () => { button("DidWhat 调用").props.onClick(); });
  expect(vi.mocked(fetchModelUsage).mock.calls.at(-1)?.[0]).toMatchObject({ scope: "reports", model: undefined, source: undefined });
});

it("all dates become an explicit all_time query and snapshots refresh after sync", async () => {
  await act(async () => { renderer = create(createElement(ModelUsageView, { ...props, params: {} })); });
  expect(vi.mocked(fetchModelUsage).mock.calls[0][0].all_time).toBe(true);
  await act(async () => { renderer.update(createElement(ModelUsageView, { ...props, params: {}, refreshVersion: 1 })); });
  expect(fetchModelUsage).toHaveBeenCalledTimes(2);
});

it("does not let a slow earlier range overwrite the current view", async () => {
  let resolveFirst!: (data: ModelUsage) => void;
  vi.mocked(fetchModelUsage).mockImplementationOnce(() => new Promise(resolve => { resolveFirst = resolve; }));
  await act(async () => { renderer = create(createElement(ModelUsageView, props)); });
  await act(async () => { renderer.update(createElement(ModelUsageView, { ...props, params: { date: "2026-12-10" } })); });
  await act(async () => { resolveFirst({ ...value, models: [{ ...value.models[0], model: "slow-old-model" }] }); });
  expect(text()).not.toContain("slow-old-model");
  expect(text()).toContain("qwen");
});

it("invalid dates hide old metrics and do not fetch", async () => {
  await act(async () => { renderer = create(createElement(ModelUsageView, props)); });
  await act(async () => { renderer.update(createElement(ModelUsageView, { ...props, params: null, selectionError: "请补全日期" })); });
  expect(fetchModelUsage).toHaveBeenCalledTimes(1);
  expect(text()).toContain("请补全日期");
  expect(text()).not.toContain("1.3K");
});

it("shows unknown token totals as unavailable and lets a read failure be retried", async () => {
  vi.mocked(fetchModelUsage).mockRejectedValueOnce(new Error("read fixture failed"));
  vi.mocked(fetchModelUsage).mockResolvedValueOnce({ ...value, summary: { ...totals, total_tokens: null, usage_covered_records: 0 } });
  await act(async () => { renderer = create(createElement(ModelUsageView, props)); });
  expect(text()).toContain("读取用量失败");
  await act(async () => { button("重新读取").props.onClick(); });
  expect(renderer.root.findAllByType("p").some(node => node.children.join("").includes("2 条记录未返回总 Token"))).toBe(true);
  expect(tokenNumber(null)).toBe("—");
  expect(compactNumber(null)).toBe("—");
});

it("exposes historical collection explicitly and disables it during sync", async () => {
  vi.mocked(fetchModelUsage).mockResolvedValue({ ...value, unallocated: { total_tokens: 9000,
    session_count: 1, unmetered_sessions: 0, backfill_session_count: 1, models: [{ model: "qwen", session_count: 1, total_tokens: 9000 }] } });
  await act(async () => { renderer = create(createElement(ModelUsageView, props)); });
  expect(text()).toContain("尚未分日的会话用量");
  await act(async () => { button("补齐历史用量").props.onClick(); });
  expect(backfill).toHaveBeenCalledOnce();
  await act(async () => { renderer.update(createElement(ModelUsageView, { ...props, syncing: true })); });
  expect(button("正在同步…").props.disabled).toBe(true);
});

it("model ranking sort and project drilldown change visible order and query", async () => {
  vi.mocked(fetchModelUsage).mockResolvedValue({ ...value, models: [...value.models,
    { ...value.models[0], model: "small-model", total_tokens: 20 }] });
  await act(async () => { renderer = create(createElement(ModelUsageView, props)); });
  const names = () => renderer.root.findAllByType("tbody")[0].findAllByType("tr").map(row => row.findByType("button").children[0]);
  expect(names()).toEqual(["qwen", "small-model"]);
  act(() => button("Token").props.onClick());
  const sortable = renderer.root.findAllByType("th").flatMap(node => node.findAllByType("button")).find(node => node.children.includes("Token"))!;
  act(() => sortable.props.onClick());
  expect(names()).toEqual(["small-model", "qwen"]);
  await act(async () => { renderer.root.findByProps({ "aria-label": "用量项目" }).props.onChange({ target: { value: "project-one" } }); });
  expect(vi.mocked(fetchModelUsage).mock.calls.at(-1)?.[0].project_id).toBe("project-one");
});
