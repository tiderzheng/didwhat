from __future__ import annotations

import re
import hashlib
import json
from pathlib import Path
from typing import Any, Iterator

from didwhat.adapters.base import (
    BaseAdapter,
    CursorGetter,
    CursorSetter,
    clean_title,
    extract_text_from_blocks,
    parse_timestamp_ms,
    safe_json_loads,
)
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.source_io import SourceReadError, sqlite_revision


def _revision_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=lambda item: {"bytes": item.hex()})

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def _extract_native_ids_from_handle(handle: Any, mapped_tool: str) -> list[str]:
    out: list[str] = []

    def _add_val(raw_val: str) -> None:
        v = raw_val.strip()
        if not v:
            return
        # A native file handle's identity is in its basename, never a workspace directory UUID.
        if "/" in v or "\\" in v or v.lower().endswith(".jsonl"):
            stem = Path(v.replace("\\", "/")).name
            for suffix in (".jsonl.zstd", ".jsonl.zst", ".jsonl", ".json"):
                if stem.lower().endswith(suffix):
                    stem = stem[:-len(suffix)]
                    break
            m = _UUID_RE.fullmatch(stem[-36:])
            if m:
                uid = m.group(0)
                out.append(f"{mapped_tool}:{uid}")
            elif mapped_tool == "pi" and "_" in stem:
                tail = stem.rsplit("_", 1)[-1]
                if len(tail) >= 16:
                    out.append(f"{mapped_tool}:{tail}")
            return
        out.append(f"{mapped_tool}:{v}")

    if isinstance(handle, str):
        _add_val(handle)
    elif isinstance(handle, dict):
        for hk in ("nativeId", "sessionId", "threadId", "id", "conversationId", "session_id", "thread_id"):
            hv = handle.get(hk)
            if isinstance(hv, str) and hv.strip():
                _add_val(hv)
    return out


def _parse_orca_workspace_cwd(location: dict[str, Any] | None) -> str | None:
    """Extract local directory path from Orca location.workspaceId.

    Typical format: '<uuid>::<local_path>' or '<uuid>::<local_path>::workspace:<uuid>'.
    """
    if not isinstance(location, dict):
        return None
    ws_id = str(location.get("workspaceId") or "")
    if "::" in ws_id:
        parts = ws_id.split("::")
        if len(parts) >= 2 and parts[1].strip():
            return parts[1].strip()
    return None


def _normalize_provider_tool(provider: str | None) -> str:
    p = (provider or "").strip().lower()
    if p == "antigravity":
        return "agy"
    return p or "orca"


