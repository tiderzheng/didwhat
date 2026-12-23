from __future__ import annotations

from pathlib import Path
import json
from typing import Any, Iterator

from didwhat.adapters.base import (
    BaseAdapter,
    CursorGetter,
    CursorSetter,
    clean_title,
    parse_timestamp_ms,
    safe_json_loads,
)
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.usage_metrics import UsageCollector
from didwhat.source_io import SourceReadError, sqlite_revision


DRIZZLE_PARSE_VERSION = 1


def _session_fingerprint(row: dict[str, Any]) -> str:
    def default(value: Any) -> str:
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).hex()
        return str(value)

    return json.dumps(
        row,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=default,
    )


class _DrizzleSessionDbAdapter(BaseAdapter):
    """Shared read-only adapter for OpenCode and zCode (which share the Drizzle session/message/part schema)."""

    db_rel_path: str = "opencode.db"

    def _get_db_path(self) -> Path:
        return self.root / self.db_rel_path

    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        db_path = self._get_db_path()
        if not db_path.is_file():
            return

        revision = sqlite_revision(db_path)
        if self.unchanged("database", revision, full_sync):
            return
        conn = self.open_db(db_path)
        revision = self.snapshot_revisions[str(db_path)]
        try:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "session" not in tables:
                raise SourceReadError(f"Unsupported {self.tool_name} database schema: {db_path}")

            has_project = "project" in tables
            has_message = "message" in tables
            has_part = "part" in tables
            has_tool_usage = "tool_usage" in tables

            proj_map: dict[str, dict[str, Any]] = {}
            if has_project:
                for pr in conn.execute("SELECT * FROM project").fetchall():
                    d = dict(pr)
                    proj_map[str(d.get("id"))] = d

            sess_cols = {r[1] for r in conn.execute("PRAGMA table_info(session)").fetchall()}
            order_col = "time_updated" if "time_updated" in sess_cols else "time_created"
            rows = conn.execute(f"SELECT * FROM session ORDER BY {order_col} ASC").fetchall()

            # At most three grouped queries build per-session fingerprints; never N+1 per session.
            msg_agg: dict[str, list[int]] = {}
            if has_message:
                for r in conn.execute(
                    "SELECT session_id, COUNT(*), COALESCE(MAX(time_created), 0) FROM message GROUP BY session_id"
                ).fetchall():
                    msg_agg[str(r[0])] = [int(r[1] or 0), int(r[2] or 0)]

            part_agg: dict[str, list[int]] = {}
            part_cols: set[str] = set()
            if has_part:
                part_cols = {r[1] for r in conn.execute("PRAGMA table_info(part)").fetchall()}
                if "session_id" in part_cols:
                    part_max = "COALESCE(MAX(time_created), 0)" if "time_created" in part_cols else "0"
                    for r in conn.execute(
                        f"SELECT session_id, COUNT(*), {part_max} FROM part GROUP BY session_id"
                    ).fetchall():
                        part_agg[str(r[0])] = [int(r[1] or 0), int(r[2] or 0)]

            tu_agg: dict[str, list[int]] = {}
            if has_tool_usage:
                for r in conn.execute(
                    """
                    SELECT session_id, COUNT(*),
                           COALESCE(SUM(CASE WHEN status='error' OR (exit_code IS NOT NULL AND exit_code != 0) THEN 1 ELSE 0 END), 0),
                           COALESCE(SUM(COALESCE(retry_count, 0)), 0)
                    FROM tool_usage GROUP BY session_id
                    """
                ).fetchall():
                    tu_agg[str(r[0])] = [int(r[1] or 0), int(r[2] or 0), int(r[3] or 0)]

            # Physical row deletion cannot be observed without a cursor-listing hook; only
            # rows carrying time_deleted are actively removed instead of silently left behind.
            seen_item_keys: set[str] = set()
            for srow in rows:
                sd = dict(srow)
                sid = str(sd["id"])
                updated_ms = parse_timestamp_ms(sd.get("time_updated") or sd.get("time_created"))
                created_ms = parse_timestamp_ms(sd.get("time_created") or updated_ms)
                item_key = f"session:{sid}"
                seen_item_keys.add(item_key)
                sd_fingerprint = _session_fingerprint(sd)

                if sd.get("time_deleted"):
                    deleted_rev = json.dumps(
                        [DRIZZLE_PARSE_VERSION, sd_fingerprint, "deleted"],
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    if self.unchanged(item_key, deleted_rev, full_sync):
                        continue
                    self.mark_deleted(sid)
                    self.acknowledge(set_cursor, item_key, 0, 0, updated_ms, deleted_rev)
                    continue

                session_rev = json.dumps(
                    [
                        DRIZZLE_PARSE_VERSION,
                        sd_fingerprint,
                        msg_agg.get(sid, [0, 0]),
                        part_agg.get(sid, [0, 0]),
                        tu_agg.get(sid, [0, 0, 0]),
                    ],
                    sort_keys=True,
                    separators=(",", ":"),
                )
                if self.unchanged(item_key, session_rev, full_sync):
                    continue

                cwd = sd.get("directory")
                if not cwd and sd.get("project_id") in proj_map:
                    cwd = proj_map[str(sd["project_id"])].get("worktree")

                title = str(sd.get("title") or "")
                model = sd.get("model")
                tokens_used = int(sd.get("tokens_input") or 0) + int(sd.get("tokens_output") or 0)
                has_session_tokens = tokens_used > 0

                friction = FrictionSignals(
                    files_changed=int(sd.get("summary_files") or 0),
                    additions=int(sd.get("summary_additions") or 0),
                    deletions=int(sd.get("summary_deletions") or 0),
                )

                # Load messages & parts for this changed session only.
                messages: list[NormalizedMessage] = []
                first_user = ""
                turn_count = 0
                tool_call_count = 0
                meter = UsageCollector()

                if has_message:
                    msg_rows = conn.execute(
                        "SELECT id, time_created, data FROM message WHERE session_id=? ORDER BY time_created ASC",
                        (sid,),
                    ).fetchall()

                    parts_by_msg: dict[str, list[dict[str, Any]]] = {}
                    if (
                        has_part
                        and msg_rows
                        and {"message_id", "session_id", "data"} <= part_cols
                    ):
                        part_order = "time_created" if "time_created" in part_cols else "rowid"
                        part_rows = conn.execute(
                            f"SELECT message_id, data FROM part WHERE session_id=? ORDER BY {part_order} ASC",
                            (sid,),
                        ).fetchall()
                        for pr in part_rows:
                            pd = safe_json_loads(pr["data"])
                            if isinstance(pd, dict):
                                parts_by_msg.setdefault(str(pr["message_id"]), []).append(pd)

                    seq = 0
                    for mr in msg_rows:
                        mid = str(mr["id"])
                        mdata = safe_json_loads(mr["data"]) or {}
                        role = str(mdata.get("role") or "assistant")
                        m_ts = parse_timestamp_ms(mr["time_created"] or (mdata.get("time") or {}).get("created"))
                        completed_ms = parse_timestamp_ms((mdata.get("time") or {}).get("completed")) if role == "assistant" else 0
                        if role == "assistant":
                            model_data = mdata.get("model") if isinstance(mdata.get("model"), dict) else {}
                            selected_model = mdata.get("modelID") or model_data.get("modelID")
                            meter.add(mid, completed_ms or m_ts, selected_model, mdata.get("tokens"), "opencode", failed=bool(mdata.get("error")))
                        if not model:
                            if mdata.get("modelID"):
                                model = str(mdata["modelID"])
                            elif isinstance(mdata.get("model"), dict) and mdata["model"].get("modelID"):
                                model = str(mdata["model"]["modelID"])
                        if not has_session_tokens and isinstance(mdata.get("tokens"), dict):
                            tk = mdata["tokens"]
                            tokens_used += int(tk.get("input") or 0) + int(tk.get("output") or 0)

                        err_obj = mdata.get("error")
                        if err_obj:
                            friction.retry_count += 1
                            err_name = err_obj.get("name") if isinstance(err_obj, dict) else str(err_obj)
                            err_msg = ""
                            if isinstance(err_obj, dict) and isinstance(err_obj.get("data"), dict):
                                err_msg = str(err_obj["data"].get("message") or "")
                            if len(friction.highlights) < 12:
                                friction.highlights.append(clean_title(f"{err_name}: {err_msg}", 140))

                        text_chunks: list[str] = []
                        for pd in parts_by_msg.get(mid, []):
                            pt = pd.get("type")
                            if pt == "text" and pd.get("text"):
                                text_chunks.append(str(pd["text"]).strip())
                            elif pt == "tool":
                                tool_call_count += 1
                                state = pd.get("state") if isinstance(pd.get("state"), dict) else {}
                                time_info = state.get("time") if isinstance(state.get("time"), dict) else {}
                                status = str(state.get("status") or pd.get("status") or "")
                                tname = str(pd.get("tool") or pd.get("name") or "tool")
                                seq += 1
                                messages.append(NormalizedMessage(seq=seq, role="tool", content=json.dumps(state.get("input") or {}, ensure_ascii=False),
                                    timestamp_ms=parse_timestamp_ms(time_info.get("start")) or m_ts or None,
                                    tool_name=tname, meta={"event": "tool_call"}))
                                if status in {"completed", "error"} or state.get("output") or state.get("error"):
                                    seq += 1
                                    result = state.get("output") or state.get("error") or ""
                                    messages.append(NormalizedMessage(seq=seq, role="tool", content=result if isinstance(result, str) else json.dumps(result, ensure_ascii=False),
                                        timestamp_ms=parse_timestamp_ms(time_info.get("end")) or None,
                                        tool_name=tname, is_error=status == "error" or bool(state.get("error")),
                                        meta={"event": "tool_result", "status": status}))
                                if status == "error" or state.get("error"):
                                    friction.tool_error_count += 1
                                    if len(friction.highlights) < 12:
                                        friction.highlights.append(
                                            clean_title(f"[{tname}] {state.get('error') or 'failed'}", 140)
                                        )
                            elif pt == "patch":
                                friction.diff_count += 1

                        body = "\n".join(c for c in text_chunks if c).strip()
                        if role == "user" and body:
                            turn_count += 1
                            if not first_user:
                                first_user = body[:500]
                        if body:
                            seq += 1
                            messages.append(
                                NormalizedMessage(
                                    seq=seq,
                                    role=role if role in ("user", "assistant", "system") else "assistant",
                                    content=body,
                                    timestamp_ms=completed_ms or m_ts or None,
                                    meta={"created_at_ms": m_ts, "timestamp_kind": "completed" if completed_ms else "created"},
                                )
                            )

                # zCode-specific rich tool_usage friction telemetry
                if has_tool_usage:
                    tu_total, tu_errs, tu_retries = tu_agg.get(sid, [0, 0, 0])
                    tool_call_count = max(tool_call_count, int(tu_total))
                    friction.tool_error_count = max(friction.tool_error_count, int(tu_errs))
                    friction.retry_count = max(friction.retry_count, int(tu_retries))
                    err_samples = conn.execute(
                        """
                        SELECT tool_name, error_message FROM tool_usage
                        WHERE session_id=? AND error_message IS NOT NULL AND error_message != ''
                        LIMIT 5
                        """,
                        (sid,),
                    ).fetchall()
                    for es in err_samples:
                        if len(friction.highlights) < 12:
                            friction.highlights.append(
                                clean_title(f"[{es['tool_name']}] {es['error_message']}", 140)
                            )

                if not messages and not title and not first_user:
                    self.acknowledge(set_cursor, item_key, 0, 0, updated_ms, session_rev)
                    continue

                # Skip pure subagent child sessions unless they have real user prompt, or tag them
                meta: dict[str, Any] = {}
                if sd.get("parent_id"):
                    meta["parent_session_id"] = str(sd["parent_id"])
                    meta["is_subagent"] = True
                if sd.get("last_outcome"):
                    meta["last_outcome"] = str(sd["last_outcome"])

                yield NormalizedSession(
                    source_tool=self.tool_name,
                    instance_name=self.descriptor.instance_name,
                    native_session_id=sid,
                    started_at_ms=created_ms,
                    ended_at_ms=max(updated_ms, created_ms, *(m.timestamp_ms or 0 for m in messages)),
                    cwd=str(cwd) if cwd else None,
                    title=clean_title(title or first_user or f"{self.tool_name} {sid[:8]}"),
                    first_user_prompt=clean_title(first_user, 500),
                    summary=clean_title(title or first_user, 240),
                    model=str(model) if model else None,
                    turn_count=turn_count,
                    tool_call_count=tool_call_count,
                    tokens_used=tokens_used,
                    raw_ref=f"{db_path}:session:{sid}",
                    linked_ids=[f"{self.tool_name}:{sid}", f"id:{sid}"],
                    messages=messages,
                    friction=friction,
                    meta=meta,
                    usage_events=list(meter.events.values()),
                )
                self.acknowledge(set_cursor, item_key, 0, 0, updated_ms, session_rev)
            if self._list_items is not None:
                for old_key in self._list_items():
                    if old_key not in seen_item_keys:
                        self.mark_deleted(old_key.removeprefix("session:"))
            self.acknowledge(set_cursor, "database", 0, 0, 0, revision)
        finally:
            conn.close()


class OpenCodeAdapter(_DrizzleSessionDbAdapter):
    tool_name = "opencode"
    db_rel_path = "opencode.db"


class ZCodeAdapter(_DrizzleSessionDbAdapter):
    tool_name = "zcode"
    db_rel_path = "cli/db/db.sqlite"
