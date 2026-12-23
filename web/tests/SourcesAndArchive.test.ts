import { createElement } from "react";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  compactStorage,
  exportArchive,
  fetchArchiveInfo,
  fetchRules,
  fetchSources,
  fetchStorageDoctor,
  setSourceEnabled,
} from "../src/api";
import { ArchiveAndStorageCard, formatBytes } from "../src/components/ArchiveAndStorageCard";
import { SourcesAndRulesView } from "../src/components/SourcesAndRulesView";
import type {
  ArchiveInfo,
  CompactStorageResult,
  ExportArchiveResult,
  SourceInfo,
  StorageDoctorReport,
} from "../src/types";
import type { Mutate } from "../src/useProjects";

vi.mock("../src/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/api")>();
  return {
    ...actual,
    fetchSources: vi.fn(),
    fetchRules: vi.fn(),
    setSourceEnabled: vi.fn(),
    upsertRule: vi.fn(),
    deleteRule: vi.fn(),
    fetchArchiveInfo: vi.fn(),
    exportArchive: vi.fn(),
    fetchStorageDoctor: vi.fn(),
    compactStorage: vi.fn(),
  };
});

const adaptedSource: SourceInfo = {
  source_key: "dsh:default",
  tool: "dsh",
  instance_name: "default",
  display_name: "DSH",
  path: "C:/Users/test/.dsh",
  exists: true,
  enabled: false,
  last_sync_at_ms: null,
  last_status: "ready",
  last_error: null,
  session_count: 12,
  adapted: true,
  status_hint: "",
  detected_reason: "",
};

const unadaptedSource: SourceInfo = {
  source_key: "cursor:default",
  tool: "cursor",
  instance_name: "default",
  display_name: "Cursor",
  path: "C:/Users/test/.cursor",
  exists: true,
  enabled: false,
  last_sync_at_ms: null,
  last_status: "detected_unadapted",
  last_error: null,
  session_count: 0,
  adapted: false,
  status_hint: "detected_unadapted",
  detected_reason: "已发现 Cursor 存储目录，适配器尚未支持",
};

const archive: ArchiveInfo = {
  archive_dir: "D:/didwhat/archive",
  exists: true,
  manifest_present: true,
  last_export_at_ms: 1700000000000,
  session_count: 4,
  report_count: 2,
  total_bytes: 2048,
  index_path: "D:/didwhat/archive/INDEX.md",
  manifest_path: "D:/didwhat/archive/manifest.json",
  sources_included: ["dsh:default"],
  sources_excluded: ["cursor:default"],
};

const exportResult: ExportArchiveResult = {
  archive_dir: archive.archive_dir,
  index_path: archive.index_path,
  manifest_path: archive.manifest_path,
  mode: "incremental",
  sessions_total: 9,
  sessions_written: 3,
  sessions_skipped: 6,
  sessions_removed: 1,
  reports_total: 4,
  reports_written: 2,
  reports_skipped: 2,
  reports_removed: 1,
  index_written: true,
  total_bytes: 4096,
  duration_ms: 1234,
};

const doctor: StorageDoctorReport = {
  db_path: "D:/didwhat/didwhat.db",
  db_bytes: 1048576,
  wal_bytes: 2048,
  page_size: 4096,
  page_count: 256,
  freelist_count: 3,
  freelist_bytes: 12288,
  schema_version: 7,
  table_counts: { sessions: 5 },
  largest_messages_bytes: [],
  backup_files: [{ path: "D:/didwhat/didwhat.db.bak", bytes: 1024 }],
  stale_snapshots: { dir: "C:/Temp/didwhat-source-snapshots", count: 2, bytes: 3072 },
  archive: { dir: archive.archive_dir, exists: true, file_count: 4, bytes: 2048 },
  recommendations: ["Reclaim free pages with VACUUM."],
};