class OrcaAdapter(BaseAdapter):
    """Read-only adapter for Orca's agent-session-domain.db and orchestration.db.

    Emits cross-source `linked_ids` (codex_thread_id, providerHandleChain handles) so
    Orca-hosted sessions seamlessly merge with underlying CLI sessions without double-counting,
    while preserving Orca's conversationName, worktree context, and orchestration tasks.
    """

    tool_name = "orca"

    def _load_orchestration_index(self) -> dict[str, list[dict[str, Any]]]:
        """Map coordinator_orca_session_id / assignee_orca_session_id -> orchestration task summaries."""
        orch_db = self.root / "orchestration.db"
        by_session: dict[str, list[dict[str, Any]]] = {}
        if not orch_db.is_file():
            return by_session

        try:
            conn = self.open_db(orch_db)
            try:
                tables = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "runs" not in tables or "tasks" not in tables:
                    raise SourceReadError(f"Unsupported Orca orchestration schema: {orch_db}")

                run_map = {
                    str(r["id"]): dict(r)
                    for r in conn.execute("SELECT id, objective, coordinator_orca_session_id FROM runs").fetchall()
                }
                for tr in conn.execute("SELECT id, run_id, task_title, display_name, status FROM tasks").fetchall():
                    td = dict(tr)
                    run = run_map.get(str(td.get("run_id")))
                    coord_sid = run.get("coordinator_orca_session_id") if run else None
                    if coord_sid:
                        by_session.setdefault(str(coord_sid), []).append(
                            {
                                "task_id": td.get("id"),
                                "title": td.get("task_title") or td.get("display_name") or "",
                                "status": td.get("status") or "",
                                "objective": (run or {}).get("objective") or "",
                            }
                        )
            finally:
                conn.close()
        except Exception as exc:
            raise SourceReadError(f"Cannot read Orca orchestration: {exc}") from exc
        return by_session

    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        db_path = self.root / "agent-session-domain.db"
        if not db_path.is_file():
            return

        orch_path = self.root / "orchestration.db"
        def revision_now() -> str:
            return json.dumps([sqlite_revision(db_path), sqlite_revision(orch_path) if orch_path.exists() else None])
        revision = revision_now()
        if self.unchanged("database", revision, full_sync):
            return
        orch_index = self._load_orchestration_index()
        conn = self.open_db(db_path)
        revision = json.dumps([self.snapshot_revisions[str(db_path)], self.snapshot_revisions.get(str(orch_path))])
        try:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "agent_session_records" not in tables:
                raise SourceReadError(f"Unsupported Orca session schema: {db_path}")

            has_journal = "journal_items" in tables
            rows = conn.execute("SELECT session_id, record_json FROM agent_session_records").fetchall()

            for row in rows:
                sid = str(row["session_id"])
                rec = safe_json_loads(row["record_json"])
                if not isinstance(rec, dict):
                    raise SourceReadError(f"Invalid Orca session metadata: {sid}")

                created_ms = parse_timestamp_ms(rec.get("createdAt"))
                updated_ms = parse_timestamp_ms(rec.get("updatedAt") or created_ms)
                last_turn = rec.get("lastTurn") if isinstance(rec.get("lastTurn"), dict) else {}
                last_turn_at = parse_timestamp_ms(last_turn.get("at"))
                effective_end = max(created_ms, updated_ms, last_turn_at)

                item_key = f"orca_sess:{sid}"

                provider_raw = str(rec.get("provider") or "")
                mapped_tool = _normalize_provider_tool(provider_raw)
                cwd = _parse_orca_workspace_cwd(rec.get("location"))
                conv_name = str(rec.get("conversationName") or "").strip()

                linked_ids: list[str] = [f"orca:{sid}"]
                # Extract underlying native session IDs from providerHandleChain
                chain = rec.get("providerHandleChain")
                if isinstance(chain, list):
                    for link in chain:
                        if not isinstance(link, dict):
                            continue
                        handle = link.get("handle")
                        link_provider = link.get("provider")
                        if isinstance(handle, dict):
                            link_provider = handle.get("provider") or handle.get("agent") or link_provider
                        linked_ids.extend(_extract_native_ids_from_handle(handle, _normalize_provider_tool(link_provider or provider_raw)))

                messages: list[NormalizedMessage] = []
                friction = FrictionSignals()
                first_user = ""
                turn_count = 0
                tool_call_count = 0
                seq = 0

                j_rows = []
                if has_journal:
                    j_rows = conn.execute(
                        """
                        SELECT kind, message_role, codex_thread_id, prompt, assistant_prose,
                               payload_json, turn_completed_at, queue_failed_outcome
                        FROM journal_items
                        WHERE session_id=? AND COALESCE(hidden, 0) = 0
                        ORDER BY ordinal ASC, sequence ASC
                        """,
                        (sid,),
                    ).fetchall()

                orch_tasks = orch_index.get(sid, [])
                digest = hashlib.sha256()
                digest.update(_revision_text([rec, orch_tasks]).encode("utf-8"))
                for jr in j_rows:
                    digest.update(b"\n")
                    digest.update(_revision_text(tuple(jr)).encode("utf-8"))
                session_revision = "orca-session-v1:" + digest.hexdigest()
                if self.unchanged(item_key, session_revision, full_sync):
                    continue

                if has_journal:
                    for jr in j_rows:
                        ctid = jr["codex_thread_id"]
                        if ctid and str(ctid).strip():
                            linked_ids.append(f"codex:{str(ctid).strip()}")
                            linked_ids.append(f"id:{str(ctid).strip()}")

                        kind = str(jr["kind"] or "")
                        payload = safe_json_loads(jr["payload_json"])
                        ts_ms = 0
                        if isinstance(payload, dict):
                            ts_ms = parse_timestamp_ms(payload.get("observedAt"))
                        if not ts_ms:
                            ts_ms = parse_timestamp_ms(jr["turn_completed_at"])
                        if ts_ms and ts_ms > effective_end:
                            effective_end = ts_ms

                        if jr["queue_failed_outcome"]:
                            friction.tool_error_count += 1

                        if kind == "tool-call":
                            tool_call_count += 1
                            if isinstance(payload, dict):
                                body = payload.get("body") if isinstance(payload.get("body"), dict) else {}
                                status = str(body.get("status") or "").lower()
                                tname = str(body.get("toolName") or body.get("name") or "tool")
                                seq += 1
                                messages.append(NormalizedMessage(seq=seq, role="tool", content=json.dumps(body, ensure_ascii=False),
                                    timestamp_ms=ts_ms or None, tool_name=tname, is_error=status in {"error", "failed"},
                                    meta={"event": "tool_call", "journal_kind": kind}))
                                if status in ("error", "failed"):
                                    friction.tool_error_count += 1
                                    tname = str(body.get("toolName") or body.get("name") or "tool")
                                    if len(friction.highlights) < 12:
                                        friction.highlights.append(f"[{tname}] failed")
                        elif kind == "diff":
                            friction.diff_count += 1
                            seq += 1
                            messages.append(NormalizedMessage(seq=seq, role="event", content=json.dumps(payload, ensure_ascii=False),
                                timestamp_ms=ts_ms or None, meta={"event": "diff"}))
                        elif kind == "turn" and (jr["prompt"] or jr["assistant_prose"]):
                            seq += 1
                            messages.append(NormalizedMessage(seq=seq, role="event",
                                content=json.dumps({"request": jr["prompt"], "response": jr["assistant_prose"]}, ensure_ascii=False),
                                timestamp_ms=ts_ms or None, meta={"event": "turn_summary"}))
                        elif kind == "message":
                            role = str(jr["message_role"] or "")
                            if role not in ("user", "assistant"):
                                continue
                            text = ""
                            if isinstance(payload, dict):
                                body = payload.get("body")
                                if isinstance(body, dict):
                                    text = extract_text_from_blocks(body.get("blocks") or body.get("text"))
                            if not text:
                                continue
                            if role == "user":
                                turn_count += 1
                                if not first_user:
                                    first_user = text[:500]
                            seq += 1
                            messages.append(
                                NormalizedMessage(
                                    seq=seq,
                                    role=role,
                                    content=text,
                                    timestamp_ms=ts_ms or None,
                                )
                            )

                # Attach orchestration sub-tasks if this session coordinated workers
                if orch_tasks:
                    friction.subagent_tasks = len(orch_tasks)
                    for ot in orch_tasks[:5]:
                        if ot.get("title") and len(friction.highlights) < 12:
                            friction.highlights.append(f"Orchestrated: {clean_title(str(ot['title']), 100)}")

                if not first_user and isinstance(last_turn.get("prompt"), str):
                    first_user = last_turn["prompt"][:500]

                if not messages and not conv_name and not first_user and not orch_tasks:
                    self.acknowledge(set_cursor, item_key, 0, 0, effective_end, session_revision)
                    continue

                title = clean_title(conv_name or first_user or f"Orca {sid[:8]}")
                meta: dict[str, Any] = {
                    "orca_session_id": sid,
                    "orca_provider": provider_raw,
                    "workspace_kind": (rec.get("location") or {}).get("workspaceKind"),
                }
                if orch_tasks:
                    meta["orchestration_tasks"] = orch_tasks[:10]

                yield NormalizedSession(
                    source_tool="orca",
                    instance_name=self.descriptor.instance_name,
                    native_session_id=sid,
                    started_at_ms=created_ms or effective_end,
                    ended_at_ms=effective_end or created_ms,
                    cwd=cwd,
                    title=title,
                    first_user_prompt=clean_title(first_user, 500),
                    summary=clean_title(conv_name or first_user, 240),
                    turn_count=turn_count,
                    tool_call_count=tool_call_count,
                    raw_ref=f"{db_path}:agent_session_records:{sid}",
                    linked_ids=linked_ids,
                    messages=messages,
                    friction=friction,
                    meta=meta,
                )
                self.acknowledge(set_cursor, item_key, 0, 0, effective_end, session_revision)
            self.acknowledge(set_cursor, "database", 0, 0, 0, revision)
        finally:
            conn.close()
