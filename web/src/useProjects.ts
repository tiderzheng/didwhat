import { useCallback, useEffect, useRef, useState } from "react";
import { fetchProjects, type ProjectQuery } from "./api";
import type { ProjectsResponse } from "./types";

export type Mutate = <T>(action: () => Promise<T>) => Promise<T>;

export function useProjects(params: ProjectQuery | null) {
  const key = JSON.stringify(params);
  const latest = useRef({ params, key });
  latest.current = { params, key };
  const generation = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const writing = useRef(false);
  const [snapshot, setSnapshot] = useState<{ key: string; data: ProjectsResponse } | null>(null);
  const [loading, setLoading] = useState(false);
  const [mutating, setMutating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const request = latest.current;
    const id = ++generation.current;
    controller.current?.abort();
    setError(null);
    if (!request.params) { setSnapshot(null); setLoading(false); return; }
    const abort = new AbortController();
    controller.current = abort;
    setLoading(true);
    try {
      const data = await fetchProjects(request.params, abort.signal);
      if (id === generation.current && request.key === latest.current.key) setSnapshot({ key: request.key, data });
    } catch (cause) {
      if (id === generation.current && !abort.signal.aborted) setError(String(cause));
    } finally {
      if (id === generation.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => { generation.current++; controller.current?.abort(); };
  }, [key, refresh]);

  const mutate = useCallback(async <T,>(action: () => Promise<T>): Promise<T> => {
    if (writing.current) throw new Error("正在保存，请稍候再操作");
    writing.current = true;
    setMutating(true);
    generation.current++;
    controller.current?.abort();
    setError(null);
    try {
      const result = await action();
      await refresh(); // Reads the latest selection, not the selection captured before the mutation.
      return result;
    } catch (cause) {
      setError(String(cause));
      throw cause;
    } finally {
      writing.current = false;
      setMutating(false);
    }
  }, [refresh]);

  const data = snapshot?.key === key ? snapshot.data : null;
  return { data, loading, mutating, error, refresh, mutate,
    ready: !!params && !!data && !loading && !mutating && !error };
}
