import { createElement } from "react";
import { act, create, type ReactTestInstance } from "react-test-renderer";
import { expect, it, vi } from "vitest";
import { ReportJobStatus } from "../src/components/ReportJobStatus";
import { job } from "./reportFixtures";

function text(node: ReactTestInstance): string { return node.children.map((child) => typeof child === "string" ? child : text(child)).join(""); }

it("shows source progress and heartbeat while preserving cancellation", () => {
  const value = job("running"), cancel = vi.fn();
  value.progress = { stage: "sync", source_key: "orca", source_current: 10, source_total: 10, sync_upserted: 2, sync_skipped: 159, heartbeat_at_ms: Date.now() };
  let renderer!: ReturnType<typeof create>;
  act(() => { renderer = create(createElement(ReportJobStatus, { job: value, active: true, pending: false, onCancel: cancel, onRetry: vi.fn() })); });
  expect(text(renderer.root)).toContain("orca · 来源 10 / 10 · 已提交 2 · 跳过 159");
  expect(text(renderer.root)).toContain("最近保活");
  act(() => renderer.root.findByType("button").props.onClick());
  expect(cancel).toHaveBeenCalledOnce();
  act(() => renderer.unmount());
});

it("shows the actual failure, build and saved checkpoint rather than an incomplete-material gate", () => {
  const value = job("interrupted"), retry = vi.fn();
  value.error = { code: "worker_lease_lost", message: "Ownership lost" };
  value.runtime = { build_id: "test-build", code_path: "/path/to/didwhat", db_path: "D:/index.db" };
  value.recovery = { action: "retry", resume_stage: "validate_sync", sync_checkpoint_available: true };
  let renderer!: ReturnType<typeof create>;
  act(() => { renderer = create(createElement(ReportJobStatus, { job: value, active: false, pending: false, onCancel: vi.fn(), onRetry: retry })); });
  expect(text(renderer.root)).toContain("worker_lease_lost · Ownership lost");
  expect(text(renderer.root)).toContain("已保存同步断点，重试时校验复用");
  expect(text(renderer.root)).toContain("test-build");
  act(() => renderer.root.findByType("button").props.onClick());
  expect(retry).toHaveBeenCalledOnce();
  act(() => renderer.unmount());
});

it("shows format recovery and expandable parse diagnostics without changing job controls", () => {
  const value = job("succeeded");
  value.progress = { json_retries: 1, calls: 3, json_failure: { error_code: "model_invalid_json", parse_error: "Expecting value",
    requested_model: "qwen", call: 1, line: 2, column: 12, position: 40, response_excerpt: '{"token":"[credential redacted]","facts":[}',
    response_chars: 41, excerpt_offset: 0, redacted: true, stop_reason: "end_turn", correction_attempt: false, packet_key: "packet" } };
  let renderer!: ReturnType<typeof create>;
  act(() => { renderer = create(createElement(ReportJobStatus, { job: value, active: false, pending: false, onCancel: vi.fn(), onRetry: vi.fn() })); });
  expect(text(renderer.root)).toContain("草稿已生成");
  expect(text(renderer.root)).toContain("JSON 格式纠正重试 1 次");
  expect(text(renderer.root)).toContain("第 2 行，第 12 列");
  expect(text(renderer.root)).toContain("凭据已隐藏");
  expect(renderer.root.findByType("details").props.open).toBeUndefined();
  expect(renderer.root.findAllByType("button")).toHaveLength(0);
  act(() => renderer.unmount());
});
