import { useCallback, useEffect, useRef, useState } from "react";
import { cancelReportJob, fetchReport, fetchReportJob, retryReportJob, pauseReportJob } from "./reportApi";
import type { GeneratedReport, ReportJob, ReportRetryOptions } from "./reportTypes";

const terminal = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

export function useReportJob(selectionKey: string) {
  const latest = useRef(selectionKey);
  latest.current = selectionKey;
  const origin = useRef(selectionKey);
  const guard = useRef(false);
  const sequence = useRef(0);
  const [job, setJob] = useState<ReportJob | null>(null);
  const [result, setResult] = useState<{ key: string; report: GeneratedReport } | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!job || terminal.has(job.state) && job.state !== "succeeded") return;
    const id = job.job_id;
    const current = ++sequence.current;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      let failure = "读取生成进度失败：";
      try {
        const value = await fetchReportJob(id, abort.signal);
        if (abort.signal.aborted || current !== sequence.current) return;
        setJob(value);
        setError(null);
        if (value.state === "succeeded" && value.report_id) {
          if (value.kind !== "simplify") setResult(null);
          failure = "读取草稿失败：";
          const report = await fetchReport(value.report_id, abort.signal);
          if (!abort.signal.aborted && current === sequence.current) setResult({ key: origin.current, report });
        } else if (terminal.has(value.state)) {
          setError(value.error?.message || "生成已停止。");
        } else timer = setTimeout(() => void poll(), 700);
      } catch (cause) {
        if (!abort.signal.aborted && current === sequence.current) setError(failure + String(cause));
      }
    };
    timer = setTimeout(() => void poll(), 150);
    return () => { abort.abort(); clearTimeout(timer); };
  }, [job?.job_id, reload]);

  const start = useCallback(async (action: () => Promise<ReportJob>, keepReport = false, requestKey?: string) => {
    if (guard.current) return;
    guard.current = true;
    setPending(true);
    setError(null);
    origin.current = requestKey || latest.current;
    try {
      const value = await action();
      setJob(value);
      if (!keepReport) setResult(null);
      if (terminal.has(value.state) && value.state !== "succeeded") setError(value.error?.message || "生成已停止。");
    } catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  }, []);

  const load = useCallback(async (id: string) => {
    if (guard.current) return;
    guard.current = true; setPending(true); setError(null);
    sequence.current++; setJob(null);
    const key = latest.current;
    try { const report = await fetchReport(id); setResult({ key, report }); }
    catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  }, []);

  const update = useCallback((report: GeneratedReport) => setResult((value) => value?.report.report_id === report.report_id ? { ...value, report } : value), []);
  const restore = useCallback((value: ReportJob) => { origin.current = latest.current; setJob(value); }, []);
  const cancel = async () => {
    if (!job || guard.current) return;
    guard.current = true; setPending(true);
    try { setJob(await cancelReportJob(job.job_id)); setReload((n) => n + 1); }
    catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };
  const retry = (options?: ReportRetryOptions) => job && start(() => options ? retryReportJob(job.job_id, options) : retryReportJob(job.job_id), job.kind === "rewrite");
  const pause = async () => {
    if (!job || guard.current) return;
    guard.current = true; setPending(true);
    try { setJob(await pauseReportJob(job.job_id)); setReload((n) => n + 1); }
    catch (cause) { setError(String(cause)); }
    finally { guard.current = false; setPending(false); }
  };
  return { job, jobKey: origin.current, result, pending, error, start, load, update, restore, cancel, pause, retry,
    refreshLabel: job?.state === "succeeded" ? "重新读取草稿" : "重新读取任务",
    clearError: () => setError(null), refreshProgress: () => { setError(null); setReload((n) => n + 1); },
    active: !!job && !terminal.has(job.state) || pending };
}
