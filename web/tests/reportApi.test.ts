import { afterEach, expect, it, vi } from "vitest";
import { fetchAllSnapshots, fetchReportJobs, fetchReports, importReportToBacklog, simplifyReport } from "../src/reportApi";
import { ApiError, fetchReportEvidence, requestJson } from "../src/api";
import { deferred, job, period, report, snapshots } from "./reportFixtures";

afterEach(() => vi.unstubAllGlobals());

it("uses an explicit metadata preview without changing the default evidence request", async () => {
  const fetch = vi.fn(async (_url: string) => new Response(JSON.stringify({ projects: [] })));
  vi.stubGlobal("fetch", fetch);
  await fetchReportEvidence({ ...period, metadata_only: true });
  await fetchReportEvidence(period);
  expect(new URL(fetch.mock.calls[0][0], "http://local").searchParams.get("metadata_only")).toBe("true");
  expect(new URL(fetch.mock.calls[1][0], "http://local").searchParams.get("metadata_only")).toBeNull();
});

it("reads all 57 snapshots through the server's exact next offset", async () => {
  const fetch = vi.fn(async (url: string) => {
    const offset = Number(new URL(url, "http://local").searchParams.get("offset"));
    return new Response(JSON.stringify({ snapshots: snapshots.slice(offset, offset + 50), total: 57,
      has_more: offset === 0, next_offset: offset === 0 ? 50 : null }));
  });
  vi.stubGlobal("fetch", fetch);
  expect(await fetchAllSnapshots(period.date_from, period.date_to, period.timezone)).toEqual(snapshots);
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch.mock.calls.map(([url]) => new URL(url, "http://local").searchParams.get("offset"))).toEqual(["0", "50"]);
});

it("does not return a partial collection after a later page fails", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ snapshots: snapshots.slice(0, 50), total: 57, has_more: true, next_offset: 50 })))
    .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "second page failed" }), { status: 500 }));
  vi.stubGlobal("fetch", fetch);
  await expect(fetchAllSnapshots(period.date_from, period.date_to, period.timezone)).rejects.toThrow("HTTP 500");
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("passes the same abort signal to the next page", async () => {
  const entered = deferred<void>();
  const controller = new AbortController();
  const fetch = vi.fn(async (_url: string, options: RequestInit) => {
    if (fetch.mock.calls.length === 1) return new Response(JSON.stringify({ snapshots: snapshots.slice(0, 50), total: 57, has_more: true, next_offset: 50 }));
    entered.resolve();
    return new Promise<Response>((_resolve, reject) => options.signal!.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError"))));
  });
  vi.stubGlobal("fetch", fetch);
  const reading = fetchAllSnapshots(period.date_from, period.date_to, period.timezone, controller.signal);
  await entered.promise;
  controller.abort();
  await expect(reading).rejects.toMatchObject({ name: "AbortError" });
  expect(fetch.mock.calls.every(([, options]) => options.signal === controller.signal)).toBe(true);
});

it("rejects a non-advancing server cursor instead of looping", async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ snapshots: [], total: 57, has_more: true, next_offset: 0 })));
  vi.stubGlobal("fetch", fetch);
  await expect(fetchAllSnapshots(period.date_from, period.date_to, period.timezone)).rejects.toThrow("分页响应无效");
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each(["reports", "jobs"])("reads all %s history pages while preserving the exact scope", async (kind) => {
  const values = Array.from({ length: 5 }, (_, index) => kind === "reports" ? report(String(index)) : { ...job("failed"), job_id: String(index) });
  const scope = { ...period, source: "codex:default", search: "parser" };
  const fetch = vi.fn(async (url: string) => {
    const offset = Number(new URL(url, "http://local").searchParams.get("offset"));
    return new Response(JSON.stringify({ [kind]: values.slice(offset, offset + 3), total: 5,
      has_more: offset === 0, next_offset: offset === 0 ? 3 : null }));
  });
  vi.stubGlobal("fetch", fetch);
  const result = kind === "reports" ? await fetchReports(period.date_from, period.date_to, undefined, scope) : await fetchReportJobs(undefined, scope);
  expect(result).toEqual({ [kind]: values });
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch.mock.calls.map(([url]) => new URL(url, "http://local").searchParams.get("offset"))).toEqual([null, "3"]);
  for (const [url] of fetch.mock.calls) {
    const query = new URL(url, "http://local").searchParams;
    for (const [key, value] of Object.entries(scope)) expect(query.get(key)).toBe(value);
  }
});

it("posts simplification requests with the expected report revision and level", async () => {
  const fetch = vi.fn(async () => new Response(JSON.stringify(job("queued", "simplify"))));
  vi.stubGlobal("fetch", fetch);
  await simplifyReport("report-one", 3, 2);
  expect(fetch.mock.calls[0][0]).toBe("/api/reports/report-one/simplify");
  expect(fetch.mock.calls[0][1].method).toBe("POST");
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ expected_revision: 3, level: 2 });
});

it("preserves explicit empty import selection instead of omitting it", async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ added_count: 0, skipped_duplicates: 0, items: [] })));
  vi.stubGlobal("fetch", fetch);
  await importReportToBacklog("report", []);
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ report_id: "report", project_ids: [] });
});

it("retains HTTP conflict details for plan recovery", async () => {
  const detail = { code: "plan_conflict", message: "Changed material", conflicts: [{ item_id: "one", reason: "deleted" }] };
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail }), { status: 409 })));
  const operation = requestJson("/api/report-backlog/plans/one/apply");
  await expect(operation).rejects.toBeInstanceOf(ApiError);
  await expect(operation).rejects.toMatchObject({
    status: 409, detail, message: "HTTP 409: Changed material",
  });
});