const compactResult: CompactStorageResult = {
  before_bytes: 1050624,
  after_bytes: 1032192,
  reclaimed_bytes: 18432,
  cleaned_snapshots: 2,
  vacuumed: true,
  wal_checkpointed: true,
};

let renderer: ReactTestRenderer | undefined;
const text = () => JSON.stringify(renderer!.toJSON());
const nodeText = (node: unknown): string =>
  typeof node === "string"
    ? node
    : Array.isArray(node)
      ? node.map(nodeText).join("")
      : node && typeof node === "object" && "children" in node
        ? nodeText((node as { children?: unknown }).children)
        : "";
const button = (label: string) =>
  renderer!.root.findAllByType("button").find((node) => nodeText(node).includes(label))!;
const switches = () => renderer!.root.findAllByProps({ role: "switch" });

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(fetchRules).mockResolvedValue({ rules: [] });
  vi.mocked(fetchArchiveInfo).mockResolvedValue(archive);
  vi.mocked(fetchStorageDoctor).mockResolvedValue(doctor);
});

afterEach(() => {
  if (renderer) act(() => renderer!.unmount());
  renderer = undefined;
  vi.unstubAllGlobals();
});

it("toggles an adapted source, refreshes sources, and shows server rejection inline", async () => {
  vi.mocked(fetchSources)
    .mockResolvedValueOnce({ sources: [{ ...adaptedSource, enabled: false }, unadaptedSource] })
    .mockResolvedValueOnce({ sources: [{ ...adaptedSource, enabled: true }, unadaptedSource] });
  vi.mocked(setSourceEnabled).mockResolvedValueOnce({ ok: true, source: { ...adaptedSource, enabled: true } });
  const mutate: Mutate = (action) => action();
  await act(async () => {
    renderer = create(createElement(SourcesAndRulesView, { mutate, busy: false }));
  });
  expect(text()).toContain("已适配 1 · 已启用 0 · 待适配发现 1");
  const toggle = switches().find((node) => String(node.props["aria-label"]).includes("dsh:default"))!;
  expect(toggle.props["aria-checked"]).toBe(false);
  await act(async () => {
    await toggle.props.onClick();
  });
  expect(setSourceEnabled).toHaveBeenCalledWith("dsh:default", true);
  expect(fetchSources).toHaveBeenCalledTimes(2);
  const refreshed = switches().find((node) => String(node.props["aria-label"]).includes("dsh:default"))!;
  expect(refreshed.props["aria-checked"]).toBe(true);

  vi.mocked(setSourceEnabled).mockRejectedValueOnce(new Error("HTTP 400: 父工具 codex 已禁用，无法启用 codex:default"));
  await act(async () => {
    await refreshed.props.onClick();
  });
  expect(text()).toContain("父工具 codex 已禁用");
  expect(renderer!.root.findAllByProps({ role: "alert" }).length).toBeGreaterThan(0);
});

it("renders unadapted discovered sources with reason and a disabled toggle", async () => {
  vi.mocked(fetchSources).mockResolvedValue({ sources: [adaptedSource, unadaptedSource] });
  const mutate: Mutate = (action) => action();
  await act(async () => {
    renderer = create(createElement(SourcesAndRulesView, { mutate, busy: false }));
  });
  expect(text()).toContain("已发现（暂未适配）");
  expect(text()).toContain(unadaptedSource.detected_reason!);
  expect(text()).toContain(unadaptedSource.path);
  const toggle = switches().find((node) => String(node.props["aria-label"]).includes("cursor:default"))!;
  expect(toggle.props.disabled).toBe(true);
  expect(toggle.props["aria-checked"]).toBe(false);
  await act(async () => {
    toggle.props.onClick?.();
  });
  expect(setSourceEnabled).not.toHaveBeenCalled();
});

