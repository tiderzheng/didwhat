import { createElement } from "react";
import { act, create, type ReactTestInstance, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, expect, it, vi } from "vitest";
import { ReportEditor } from "../src/components/ReportEditor";
import { saveReport } from "../src/reportApi";
import { catalog, report } from "./reportFixtures";

vi.mock("../src/reportApi", () => ({ saveReport: vi.fn(), confirmSnapshots: vi.fn(), fetchSnapshot: vi.fn() }));
let renderer: ReactTestRenderer;
function text(node: ReactTestInstance): string { return node.children.map((child) => typeof child === "string" ? child : text(child)).join(""); }
const button = (label: string) => renderer.root.findAllByType("button").find((node) => text(node) === label)!;
afterEach(() => { act(() => renderer?.unmount()); vi.unstubAllGlobals(); vi.resetAllMocks(); });

it("copies saved stale drafts without permitting evidence-sensitive operations", async () => {
  const value = { ...report(), report_type: "daily" as const, stale: true, freshness_error: { code: "freshness_unavailable", message: "Read failed" },
    projects: [{ ...catalog[0], content_md: "完成历史交付", edited: false, priority: 90, items: [], facts: [] }] };
  const clipboard = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  await act(async () => { renderer = create(createElement(ReportEditor, { report: value, busy: false, blocked: true,
    onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn() })); });
  expect(button("复制 Markdown").props.disabled).toBe(false);
  expect(button("复制纯文本").props.disabled).toBe(false);
  expect(button("重写这个项目").props.disabled).toBe(true);
  expect(button("确认并保存日快照").props.disabled).toBe(true);
  await act(async () => { button("复制 Markdown").props.onClick(); });
  expect(clipboard).toHaveBeenCalledWith(value.content_md);
  expect(saveReport).not.toHaveBeenCalled();
  expect(text(renderer.root)).toContain("当前素材暂时无法核验");
});

const tier = (level: number, name: string, text: string) => ({
  level, name, content_md: `# 工作周报\n\n${text}`, chars: 100 - level * 10, original_chars: 200, terminal: level === 4, created_at_ms: 0,
});

it("shows generated tiers, copies the selected tier and keeps the detailed view intact", async () => {
  const value = { ...report(), content_md: "详细原文", simplifications: { levels: [tier(1, "精简", "精简正文")] },
    projects: [{ ...catalog[0], content_md: "详细原文", edited: false, priority: 90, items: [], facts: [] }] };
  const clipboard = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  await act(async () => { renderer = create(createElement(ReportEditor, { report: value, busy: false, blocked: false,
    onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn(), onSimplify: vi.fn() })); });
  expect(text(renderer.root)).toContain("详细原文");
  expect(button("详细版").props.disabled).toBe(false);
  act(() => button("精简").props.onClick());
  expect(text(renderer.root)).toContain("精简正文");
  expect(text(renderer.root)).not.toContain("详细原文");
  expect(button("编辑 Markdown")).toBeUndefined();
  await act(async () => { button("复制 Markdown").props.onClick(); });
  expect(saveReport).not.toHaveBeenCalled();
  expect(clipboard).toHaveBeenCalledWith("# 工作周报\n\n精简正文");
  act(() => button("返回详细版").props.onClick());
  expect(text(renderer.root)).toContain("详细原文");
  expect(button("编辑 Markdown").props.onClick).toBeTypeOf("function");
});

it("walks existing tiers, generates the next tier from the detailed report and shows a terminal tier", async () => {
  const base = report();
  const project = { ...catalog[0], content_md: "详细原文", edited: false, priority: 90, items: [], facts: [] };
  const first = { ...base, content_md: "详细原文", projects: [project], simplifications: { levels: [tier(1, "精简", "精简正文")] } };
  const onSimplify = vi.fn().mockResolvedValue(undefined);
  await act(async () => { renderer = create(createElement(ReportEditor, { report: first, busy: false, blocked: false,
    onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn(), onSimplify })); });
  act(() => button("再简化一档").props.onClick());
  expect(onSimplify).not.toHaveBeenCalled();
  expect(text(renderer.root)).toContain("精简正文");
  act(() => button("详细版").props.onClick());
  act(() => button("再简化一档").props.onClick());
  expect(text(renderer.root)).toContain("精简正文");
  await act(async () => { button("再简化一档").props.onClick(); });
  expect(onSimplify).toHaveBeenCalledWith(expect.objectContaining({ report_id: base.report_id }), 2);
  expect(text(renderer.root)).toContain("正在简化第2档");
  const second = { ...first, simplifications: { levels: [tier(1, "精简", "精简正文"), tier(2, "要点", "要点正文")] } };
  await act(async () => { renderer.update(createElement(ReportEditor, { report: second, busy: false, blocked: false,
    onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn(), onSimplify })); });
  expect(text(renderer.root)).toContain("要点正文");
  const terminal = { ...second, simplifications: { levels: [tier(3, "极简", "极简正文"), tier(4, "一句话", "终档正文")] } };
  await act(async () => { renderer.update(createElement(ReportEditor, { report: terminal, busy: false, blocked: false,
    onUpdate: vi.fn(), onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn(), onSimplify })); });
  act(() => button("一句话").props.onClick());
  expect(button("已是最简").props.disabled).toBe(true);
  expect(text(renderer.root)).toContain("终档正文");
});

it("saves manual changes before copying a historical draft", async () => {
  const value = { ...report(), stale: true, projects: [{ ...catalog[0], content_md: "旧内容", edited: false, priority: 90, items: [], facts: [] }] };
  const clipboard = vi.fn().mockResolvedValue(undefined), update = vi.fn();
  vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
  vi.mocked(saveReport).mockResolvedValue({ ...value, revision: 2, content_md: "人工修改" });
  await act(async () => { renderer = create(createElement(ReportEditor, { report: value, busy: false, blocked: true,
    onUpdate: update, onRewrite: vi.fn(), onOpen: vi.fn(), onDraftChange: vi.fn(), onConfirmed: vi.fn() })); });
  act(() => button("编辑 Markdown").props.onClick());
  act(() => renderer.root.findByType("textarea").props.onChange({ target: { value: "人工修改" } }));
  await act(async () => { button("复制 Markdown").props.onClick(); });
  expect(saveReport).toHaveBeenCalledWith(expect.objectContaining({ project_contents: { [catalog[0].project_id]: "人工修改" } }));
  expect(clipboard).toHaveBeenCalledWith("人工修改");
  expect(update).toHaveBeenCalledOnce();
});
