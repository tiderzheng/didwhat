from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterator

from didwhat.adapters.base import (
    BaseAdapter,
    CursorGetter,
    CursorSetter,
    clean_title,
    extract_text_from_blocks,
    parse_timestamp_ms,
)
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.usage_metrics import UsageCollector
from didwhat.source_io import SourceReadError, file_revision, iter_jsonl_objects
from didwhat.tool_results import execution_result

CODEX_PARSE_VERSION = 2

def _read_codex_lines(path: Path) -> Iterator[Any]:
    return iter_jsonl_objects(path)


def _parse_codex_jsonl(
    jsonl_path: Path,
    instance_name: str,
    thread_row: dict[str, Any] | None = None,
) -> NormalizedSession | None:
    raw_lines = _read_codex_lines(jsonl_path)

    session_id = (thread_row or {}).get("id") or jsonl_path.stem
    cwd = (thread_row or {}).get("cwd")
    git_repo = (thread_row or {}).get("git_origin_url")
    git_branch = (thread_row or {}).get("git_branch")
    title = (thread_row or {}).get("title") or (thread_row or {}).get("name") or ""
    first_user = (thread_row or {}).get("first_user_message") or ""
    model = (thread_row or {}).get("model")
    tokens_used = int((thread_row or {}).get("tokens_used") or 0)

    started_at_ms = parse_timestamp_ms((thread_row or {}).get("created_at_ms") or (thread_row or {}).get("created_at"))
    ended_at_ms = parse_timestamp_ms((thread_row or {}).get("updated_at_ms") or (thread_row or {}).get("updated_at"))

    messages: list[NormalizedMessage] = []
    friction = FrictionSignals()
    turn_count = 0
    tool_call_count = 0
    seq = 0
    call_names: dict[str, str] = {}
    usage = UsageCollector()
    usage_model = model

    for line_number, obj in enumerate(raw_lines, 1):
        if not isinstance(obj, dict):
            continue

        ts_ms = parse_timestamp_ms(obj.get("timestamp"))
        if ts_ms:
            if not started_at_ms or ts_ms < started_at_ms:
                started_at_ms = ts_ms
            if ts_ms > ended_at_ms:
                ended_at_ms = ts_ms

        rec_type = obj.get("type")
        if rec_type == "turn.completed":
            usage.add(f"line:{line_number}", ts_ms, usage_model, obj.get("usage"))
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue

        if rec_type == "session_meta":
            usage.clear()
            session_id = str(payload.get("session_id") or payload.get("id") or session_id)
            if not cwd and payload.get("cwd"):
                cwd = str(payload["cwd"])
            if not started_at_ms:
                started_at_ms = parse_timestamp_ms(payload.get("timestamp"))

        elif rec_type == "turn_context":
            usage_model = payload.get("model") or usage_model
            if not cwd and payload.get("cwd"):
                cwd = str(payload["cwd"])
            if not model and payload.get("model"):
                model = str(payload["model"])

        elif rec_type == "response_item":
            p_type = payload.get("type")
            if p_type == "message":
                role = str(payload.get("role") or "")
                if role not in ("user", "assistant"):
                    continue
                text = extract_text_from_blocks(payload.get("content"))
                if not text:
                    continue
                # Retain injected setup context, but never count it as a human work request.
                if role == "user" and (text.startswith("<environment_context>") or text.startswith("# AGENTS.md instructions")):
                    role = "system"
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
            elif p_type in ("function_call", "custom_tool_call", "local_shell_call"):
                tool_call_count += 1
                tname = str(payload.get("name") or p_type)
                call_id = str(payload.get("call_id") or "")
                call_names[call_id] = tname
                seq += 1
                arguments = payload.get("arguments") or payload.get("input") or payload.get("command") or ""
                messages.append(NormalizedMessage(
                    seq=seq, role="tool", content=arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False),
                    timestamp_ms=ts_ms or None, tool_name=tname, meta={"event": "tool_call", "call_id": call_id},
                ))
                if tname in ("apply_patch", "edit", "write_file", "create_file"):
                    friction.diff_count += 1
            elif p_type in ("function_call_output", "custom_tool_call_output"):
                output = payload.get("output")
                out_str = json.dumps(output, ensure_ascii=False) if isinstance(output, dict) else str(output or "")
                is_error, exit_code = execution_result(output, payload)
                seq += 1
                messages.append(NormalizedMessage(
                    seq=seq, role="tool", content=out_str, timestamp_ms=ts_ms or None,
                    tool_name=call_names.get(str(payload.get("call_id") or "")), is_error=is_error,
                    meta={"event": "tool_result", "call_id": payload.get("call_id"), "exit_code": exit_code},
                ))
                if is_error:
                    friction.tool_error_count += 1
                    if len(friction.highlights) < 12:
                        friction.highlights.append(clean_title(out_str, 140))

        elif rec_type == "event_msg":
            ev_type = payload.get("type")
            if ev_type == "token_count" and isinstance(payload.get("info"), dict):
                usage.codex(f"line:{line_number}", ts_ms, usage_model, payload["info"])
            if ev_type == "user_message":
                text = str(payload.get("message") or "").strip()
                if text and not first_user:
                    first_user = text[:500]
            elif ev_type == "task_complete":
                err = payload.get("error")
                if err:
                    friction.retry_count += 1
                    err_msg = err.get("message") if isinstance(err, dict) else str(err)
                    if err_msg and len(friction.highlights) < 12:
                        friction.highlights.append(f"Task error: {clean_title(str(err_msg), 140)}")
                    seq += 1
                    messages.append(NormalizedMessage(seq=seq, role="event", content=str(err_msg or err),
                        timestamp_ms=ts_ms or None, is_error=True, meta={"event": "retry"}))

    st = jsonl_path.stat()
    if not started_at_ms:
        started_at_ms = int(st.st_mtime * 1000)
    if not ended_at_ms:
        ended_at_ms = int(st.st_mtime * 1000)

    if not messages and not first_user and not title and not usage.events:
        return None

    clean_t = clean_title(title or first_user or f"Codex {session_id[:8]}")
    summary = clean_title((thread_row or {}).get("preview") or first_user, 240)

    return NormalizedSession(
        source_tool="codex",
        instance_name=instance_name,
        native_session_id=str(session_id),
        started_at_ms=started_at_ms,
        ended_at_ms=ended_at_ms,
        cwd=cwd,
        git_repo=git_repo,
        git_branch=git_branch,
        title=clean_t,
        first_user_prompt=clean_title(first_user, 500),
        summary=summary,
        model=model,
        turn_count=max(turn_count, sum(1 for m in messages if m.role == "user")),
        tool_call_count=tool_call_count,
        tokens_used=tokens_used,
        raw_ref=str(jsonl_path),
        linked_ids=[f"codex:{session_id}", f"id:{session_id}"],
        messages=messages,
        friction=friction,
        meta={"codex_instance": instance_name},
        usage_events=list(usage.events.values()),
    )