it("shows archive paths and runs incremental and full exports with result stats", async () => {
  vi.mocked(exportArchive)
    .mockResolvedValueOnce({ ...exportResult, mode: "incremental" })
    .mockResolvedValueOnce({
      ...exportResult,
      mode: "full",
      sessions_written: 9,
      sessions_skipped: 0,
      sessions_removed: 2,
      reports_written: 4,
      reports_skipped: 0,
      reports_removed: 1,
      total_bytes: 6144,
      duration_ms: 987,
    });
  await act(async () => {
    renderer = create(createElement(ArchiveAndStorageCard, { busy: false }));
  });
  expect(text()).toContain(archive.archive_dir);
  expect(text()).toContain(archive.index_path);
  expect(text()).toContain(formatBytes(archive.total_bytes));

  await act(async () => {
    await button("增量更新汇总文档").props.onClick();
  });
  expect(exportArchive).toHaveBeenNthCalledWith(1, { full: false });
  expect(text()).toContain("会话写入 3 · 跳过 6 · 移除 1");
  expect(text()).toContain("报告写入 2 · 跳过 2 · 移除 1");
  expect(text()).toContain("1234 ms");

  await act(async () => {
    await button("全量重建归档").props.onClick();
  });
  expect(exportArchive).toHaveBeenNthCalledWith(2, { full: true });
  expect(text()).toContain("会话写入 9 · 跳过 0 · 移除 2");
  expect(text()).toContain("987 ms");
});

it("renders storage doctor sizes and compacts only on explicit click", async () => {
  vi.mocked(compactStorage).mockResolvedValue(compactResult);
  await act(async () => {
    renderer = create(createElement(ArchiveAndStorageCard, { busy: false }));
  });
  expect(compactStorage).not.toHaveBeenCalled();
  const initialText = text();
  expect(initialText).toContain(formatBytes(doctor.db_bytes));
  expect(initialText).toContain(formatBytes(doctor.wal_bytes));
  expect(initialText).toContain(formatBytes(doctor.freelist_bytes));
  expect(initialText).toContain(`v${doctor.schema_version}`);
  expect(initialText).toContain(doctor.backup_files[0].path);
  expect(initialText).toContain(formatBytes(doctor.stale_snapshots.bytes));
  expect(initialText).toContain(doctor.recommendations[0]);

  await act(async () => {
    await button("刷新体检").props.onClick();
  });
  expect(fetchStorageDoctor).toHaveBeenCalledTimes(2);

  await act(async () => {
    await button("清理临时快照并压缩").props.onClick();
  });
  expect(compactStorage).toHaveBeenCalledWith({ clean_temp: true, vacuum: true });
  expect(text()).toContain(formatBytes(compactResult.reclaimed_bytes));
  expect(text()).toContain(String(compactResult.reclaimed_bytes));
  expect(text()).toContain(`清理临时快照 ${compactResult.cleaned_snapshots} 个`);
  expect(fetchStorageDoctor).toHaveBeenCalledTimes(3);
});

