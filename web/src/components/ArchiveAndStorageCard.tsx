import { useCallback, useEffect, useRef, useState } from "react";
import {
  Archive,
  CheckCircle2,
  Copy,
  FileText,
  HardDrive,
  LoaderCircle,
  RefreshCw,
  ShieldCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import {
  compactStorage,
  exportArchive,
  fetchArchiveInfo,
  fetchStorageDoctor,
} from "../api";
import type {
  ArchiveInfo,
  CompactStorageResult,
  ExportArchiveResult,
  StorageDoctorReport,
} from "../types";

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  const rounded = value >= 100 ? Math.round(value).toString() : value.toFixed(1).replace(/\.0$/, "");
  return `${rounded} ${units[index]}`;
}

const secondaryButton =
  "inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50";
const primaryButton =
  "inline-flex items-center justify-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50";

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2.5">
      <p className="text-[11px] text-slate-500">{label}</p>
      <p className="mt-0.5 break-words text-sm font-semibold text-slate-900">{value}</p>
    </div>
  );
}

function SourcePills({ title, sources, tone }: { title: string; sources: string[]; tone: "included" | "excluded" }) {
  return (
    <div>
      <p className="text-[11px] font-medium text-slate-500">{title}</p>
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        {sources.length === 0 ? (
          <span className="text-xs text-slate-400">无</span>
        ) : (
          sources.map((source) => (
            <span
              key={source}
              className={`rounded-md border px-2 py-0.5 font-mono text-[11px] ${
                tone === "included"
                  ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                  : "border-amber-200 bg-amber-50 text-amber-800"
              }`}
            >
              {source}
            </span>
          ))
        )}
      </div>
    </div>
  );
}

