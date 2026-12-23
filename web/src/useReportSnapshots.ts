import { useEffect, useState } from "react";
import { fetchAllSnapshots } from "./reportApi";
import type { DailySnapshot } from "./reportTypes";

export function useReportSnapshots(active: boolean, dateFrom: string, dateTo: string, timezone: string, reload: number) {
  const key = JSON.stringify([dateFrom, dateTo, timezone]);
  const valid = !!dateFrom && !!dateTo;
  const [state, setState] = useState<{ key: string; snapshots: DailySnapshot[]; loading: boolean; error: string | null }>({
    key: "", snapshots: [], loading: false, error: null,
  });
  useEffect(() => {
    if (!active || !valid) return;
    const abort = new AbortController();
    setState((previous) => ({ key, snapshots: previous.key === key ? previous.snapshots : [], loading: true, error: null }));
    fetchAllSnapshots(dateFrom, dateTo, timezone, abort.signal)
      .then((snapshots) => { if (!abort.signal.aborted) setState({ key, snapshots, loading: false, error: null }); })
      .catch((cause) => { if (!abort.signal.aborted) setState({ key, snapshots: [], loading: false, error: "读取日快照失败：" + String(cause) }); });
    return () => abort.abort();
  }, [active, valid, key, dateFrom, dateTo, timezone, reload]);
  const matches = state.key === key;
  return { snapshots: matches ? state.snapshots : [], error: matches ? state.error : null,
    loading: active && valid && (!matches || state.loading), ready: matches && !state.loading && !state.error };
}
