import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fetchAllSnapshots } from "../src/reportApi";
import { useReportSnapshots } from "../src/useReportSnapshots";
import { deferred, period, snapshots } from "./reportFixtures";

vi.mock("../src/reportApi", () => ({ fetchAllSnapshots: vi.fn() }));
let renderer: ReactTestRenderer;
let current: ReturnType<typeof useReportSnapshots>;
function Harness({ date = period.date_from, timezone = "UTC", reload = 0 }) {
  current = useReportSnapshots(true, date, period.date_to, timezone, reload);
  return null;
}
beforeEach(() => vi.resetAllMocks());
afterEach(() => act(() => renderer?.unmount()));

it("is not ready until the entire snapshot collection arrives", async () => {
  const pending = deferred<typeof snapshots>();
  vi.mocked(fetchAllSnapshots).mockReturnValue(pending.promise);
  await act(async () => { renderer = create(createElement(Harness)); });
  expect(current.ready).toBe(false);
  expect(current.loading).toBe(true);
  await act(async () => { pending.resolve(snapshots); await pending.promise; });
  expect(current.ready).toBe(true);
  expect(current.snapshots).toHaveLength(57);
});

it("keeps generation blocked after a page failure and supports an explicit reload", async () => {
  vi.mocked(fetchAllSnapshots).mockRejectedValueOnce(new Error("page two failed")).mockResolvedValueOnce(snapshots);
  await act(async () => { renderer = create(createElement(Harness)); });
  expect(current.ready).toBe(false);
  expect(current.error).toContain("page two failed");
  expect(current.snapshots).toEqual([]);
  await act(async () => { renderer.update(createElement(Harness, { reload: 1 })); });
  expect(current.ready).toBe(true);
  expect(current.error).toBeNull();
});

it("aborts the old date/timezone read and ignores a late old response", async () => {
  const old = deferred<typeof snapshots>(), fresh = deferred<typeof snapshots>();
  vi.mocked(fetchAllSnapshots).mockReturnValueOnce(old.promise).mockReturnValueOnce(fresh.promise);
  await act(async () => { renderer = create(createElement(Harness)); });
  const oldSignal = vi.mocked(fetchAllSnapshots).mock.calls[0][3];
  await act(async () => { renderer.update(createElement(Harness, { date: "2026-12-05", timezone: "Asia/Shanghai" })); });
  expect(oldSignal?.aborted).toBe(true);
  expect(current.ready).toBe(false);
  await act(async () => { fresh.resolve([snapshots[56]]); await fresh.promise; });
  await act(async () => { old.resolve(snapshots); await old.promise; });
  expect(current.ready).toBe(true);
  expect(current.snapshots).toEqual([snapshots[56]]);
});
