import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ReportSettingsView } from "../src/components/ReportSettingsView";
import { fetchReportSettings, saveReportSettings, testReportProvider } from "../src/reportApi";
import { settings } from "./reportFixtures";

vi.mock("../src/reportApi", () => ({ fetchReportSettings: vi.fn(), saveReportSettings: vi.fn(), testReportProvider: vi.fn() }));
let renderer: ReactTestRenderer;
const current = { ...settings, input_chars: 100000, output_tokens: 16384, max_calls: 2000 };

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(fetchReportSettings).mockResolvedValue(current);
  vi.mocked(saveReportSettings).mockImplementation(async (value) => ({ ...current, ...value }));
});
afterEach(() => { act(() => renderer?.unmount()); });

it("shows the larger budgets and permits saving expanded limits without a provider test", async () => {
  await act(async () => { renderer = create(createElement(ReportSettingsView)); });
  const calls = renderer.root.findByProps({ "aria-label": "单次生成调用上限" });
  const input = renderer.root.findByProps({ "aria-label": "每次素材预算（字符）" });
  const timeout = renderer.root.findByProps({ "aria-label": "响应等待超时（秒）" });
  expect(calls.props.value).toBe(2000);
  expect(calls.props.max).toBe(10000);
  expect(input.props.value).toBe(100000);
  expect(input.props.max).toBe(1000000);
  expect(timeout.props.max).toBe(1800);
  act(() => calls.props.onChange({ target: { value: "3000" } }));
  act(() => input.props.onChange({ target: { value: "500000" } }));
  act(() => timeout.props.onChange({ target: { value: "600" } }));
  await act(async () => { renderer.root.findByType("form").props.onSubmit({ preventDefault: vi.fn() }); });
  expect(saveReportSettings).toHaveBeenCalledOnce();
  expect(vi.mocked(saveReportSettings).mock.calls[0][0]).toMatchObject({ max_calls: 3000, input_chars: 500000, timeout_seconds: 600 });
  expect(testReportProvider).not.toHaveBeenCalled();
});
