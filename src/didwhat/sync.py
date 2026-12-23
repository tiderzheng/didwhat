from __future__ import annotations

import inspect
import time
import json
import tempfile
from pathlib import Path
from typing import Iterable

from didwhat.adapters import create_adapter
from didwhat.config import DidWhatConfig, discover_sources
from didwhat.models import SyncSourceResult
from didwhat.project_resolver import ProjectResolver
from didwhat.report_models import ReportError
from didwhat.storage import DidWhatStore
from didwhat.source_filter import matches_source
from didwhat.source_io import cleanup_stale_snapshots


def _delete_hook(store: DidWhatStore, desc) -> object | None:
    """Adapt an optional durable provenance-deletion method to BaseAdapter.mark_deleted."""
    delete_fn = getattr(store, "delete_provenance_session", None)
    if not callable(delete_fn):
        return None
    try:
        params = list(inspect.signature(delete_fn).parameters.values())
    except (TypeError, ValueError):
        params, has_varargs = [], True
    else:
        has_varargs = any(p.kind == p.VAR_POSITIONAL for p in params)
    positional = [
        p for p in params
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]

    def delete_session(native_session_id: str) -> None:
        if has_varargs or len(positional) >= 3 or not positional:
            delete_fn(desc.tool, desc.instance_name, native_session_id)
        elif len(positional) == 2:
            if any("key" in p.name.lower() for p in positional):
                delete_fn(desc.key, native_session_id)
            else:
                delete_fn(desc.tool, native_session_id)
        else:
            delete_fn(native_session_id)
        if hasattr(store, "batch"):
            with store.batch() as conn:
                conn.execute(
                    "DELETE FROM sync_cursors WHERE source_key=? AND item_key=?",
                    (desc.key, f"session:{native_session_id}"),
                )

    return delete_session


def run_sync(
    store: DidWhatStore,
    config: DidWhatConfig,
    source_keys: Iterable[str] | None = None,
    full_sync: bool = False,
    progress=None,
) -> list[SyncSourceResult]:
    with store.sync_lock:
        return _run_sync(store, config, source_keys, full_sync, progress)