export function ArchiveAndStorageCard({ busy }: { busy: boolean }) {
  const [archive, setArchive] = useState<ArchiveInfo | null>(null);
  const [archiveLoading, setArchiveLoading] = useState(true);
  const [archiveError, setArchiveError] = useState<string | null>(null);
  const [exporting, setExporting] = useState<"incremental" | "full" | null>(null);
  const [exportResult, setExportResult] = useState<ExportArchiveResult | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [copyFeedback, setCopyFeedback] = useState<{ text: string; error: boolean } | null>(null);

  const [doctor, setDoctor] = useState<StorageDoctorReport | null>(null);
  const [doctorLoading, setDoctorLoading] = useState(true);
  const [doctorError, setDoctorError] = useState<string | null>(null);
  const [compacting, setCompacting] = useState(false);
  const [compactResult, setCompactResult] = useState<CompactStorageResult | null>(null);
  const [compactError, setCompactError] = useState<string | null>(null);

  const mounted = useRef(true);
  const archiveReqId = useRef(0);
  const doctorReqId = useRef(0);
  const archiveAbort = useRef<AbortController | null>(null);
  const doctorAbort = useRef<AbortController | null>(null);
  const exportReqId = useRef(0);
  const compactReqId = useRef(0);

  const loadArchive = useCallback(async () => {
    if (!mounted.current) return;
    const id = ++archiveReqId.current;
    archiveAbort.current?.abort();
    const abort = new AbortController();
    archiveAbort.current = abort;
    setArchiveLoading(true);
    setArchiveError(null);
    try {
      const info = await fetchArchiveInfo(undefined, abort.signal);
      if (!mounted.current || id !== archiveReqId.current || abort.signal.aborted) return;
      setArchive(info);
    } catch (cause) {
      if (mounted.current && id === archiveReqId.current && !abort.signal.aborted) {
        setArchiveError(String(cause));
      }
    } finally {
      if (mounted.current && id === archiveReqId.current && !abort.signal.aborted) {
        setArchiveLoading(false);
      }
    }
  }, []);

  const loadDoctor = useCallback(async () => {
    if (!mounted.current) return;
    const id = ++doctorReqId.current;
    doctorAbort.current?.abort();
    const abort = new AbortController();
    doctorAbort.current = abort;
    setDoctorLoading(true);
    setDoctorError(null);
    try {
      const report = await fetchStorageDoctor(undefined, abort.signal);
      if (!mounted.current || id !== doctorReqId.current || abort.signal.aborted) return;
      setDoctor(report);
    } catch (cause) {
      if (mounted.current && id === doctorReqId.current && !abort.signal.aborted) {
        setDoctorError(String(cause));
      }
    } finally {
      if (mounted.current && id === doctorReqId.current && !abort.signal.aborted) {
        setDoctorLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void loadArchive();
    void loadDoctor();
    return () => {
      mounted.current = false;
      archiveReqId.current++;
      doctorReqId.current++;
      archiveAbort.current?.abort();
      doctorAbort.current?.abort();
    };
  }, [loadArchive, loadDoctor]);

  const copyPath = async (value: string, label: string) => {
    setCopyFeedback(null);
    try {
      if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
        throw new Error("clipboard unavailable");
      }
      await navigator.clipboard.writeText(value);
      setCopyFeedback({ text: `已复制${label}：${value}`, error: false });
    } catch {
      setCopyFeedback({ text: `复制失败，请手动复制${label}：${value}`, error: true });
    }
  };

  const runExport = async (full: boolean) => {
    if (busy || archiveLoading || exporting) return;
    const id = ++exportReqId.current;
    setExporting(full ? "full" : "incremental");
    setExportError(null);
    setExportResult(null);
    try {
      const result = await exportArchive({ full });
      if (!mounted.current || id !== exportReqId.current) return;
      setExportResult(result);
      await loadArchive();
    } catch (cause) {
      if (mounted.current && id === exportReqId.current) setExportError(String(cause));
    } finally {
      if (mounted.current && id === exportReqId.current) setExporting(null);
    }
  };

  const runCompact = async () => {
    if (busy || compacting) return;
    const id = ++compactReqId.current;
    setCompacting(true);
    setCompactError(null);
    setCompactResult(null);
    try {
      const result = await compactStorage({ clean_temp: true, vacuum: true });
      if (!mounted.current || id !== compactReqId.current) return;
      setCompactResult(result);
      await loadDoctor();
    } catch (cause) {
      if (mounted.current && id === compactReqId.current) setCompactError(String(cause));
    } finally {
      if (mounted.current && id === compactReqId.current) setCompacting(false);
    }
  };

  const archiveBusy = busy || archiveLoading || exporting !== null;
  const compactBusy = busy || compacting;

  return (
    <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex items-center gap-2">
          <Archive className="h-5 w-5 text-slate-700" />
          <h2 className="text-base font-semibold text-slate-900">统一汇总文档目录</h2>
        </div>
        <p className="mt-1 text-sm text-slate-500">
          将已纳入汇报的会话与报告导出为统一的 Markdown 归档，支持增量更新与全量重建。
        </p>

        {archiveError && (
          <div role="alert" className="mt-3 flex items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            <span>{archiveError}</span>
            <button type="button" onClick={() => loadArchive()} disabled={archiveBusy} className="underline disabled:opacity-50">
              重试
            </button>
          </div>
        )}
        {exportError && (
          <div role="alert" className="mt-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            {exportError}
          </div>
        )}

        {!archive && archiveLoading ? (
          <p className="mt-4 flex items-center gap-2 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin" /> 正在读取归档信息...
          </p>
        ) : archive ? (
          <>
            <div className="mt-4 space-y-3 rounded-xl border border-slate-200 bg-slate-50/60 p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="text-[11px] font-medium text-slate-500">归档目录</p>
                  <p className="mt-0.5 break-all font-mono text-xs text-slate-800">{archive.archive_dir}</p>
                </div>
                <button type="button" onClick={() => copyPath(archive.archive_dir, "归档目录")} className={secondaryButton}>
                  <Copy className="h-3.5 w-3.5" /> 复制路径
                </button>
              </div>
              <div className="flex flex-wrap items-start justify-between gap-2 border-t border-slate-200 pt-3">
                <div className="min-w-0">
                  <p className="text-[11px] font-medium text-slate-500">索引文件</p>
                  <p className="mt-0.5 break-all font-mono text-xs text-slate-800">{archive.index_path}</p>
                </div>
                <button type="button" onClick={() => copyPath(archive.index_path, "索引路径")} className={secondaryButton}>
                  <Copy className="h-3.5 w-3.5" /> 复制索引路径
                </button>
              </div>
              {copyFeedback && (
                <p
                  role={copyFeedback.error ? "alert" : "status"}
                  className={`break-all text-xs ${copyFeedback.error ? "text-red-700" : "text-emerald-700"}`}
                >
                  {copyFeedback.text}
                </p>
              )}
            </div>

            <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Metric label="会话文档" value={String(archive.session_count)} />
              <Metric label="报告文档" value={String(archive.report_count)} />
              <Metric label="归档体积" value={formatBytes(archive.total_bytes)} />
              <Metric
                label="目录状态"
                value={archive.exists ? (archive.manifest_present ? "清单已生成" : "待生成清单") : "目录未创建"}
              />
            </div>

            <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <SourcePills title="已包含来源" sources={archive.sources_included} tone="included" />
              <SourcePills title="已排除来源" sources={archive.sources_excluded} tone="excluded" />
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button type="button" onClick={() => runExport(false)} disabled={archiveBusy} className={secondaryButton}>
                {exporting === "incremental" ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                增量更新汇总文档
              </button>
              <button type="button" onClick={() => runExport(true)} disabled={archiveBusy} className={primaryButton}>
                {exporting === "full" ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Archive className="h-3.5 w-3.5" />}
                全量重建归档
              </button>
            </div>

            {exportResult && (
              <div
                role="status"
                className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-800"
              >
                <p className="font-medium">
                  {exportResult.mode === "full" ? "全量归档完成" : "增量归档完成"}
                </p>
                <p className="mt-1">
                  {`会话写入 ${exportResult.sessions_written} · 跳过 ${exportResult.sessions_skipped} · 移除 ${exportResult.sessions_removed}`}
                </p>
                <p className="mt-0.5">
                  {`报告写入 ${exportResult.reports_written} · 跳过 ${exportResult.reports_skipped} · 移除 ${exportResult.reports_removed}`}
                </p>
                <p className="mt-1 text-emerald-700">
                  {`归档体积 ${formatBytes(exportResult.total_bytes)} · 耗时 ${exportResult.duration_ms} ms · 索引${exportResult.index_written ? "已更新" : "无变化"}`}
                </p>
              </div>
            )}
          </>
        ) : null}

        {archiveLoading && archive && (
          <p className="mt-2 flex items-center gap-1.5 text-xs text-slate-400">
            <LoaderCircle className="h-3 w-3 animate-spin" /> 正在刷新归档信息...
          </p>
        )}
      </section>

      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex items-center gap-2">
          <HardDrive className="h-5 w-5 text-slate-700" />
          <h2 className="text-base font-semibold text-slate-900">磁盘空间与卫生</h2>
        </div>
        <p className="mt-1 text-sm text-slate-500">
          只读体检数据库、WAL、临时快照与备份文件；压缩清理仅在手动确认后执行。
        </p>

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button type="button" onClick={() => loadDoctor()} disabled={doctorLoading || busy} className={secondaryButton}>
            {doctorLoading ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            刷新体检
          </button>
          <button type="button" onClick={() => runCompact()} disabled={compactBusy} className={primaryButton}>
            {compacting ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
            清理临时快照并压缩
          </button>
        </div>

        {doctorError && (
          <div role="alert" className="mt-3 flex items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            <span>{doctorError}</span>
            <button type="button" onClick={() => loadDoctor()} disabled={doctorLoading || busy} className="underline disabled:opacity-50">
              重试
            </button>
          </div>
        )}
        {compactError && (
          <div role="alert" className="mt-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            {compactError}
          </div>
        )}

        {compactResult && (
          <div
            role="status"
            className="mt-3 rounded-xl border border-blue-200 bg-blue-50 p-3 text-xs text-blue-800"
            title={`reclaimed_bytes=${compactResult.reclaimed_bytes}; cleaned_snapshots=${compactResult.cleaned_snapshots}; before_bytes=${compactResult.before_bytes}; after_bytes=${compactResult.after_bytes}; vacuumed=${compactResult.vacuumed}; wal_checkpointed=${compactResult.wal_checkpointed}`}
          >
            <p className="flex items-center gap-1.5 font-medium">
              <ShieldCheck className="h-3.5 w-3.5" /> 清理压缩完成
            </p>
            <p className="mt-1">{`回收空间 ${formatBytes(compactResult.reclaimed_bytes)}（${compactResult.reclaimed_bytes} B）`}</p>
            <p className="mt-0.5">{`清理临时快照 ${compactResult.cleaned_snapshots} 个`}</p>
            <p className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
              <span className="inline-flex items-center gap-1">
                {compactResult.vacuumed ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" /> : <XCircle className="h-3.5 w-3.5 text-slate-500" />}
                VACUUM {compactResult.vacuumed ? "已执行" : "未执行"}
              </span>
              <span className="inline-flex items-center gap-1">
                {compactResult.wal_checkpointed ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" /> : <XCircle className="h-3.5 w-3.5 text-slate-500" />}
                WAL 检查点 {compactResult.wal_checkpointed ? "已完成" : "未完成"}
              </span>
            </p>
          </div>
        )}

        {!doctor && doctorLoading ? (
          <p className="mt-4 flex items-center gap-2 text-sm text-slate-500">
            <LoaderCircle className="h-4 w-4 animate-spin" /> 正在读取磁盘体检报告...
          </p>
        ) : doctor ? (
          <>
            <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-3">
              <Metric label="数据库体积" value={formatBytes(doctor.db_bytes)} />
              <Metric label="WAL 体积" value={formatBytes(doctor.wal_bytes)} />
              <Metric label="空闲页空间" value={formatBytes(doctor.freelist_bytes)} />
              <Metric label="归档目录体积" value={formatBytes(doctor.archive.bytes)} />
              <Metric
                label="临时快照"
                value={`${doctor.stale_snapshots.count} 个 · ${formatBytes(doctor.stale_snapshots.bytes)}`}
              />
              <div className="rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2.5">
                <p className="text-[11px] text-slate-500">Schema 版本</p>
                <span className="mt-1 inline-flex rounded-md bg-blue-50 px-2 py-0.5 font-mono text-xs font-semibold text-blue-700">
                  {`v${doctor.schema_version}`}
                </span>
              </div>
            </div>

            <div className="mt-4">
              <p className="text-xs font-semibold text-slate-700">备份文件</p>
              {doctor.backup_files.length === 0 ? (
                <p className="mt-1 text-xs text-slate-400">暂无备份文件</p>
              ) : (
                <ul className="mt-1.5 space-y-1.5">
                  {doctor.backup_files.map((backup) => (
                    <li
                      key={backup.path}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
                    >
                      <span className="break-all font-mono text-slate-600">{backup.path}</span>
                      <span className="shrink-0 font-medium text-slate-800">{formatBytes(backup.bytes)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="mt-4">
              <p className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
                <FileText className="h-3.5 w-3.5" /> 体检建议
              </p>
              {doctor.recommendations.length === 0 ? (
                <p className="mt-1 text-xs text-slate-400">暂无建议</p>
              ) : (
                <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs text-slate-600">
                  {doctor.recommendations.map((item, index) => (
                    <li key={`${index}-${item}`}>{item}</li>
                  ))}
                </ul>
              )}
            </div>
          </>
        ) : null}

        {doctorLoading && doctor && (
          <p className="mt-2 flex items-center gap-1.5 text-xs text-slate-400">
            <LoaderCircle className="h-3 w-3 animate-spin" /> 正在刷新体检报告...
          </p>
        )}
      </section>
    </div>
  );
}
