import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fetchReport, fetchReportJob, retryReportJob } from "../src/reportApi";
import { useReportJob } from "../src/useReportJob";
import { deferred, id, job, report } from "./reportFixtures";

vi.mock("../src/reportApi", () => ({ fetchReport: vi.fn(), fetchReportJob: vi.fn(), cancelReportJob: vi.fn(), retryReportJob: vi.fn() }));
let renderer: ReactTestRenderer;
let current: ReturnType<typeof useReportJob>;
function Harness() { current = useReportJob("selected-work"); return null; }
const advance = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(150); }); };
beforeEach(() => { vi.resetAllMocks(); vi.useFakeTimers(); });
afterEach(() => { act(() => renderer?.unmount()); vi.useRealTimers(); });

it.each(["queued", "succeeded"] as const)("recovers a report GET failure for an initially %s job without generating again", async (initial) => {
  vi.mocked(fetchReportJob).mockResolvedValue(job("succeeded"));
  vi.mocked(fetchReport).mockRejectedValueOnce(new Error("HTTP 500: temporary read failure")).mockResolvedValueOnce(report());
  const submit = vi.fn().mockResolvedValue(job(initial));
  await act(async () => { renderer = create(createElement(Harness)); });
  await act(async () => { await current.start(submit); });
  await advance();
  expect(current.job?.state).toBe("succeeded");
  expect(current.result).toBeNull();
  expect(current.error).toContain("HTTP 500");
  expect(current.error).toContain("读取草稿失败");
  expect(current.refreshLabel).toBe("重新读取草稿");
  expect(fetchReport).toHaveBeenCalledTimes(1);
  act(() => current.refreshProgress());
  await advance();
  expect(current.result?.report.report_id).toBe(id(500));
  expect(current.error).toBeNull();
  expect(fetchReport).toHaveBeenCalledTimes(2);
  expect(submit).toHaveBeenCalledTimes(1);
  expect(retryReportJob).not.toHaveBeenCalled();
});

it("does not expose the old revision after a rewrite succeeds but its report read fails", async () => {
  vi.mocked(fetchReportJob).mockResolvedValue(job("succeeded", "rewrite"));
  vi.mocked(fetchReport).mockResolvedValueOnce(report()).mockRejectedValueOnce(new Error("HTTP 500"))
    .mockResolvedValueOnce(report(id(500), 2));
  await act(async () => { renderer = create(createElement(Harness)); });
  await act(async () => { await current.load(id(500)); });
  expect(current.result?.report.revision).toBe(1);
  const rewrite = vi.fn().mockResolvedValue(job("queued", "rewrite"));
  await act(async () => { await current.start(rewrite, true); });
  expect(current.result?.report.revision).toBe(1);
  await advance();
  expect(current.result).toBeNull();
  act(() => current.refreshProgress());
  await advance();
  expect(current.result?.report.revision).toBe(2);
  expect(rewrite).toHaveBeenCalledTimes(1);
});

it("does not let a late job result replace an explicitly opened history draft", async () => {
  const pending = deferred<ReturnType<typeof report>>();
  vi.mocked(fetchReportJob).mockResolvedValue(job("succeeded"));
  vi.mocked(fetchReport).mockReturnValueOnce(pending.promise).mockResolvedValueOnce(report(id(501)));
  await act(async () => { renderer = create(createElement(Harness)); });
  await act(async () => { await current.start(async () => job("queued")); });
  await advance();
  const signal = vi.mocked(fetchReport).mock.calls[0][1];
  await act(async () => { await current.load(id(501)); });
  expect(signal?.aborted).toBe(true);
  await act(async () => { pending.resolve(report()); await pending.promise; });
  expect(current.result?.report.report_id).toBe(id(501));
  expect(current.job).toBeNull();
});