def _run_sync(store: DidWhatStore, config: DidWhatConfig, source_keys: Iterable[str] | None,
              full_sync: bool, progress=None) -> list[SyncSourceResult]:
    """Run incremental (or full) read-only sync across discovered harness sources."""
    snapshot_dir = Path(tempfile.gettempdir()) / "didwhat-source-snapshots"
    cleanup_stale_snapshots(snapshot_dir)
    discovered = discover_sources(config)
    wanted = {k.strip().lower() for k in source_keys if k.strip()} if source_keys is not None else None
    if wanted is not None:
        if not wanted:
            raise ValueError("An explicit source selection must not be empty; omit it to sync all sources")
        known = {s.key.lower() for s in discovered} | {s.tool.lower() for s in discovered}
        unknown = wanted - known
        if unknown:
            raise ValueError("Unknown sources: " + ", ".join(sorted(unknown)))

    # Always run Orca last so underlying CLI sessions exist first and Orca enriches/merges them cleanly.
    discovered.sort(key=lambda s: (1 if s.tool == "orca" else 0, s.key))

    rules = store.list_project_rules()
    resolver = ProjectResolver(rules)
    results: list[SyncSourceResult] = []

    selected = [desc for desc in discovered if wanted is None or any(matches_source(source, desc.tool, desc.instance_name) for source in wanted)]
    for source_index, desc in enumerate(selected, 1):

        t0 = time.perf_counter()
        if not desc.enabled:
            store.upsert_source_status(desc, status="disabled")
            results.append(
                SyncSourceResult(
                    source_key=desc.key,
                    tool=desc.tool,
                    instance_name=desc.instance_name,
                    status="skipped",
                    error="Requested source is disabled" if wanted else None,
                )
            )
            continue

        if getattr(desc, "adapted", True) is False:
            store.upsert_source_status(desc, status="unadapted")
            results.append(
                SyncSourceResult(
                    source_key=desc.key,
                    tool=desc.tool,
                    instance_name=desc.instance_name,
                    status="unadapted",
                )
            )
            continue

        if not desc.exists:
            unsupported = desc.extra.get("unsupported_reason")
            status = "unsupported" if unsupported else "missing"
            error = unsupported or ("Requested source is unavailable" if wanted else None)
            store.upsert_source_status(desc, status=status, error=error)
            results.append(
                SyncSourceResult(
                    source_key=desc.key,
                    tool=desc.tool,
                    instance_name=desc.instance_name,
                    status=status,
                    error=error,
                )
            )
            continue

        desc.extra["snapshot_dir"] = str(snapshot_dir)
        adapter = create_adapter(desc)
        if adapter is None:
            results.append(
                SyncSourceResult(
                    source_key=desc.key,
                    tool=desc.tool,
                    instance_name=desc.instance_name,
                    status="skipped",
                    error=f"No adapter registered for {desc.tool}",
                )
            )
            continue
        scanned = 0
        upserted = 0
        merged = 0
        attempted = 0
        write_seconds = resolve_seconds = 0.0
        last_progress = 0.0
        err_msg: str | None = None
        control_error = None
        pending_sessions, cursors, revisions = [], {}, {}

        def emit(force=False):
            nonlocal last_progress
            moment = time.perf_counter()
            if progress is not None and (force or moment - last_progress >= 1):
                progress({"source_key": desc.key, "source_current": source_index, "source_total": len(selected),
                    "sync_scanned": scanned, "sync_upserted": upserted, "sync_skipped": adapter.skipped_items})
                last_progress = moment

        def _get_cursor(item_key: str, sk: str = desc.key) -> tuple[int, int, int] | None:
            return cursors[item_key] if item_key in cursors else store.get_cursor(sk, item_key)

        def _set_cursor(
            item_key: str, mtime_ns: int, size: int, updated_at_ms: int, sk: str = desc.key
        ) -> None:
            cursors[item_key] = (mtime_ns, size, updated_at_ms)

        def get_revision(item):
            return revisions[item] if item in revisions else store.get_revision(desc.key, item)

        def commit():
            nonlocal upserted, merged, attempted, write_seconds, resolve_seconds
            if not pending_sessions and not cursors and not revisions:
                return
            attempted += len(pending_sessions)
            before = time.perf_counter()
            mapped = [(sess, resolver.resolve(cwd=sess.cwd, git_repo=sess.git_repo,
                title=sess.title, first_user_prompt=sess.first_user_prompt)) for sess in pending_sessions]
            resolve_seconds += time.perf_counter() - before
            batch_merged = 0
            before = time.perf_counter()
            try:
                with store.batch():
                    emit(True)  # Check ownership after acquiring the writer, not before waiting for it.
                    for sess, (pk, pn, repo) in mapped:
                        _, was_merged = store.upsert_session(sess, pk, pn, repo)
                        batch_merged += int(was_merged)
                        emit(True)
                    for item, values in cursors.items():
                        store.set_cursor(desc.key, item, *values)
                    for item, revision in revisions.items():
                        store.set_revision(desc.key, item, revision)
                    emit(True)
            finally:
                write_seconds += time.perf_counter() - before
            upserted += len(mapped)
            merged += batch_merged
            pending_sessions.clear(); cursors.clear(); revisions.clear()
            emit()

        adapter.bind_revisions(get_revision, revisions.__setitem__)
        bind_delete = getattr(adapter, "bind_delete", None)
        if callable(bind_delete):
            bind_delete(_delete_hook(store, desc))
        bind_list_items = getattr(adapter, "bind_list_items", None)
        if callable(bind_list_items):
            def _list_items() -> list[str]:
                with store.connection() as conn:
                    return [
                        r[0]
                        for r in conn.execute(
                            "SELECT item_key FROM sync_cursors WHERE source_key=? AND item_key LIKE 'session:%'",
                            (desc.key,),
                        ).fetchall()
                    ]

            bind_list_items(_list_items)
        adapter.bind_commit(commit)
        iterator = None
        started = False

        try:
            emit(True)
            store.upsert_source_status(desc, "syncing")
            started = True
            iterator = adapter.collect(_get_cursor, _set_cursor, full_sync=full_sync)
            for sess in iterator:
                scanned += 1
                pending_sessions.append(sess)
                emit()
            commit()
            status = "ok"
        except Exception as exc:
            status = "partial" if upserted else "error"
            err_msg = f"{type(exc).__name__}: {exc}"
            if isinstance(exc, ReportError):
                control_error = exc
        finally:
            adapter.bind_commit(None)
            unbind_delete = getattr(adapter, "bind_delete", None)
            if callable(unbind_delete):
                unbind_delete(None)
            unbind_list_items = getattr(adapter, "bind_list_items", None)
            if callable(unbind_list_items):
                unbind_list_items(None)
            close = getattr(iterator, "close", None)
            if close is not None:
                close()

        elapsed = int((time.perf_counter() - t0) * 1000)
        if started or control_error is None:
            store.upsert_source_status(desc, status=status, error=err_msg)
        results.append(
            SyncSourceResult(
                source_key=desc.key,
                tool=desc.tool,
                instance_name=desc.instance_name,
                status=status,
                scanned=scanned,
                upserted=upserted,
                merged=merged,
                duration_ms=elapsed,
                error=err_msg,
                attempted_upserted=attempted,
                checked_items=adapter.checked_items,
                skipped_items=adapter.skipped_items,
                collect_ms=max(0, elapsed - int((write_seconds + resolve_seconds) * 1000)),
                resolve_ms=int(resolve_seconds * 1000),
                write_ms=int(write_seconds * 1000),
            )
        )
        if control_error is not None:
            raise control_error
        emit(True)

    return results


