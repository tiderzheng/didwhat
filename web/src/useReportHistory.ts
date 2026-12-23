import { useEffect, useState } from "react";
import { fetchReportJobs, fetchReports } from "./reportApi";
import type { HistoryScope, ReportJob, ReportSummary } from "./reportTypes";

export function useReportHistory(active: boolean, scope: HistoryScope, refresh: string) {
  const key = JSON.stringify([scope, refresh]);
  const valid = !!scope.date_from && !!scope.date_to;
  const [state, setState] = useState<{ key: string; reports: ReportSummary[]; jobs: ReportJob[]; errors: Record<string, string>; pending: number }>({
    key: "", reports: [], jobs: [], errors: {}, pending: 0,
  });
  useEffect(() => {
    if (!active || !valid) return;
    const abort = new AbortController();
    setState({ key, reports: [], jobs: [], errors: {}, pending: 2 });
    fetchReports(scope.date_from, scope.date_to, abort.signal, scope)
      .then((reports) => {
        if (abort.signal.aborted) return;
        setState((s) => ({ ...s, reports: reports.reports.filter((r) => r.date_from === scope.date_from && r.date_to === scope.date_to && r.timezone === scope.timezone), pending: s.pending - 1 }));
      }).catch((cause) => { if (!abort.signal.aborted) setState((s) => ({ ...s, errors: { ...s.errors, reports: "草稿：" + String(cause) }, pending: s.pending - 1 })); });
    fetchReportJobs(abort.signal, scope)
      .then((jobs) => {
        if (abort.signal.aborted) return;
        setState((s) => ({ ...s, jobs: jobs.jobs.filter((j) => j.selection?.date_from === scope.date_from && j.selection.date_to === scope.date_to && j.selection.timezone === scope.timezone &&
          (j.selection.source || "") === scope.source && (j.selection.search || "") === scope.search), pending: s.pending - 1 }));
      }).catch((cause) => { if (!abort.signal.aborted) setState((s) => ({ ...s, errors: { ...s.errors, jobs: "任务：" + String(cause) }, pending: s.pending - 1 })); });
    return () => abort.abort();
  }, [active, valid, key]);
  const ready = state.key === key;
  return { reports: ready ? state.reports : [], jobs: ready ? state.jobs : [], error: ready ? Object.values(state.errors).join("；") || null : null,
    loading: active && valid && (!ready || state.pending > 0) };
}