it("sends source toggle and archive/storage requests to the expected endpoints", async () => {
  const actual = await vi.importActual<typeof import("../src/api")>("../src/api");
  const fetchMock = vi.fn(async (url: string) => {
    const body = url.startsWith("/api/sources/")
      ? { ok: true, source: adaptedSource }
      : url.startsWith("/api/archive/export")
        ? exportResult
        : url.startsWith("/api/storage/compact")
          ? compactResult
          : url.startsWith("/api/storage/doctor")
            ? doctor
            : archive;
    return new Response(JSON.stringify(body), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  await actual.setSourceEnabled("codex:default", true);
  expect(fetchMock).toHaveBeenLastCalledWith(
    "/api/sources/codex%3Adefault",
    expect.objectContaining({ method: "PATCH", body: JSON.stringify({ enabled: true }) }),
  );
  await actual.fetchArchiveInfo("D:/out");
  expect(fetchMock).toHaveBeenLastCalledWith("/api/archive?output_dir=D%3A%2Fout", expect.any(Object));
  await actual.exportArchive({ full: false });
  expect(fetchMock).toHaveBeenLastCalledWith(
    "/api/archive/export",
    expect.objectContaining({ method: "POST", body: JSON.stringify({ full: false }) }),
  );
  await actual.fetchStorageDoctor("D:/out");
  expect(fetchMock).toHaveBeenLastCalledWith("/api/storage/doctor?output_dir=D%3A%2Fout", expect.any(Object));
  await actual.compactStorage({ clean_temp: true, vacuum: true });
  expect(fetchMock).toHaveBeenLastCalledWith(
    "/api/storage/compact",
    expect.objectContaining({ method: "POST", body: JSON.stringify({ clean_temp: true, vacuum: true }) }),
  );
});

it("labels delete-rule buttons by rule id", async () => {
  vi.mocked(fetchSources).mockResolvedValue({ sources: [adaptedSource] });
  vi.mocked(fetchRules).mockResolvedValue({
    rules: [{
      id: 7,
      pattern: "/path/to/project",
      match_type: "path_prefix",
      project_name: "核心平台",
      priority: 100,
      enabled: true,
    }],
  });
  const mutate: Mutate = (action) => action();
  await act(async () => {
    renderer = create(createElement(SourcesAndRulesView, { mutate, busy: false }));
  });
  const deleteButton = renderer!.root.findAllByProps({ "aria-label": "删除规则 #7" });
  expect(deleteButton).toHaveLength(1);
});

it("skips source refresh and state updates when a toggle resolves after unmount", async () => {
  let resolveToggle!: (value: { ok: boolean; source: SourceInfo }) => void;
  vi.mocked(fetchSources).mockResolvedValue({ sources: [adaptedSource] });
  vi.mocked(setSourceEnabled).mockImplementation(
    () => new Promise((resolve) => { resolveToggle = resolve; }),
  );
  const mutate: Mutate = (action) => action();
  await act(async () => {
    renderer = create(createElement(SourcesAndRulesView, { mutate, busy: false }));
  });
  const toggle = switches().find((node) => String(node.props["aria-label"]).includes("dsh:default"))!;
  act(() => { toggle.props.onClick(); });
  act(() => renderer!.unmount());
  renderer = undefined;
  await act(async () => {
    resolveToggle({ ok: true, source: { ...adaptedSource, enabled: true } });
    await Promise.resolve();
  });
  expect(fetchSources).toHaveBeenCalledTimes(1);
});

it("skips export follow-up refresh when export resolves after unmount", async () => {
  let resolveExport!: (value: ExportArchiveResult) => void;
  vi.mocked(exportArchive).mockImplementation(
    () => new Promise((resolve) => { resolveExport = resolve; }),
  );
  await act(async () => {
    renderer = create(createElement(ArchiveAndStorageCard, { busy: false }));
  });
  expect(fetchArchiveInfo).toHaveBeenCalledTimes(1);
  act(() => { button("增量更新汇总文档").props.onClick(); });
  act(() => renderer!.unmount());
  renderer = undefined;
  await act(async () => {
    resolveExport(exportResult);
    await Promise.resolve();
  });
  expect(fetchArchiveInfo).toHaveBeenCalledTimes(1);
});

it("skips compact follow-up doctor refresh when compaction resolves after unmount", async () => {
  let resolveCompact!: (value: CompactStorageResult) => void;
  vi.mocked(compactStorage).mockImplementation(
    () => new Promise((resolve) => { resolveCompact = resolve; }),
  );
  await act(async () => {
    renderer = create(createElement(ArchiveAndStorageCard, { busy: false }));
  });
  expect(fetchStorageDoctor).toHaveBeenCalledTimes(1);
  act(() => { button("清理临时快照并压缩").props.onClick(); });
  act(() => renderer!.unmount());
  renderer = undefined;
  await act(async () => {
    resolveCompact(compactResult);
    await Promise.resolve();
  });
  expect(fetchStorageDoctor).toHaveBeenCalledTimes(1);
});