def recompute_all_projects(store: DidWhatStore) -> int:
    """Re-apply project mapping rules to all indexed sessions."""
    return recompute_projects(store)


def recompute_projects(store: DidWhatStore, session_uid: str | None = None) -> int:
    """Refresh changed assignments, optionally for one session when clearing its override."""
    rules = store.list_project_rules()
    resolver = ProjectResolver(rules)
    updated = 0

    with store.batch() as conn:
        if session_uid:
            redirect = conn.execute("SELECT session_uid FROM session_uid_redirects WHERE old_uid=?", (session_uid,)).fetchone()
            if redirect:
                session_uid = redirect[0]
        clause, params = (" WHERE session_uid=?", [session_uid]) if session_uid else ("", [])
        rows = conn.execute("SELECT * FROM session_provenance" + clause, params).fetchall()
        affected: set[str] = set()
        before = {r["uid"]: (r["project_id"], r["project_name"]) for r in conn.execute(
            "SELECT uid, project_id, project_name FROM sessions" + (" WHERE uid=?" if session_uid else ""), params)}
        for r in rows:
            payload = json.loads(r["payload_json"])
            pk, pn, repo = resolver.resolve(
                cwd=payload.get("cwd"), git_repo=payload.get("git_repo"),
                title=payload.get("title", ""), first_user_prompt=payload.get("first_user_prompt", ""),
            )
            if (payload.get("project_key"), payload.get("project_name"), payload.get("git_repo")) != (pk, pn, repo):
                payload.update(project_key=pk, project_name=pn, git_repo=repo)
                conn.execute("UPDATE session_provenance SET payload_json=? WHERE source_id=?", (json.dumps(payload, ensure_ascii=False), r["source_id"]))
                affected.add(r["session_uid"])
        for uid in affected:
            store._refresh_session(conn, uid)
            row = conn.execute("SELECT project_id, project_name FROM sessions WHERE uid=?", (uid,)).fetchone()
            updated += before[uid] != tuple(row)

    return updated