class CodexAdapter(BaseAdapter):
    tool_name = "codex"

    def _load_thread_index(self) -> dict[str, dict[str, Any]]:
        """Read Codex state_5.sqlite threads table (if present) for fast metadata enrichment."""
        by_path: dict[str, dict[str, Any]] = {}
        for db_name in ("state_5.sqlite", "state_4.sqlite", "state.sqlite"):
            db_path = self.root / db_name
            if not db_path.is_file():
                continue
            try:
                conn = self.open_db(db_path)
                try:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(threads)").fetchall()}
                    if not cols:
                        raise SourceReadError(f"Unsupported Codex metadata schema: {db_path}")
                    wanted = {"id", "rollout_path", "cwd", "git_origin_url", "git_branch", "title", "name",
                        "first_user_message", "model", "tokens_used", "created_at_ms", "updated_at_ms",
                        "created_at", "updated_at", "preview"}
                    rows = conn.execute("SELECT " + ",".join(sorted(cols & wanted)) + " FROM threads").fetchall()
                    for r in rows:
                        d = dict(r)
                        rp = d.get("rollout_path")
                        if rp:
                            by_path[os.path.normcase(str(Path(rp)))] = d
                        if d.get("id"):
                            by_path[f"id:{d['id']}"] = d
                finally:
                    conn.close()
                break
            except Exception as exc:
                raise SourceReadError(f"Cannot read Codex metadata {db_path}: {exc}") from exc
        return by_path

    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        candidate_files: list[Path] = []
        for sub_name in ("sessions", "archived_sessions"):
            sub_dir = self.root / sub_name
            if not sub_dir.is_dir():
                continue
            for f in sub_dir.rglob("*"):
                if not f.is_file():
                    continue
                low = f.name.lower()
                if low.endswith(".jsonl") or low.endswith(".jsonl.zst") or low.endswith(".jsonl.zstd"):
                    candidate_files.append(f)

        candidate_files.sort()
        thread_index = self._load_thread_index()
        seen_ids: set[str] = set()

        for jsonl_path in candidate_files:
            try:
                st = jsonl_path.stat()
            except OSError as exc:
                raise SourceReadError(f"Cannot stat Codex transcript {jsonl_path}: {exc}") from exc

            item_key = str(jsonl_path.relative_to(self.root)).replace("\\", "/")
            t_row = thread_index.get(os.path.normcase(str(jsonl_path)))
            if t_row is None:
                stem = jsonl_path.name
                for suffix in (".jsonl.zstd", ".jsonl.zst", ".jsonl"):
                    if stem.lower().endswith(suffix):
                        stem = stem[: -len(suffix)]
                        break
                if len(stem) >= 36:
                    t_row = thread_index.get(f"id:{stem[-36:]}")
            revision = json.dumps([CODEX_PARSE_VERSION, file_revision(jsonl_path), t_row], sort_keys=True, separators=(",", ":"))
            if t_row and t_row.get("id"):
                seen_ids.add(str(t_row["id"]))
            metadata_key = f"metadata:{t_row['id']}" if t_row and t_row.get("id") else None
            if self.unchanged(item_key, revision, full_sync):
                # A metadata fallback replaced/degraded the indexed transcript. Its original
                # file revision alone cannot establish that the evidence is still materialized.
                if not metadata_key or self._get_revision is None or not self._get_revision(metadata_key):
                    continue
                self.skipped_items -= 1
            sess = _parse_codex_jsonl(jsonl_path, self.descriptor.instance_name, t_row)
            if file_revision(jsonl_path) != [st.st_mtime_ns, st.st_size, st.st_dev, st.st_ino]:
                raise SourceReadError(f"Codex transcript changed while being read: {jsonl_path}")
            if sess is not None:
                seen_ids.add(sess.native_session_id)
                yield sess
                if self._set_revision is not None:
                    self._set_revision(f"metadata:{sess.native_session_id}", "")
            self.acknowledge(set_cursor, item_key, st.st_mtime_ns, st.st_size, int(st.st_mtime * 1000), revision)

        for key, row in thread_index.items():
            if not key.startswith("id:") or str(row["id"]) in seen_ids:
                continue
            item_key = f"metadata:{row['id']}"
            revision = json.dumps(row, sort_keys=True, separators=(",", ":"))
            if self.unchanged(item_key, revision, full_sync):
                continue
            started = parse_timestamp_ms(row.get("created_at_ms") or row.get("created_at"))
            ended = parse_timestamp_ms(row.get("updated_at_ms") or row.get("updated_at"))
            yield NormalizedSession(
                source_tool="codex", instance_name=self.descriptor.instance_name, native_session_id=str(row["id"]),
                started_at_ms=started, ended_at_ms=ended or started, cwd=row.get("cwd"),
                git_repo=row.get("git_origin_url"), git_branch=row.get("git_branch"),
                title=clean_title(row.get("title") or row.get("first_user_message") or str(row["id"])),
                first_user_prompt=clean_title(row.get("first_user_message") or "", 500),
                raw_ref=row.get("rollout_path"), meta={"evidence_incomplete": True, "reason": "Transcript unavailable"},
            )
            self.acknowledge(set_cursor, item_key, 0, 0, ended, revision)
