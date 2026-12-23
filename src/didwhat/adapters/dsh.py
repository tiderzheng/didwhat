from __future__ import annotations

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
)
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.usage_metrics import UsageCollector
from didwhat.source_io import SourceReadError, file_revision, iter_jsonl_objects

def _row_val(rows: dict[str, Any], key: str) -> Any:
    entry = rows.get(key)
    if isinstance(entry, dict) and "val" in entry:
        return entry["val"]
    return entry


class DshAdapter(BaseAdapter):
    tool_name = "dsh"

    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        cache_dir = self.root / "storages" / "session_projcache" / "sessions"
        caches = {p.stem.removeprefix("session-"): p for p in sorted(cache_dir.glob("session-*.json"))} if cache_dir.is_dir() else {}
        sessions_dir = self.root / "sessions"
        transcripts = {p.parent.name.removeprefix("session-"): p for p in sorted(sessions_dir.rglob("session.v4.jsonl.zstd"))} if sessions_dir.is_dir() else {}
        for sid in sorted(caches.keys() | transcripts.keys()):
            cache, transcript = caches.get(sid), transcripts.get(sid)
            revision = json.dumps([file_revision(cache) if cache else None, file_revision(transcript) if transcript else None])
            item_key = f"session:{sid}"
            if self.unchanged(item_key, revision, full_sync):
                continue
            outline = None
            cache_error = None
            empty_cache = False
            if cache:
                try:
                    if cache.stat().st_size > 4 * 1024 * 1024:
                        raise SourceReadError(f"DSH cache exceeds 4 MiB: {cache}")
                    outline = self._parse_projcache(cache, sid, cache.stat())
                    empty_cache = outline is None
                except (OSError, ValueError, TypeError, SourceReadError) as exc:
                    cache_error = str(exc)
            if transcript:
                sess = self._parse_zstd_fallback(transcript, sid, transcript.stat())
                if outline:
                    sess.title, sess.summary, sess.model = outline.title, outline.summary, outline.model or sess.model
                    sess.tokens_used = outline.tokens_used
                    sess.friction.retry_count = max(sess.friction.retry_count, outline.friction.retry_count)
                if cache_error:
                    sess.meta["cache_error"] = cache_error
            elif outline:
                sess = outline
            elif empty_cache:
                self.acknowledge(set_cursor, item_key, 0, 0, 0, revision)
                continue
            else:
                raise SourceReadError(f"No usable DSH evidence for {sid}: {cache_error or 'missing transcript'}")
            after = json.dumps([file_revision(cache) if cache else None, file_revision(transcript) if transcript else None])
            if revision != after:
                raise SourceReadError(f"DSH session changed while being read: {sid}")
            yield sess
            self.acknowledge(set_cursor, item_key, 0, 0, sess.ended_at_ms, revision)

    def _parse_projcache(self, jf: Path, sid: str, st: object) -> NormalizedSession | None:
        try:
            obj = json.loads(jf.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SourceReadError(f"Invalid DSH projcache: {jf}") from exc
        if not isinstance(obj, dict):
            raise SourceReadError(f"Unsupported DSH projcache: {jf}")
        rec = obj.get("record")
        if not isinstance(rec, dict):
            raise SourceReadError(f"Unsupported DSH projcache record: {jf}")

        ident = rec.get("identity") or {}
        rows = rec.get("rows") or {}
        if not isinstance(rows, dict) or not isinstance(ident, dict):
            raise SourceReadError(f"Unsupported DSH projcache fields: {jf}")

        cwd = _row_val(rows, "workingDirectory") or ident.get("cwd")
        title_val = _row_val(rows, "title")
        title = str(title_val).strip() if isinstance(title_val, str) else ""

        stats = _row_val(rows, "sessionStats") or {}
        if not isinstance(stats, dict):
            stats = {}

        model_sel = _row_val(rows, "modelSelection") or {}
        model: str | None = None
        if isinstance(model_sel, dict):
            model = str(model_sel.get("model") or model_sel.get("modelId") or "") or None
        elif isinstance(model_sel, str):
            model = model_sel

        tok_val = _row_val(rows, "tokenUsage") or {}
        tokens_used = 0
        if isinstance(tok_val, dict):
            totals = tok_val.get("totals") or {}
            if isinstance(totals, dict):
                tokens_used = int(
                    totals.get("total")
                    or (int(totals.get("input") or 0) + int(totals.get("output") or 0))
                )

        retry_val = _row_val(rows, "llmRetry") or {}
        retry_count = 0
        if isinstance(retry_val, dict):
            retry_count = int(retry_val.get("count") or retry_val.get("total") or 0)

        turn_outline = _row_val(rows, "turnOutline") or {}
        turns = turn_outline.get("turns") if isinstance(turn_outline, dict) else []
        if not isinstance(turns, list):
            turns = []

        messages: list[NormalizedMessage] = []
        first_user = ""
        seq = 0
        for t in turns:
            if not isinstance(t, dict):
                continue
            prompt = str(t.get("prompt") or "").strip()
            response = str(t.get("response") or "").strip()
            if prompt:
                if not first_user:
                    first_user = prompt[:500]
                seq += 1
                messages.append(NormalizedMessage(seq=seq, role="user", content=prompt,
                    timestamp_ms=parse_timestamp_ms(t.get("promptTimestamp") or t.get("timestamp")) or None))
            if response:
                seq += 1
                messages.append(NormalizedMessage(seq=seq, role="assistant", content=response,
                    timestamp_ms=parse_timestamp_ms(t.get("responseTimestamp")) or None))

        list_metadata = _row_val(rows, "sessionListMetadata") or {}
        if not messages and not title and isinstance(list_metadata, dict) and list_metadata.get("blank") is True and not stats.get("turns") and not stats.get("steps"):
            return None

        mtime_ms = int(getattr(st, "st_mtime", 0) * 1000)
        created_ms = parse_timestamp_ms(ident.get("createdAt")) or mtime_ms
        last_turn_ts = parse_timestamp_ms(stats.get("lastTurn"))
        ended_ms = max(created_ms, last_turn_ts, *(m.timestamp_ms or 0 for m in messages))

        friction = FrictionSignals(retry_count=retry_count)
        goal_val = _row_val(rows, "goal") or {}
        if isinstance(goal_val, dict) and goal_val.get("failure"):
            friction.tool_error_count += 1
            friction.highlights.append(f"Goal failure: {clean_title(str(goal_val['failure']), 140)}")

        return NormalizedSession(
            source_tool="dsh",
            instance_name=self.descriptor.instance_name,
            native_session_id=sid,
            started_at_ms=created_ms,
            ended_at_ms=ended_ms,
            cwd=str(cwd) if cwd else None,
            title=clean_title(title or first_user or f"DSH {sid[:8]}"),
            first_user_prompt=clean_title(first_user, 500),
            summary=clean_title(title or first_user, 240),
            model=model,
            turn_count=max(int(stats.get("turns") or 0), len(turns)),
            tool_call_count=int(stats.get("steps") or 0),
            tokens_used=tokens_used,
            raw_ref=str(jf),
            linked_ids=[f"dsh:{sid}", f"id:{sid}"],
            messages=messages,
            friction=friction,
            meta={"evidence_incomplete": True, "evidence_kind": "turn_outline", "missing": ["full_transcript", "tool_results"]},
        )

    def _parse_zstd_fallback(self, zf: Path, sid: str, st: object) -> NormalizedSession | None:
        sess = NormalizedSession("dsh", self.descriptor.instance_name, sid, 0, 0, raw_ref=str(zf))
        positions: dict[str, int] = {}
        saw_header = False
        meter = UsageCollector()
        usage_model = None
        awaiting_seed = False
        for obj in iter_jsonl_objects(zf):
            if not isinstance(obj, dict):
                raise SourceReadError(f"Unsupported DSH record: {zf}")
            kind = str(obj.get("type") or "")
            if kind == "session":
                if obj.get("version") != 4:
                    raise SourceReadError(f"Unsupported DSH transcript version: {obj.get('version')}")
                saw_header = True
                awaiting_seed = bool(obj.get("isSeeded"))
                header_id = str(obj.get("id") or sid)
                sess.native_session_id = header_id.removeprefix("session-")
                if sess.native_session_id != sid:
                    raise SourceReadError(f"DSH header does not match its session directory: {zf}")
                if header_id != sess.native_session_id:
                    sess.linked_ids.append("dsh:" + header_id)
                    sess.meta["equivalent_native_ids"] = [header_id]
                sess.cwd = obj.get("cwd")
                sess.started_at_ms = parse_timestamp_ms(obj.get("createdAt"))
            data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            ts = parse_timestamp_ms(obj.get("time") or obj.get("timestamp") or obj.get("createdAt"))
            if kind == "session/end-seed" and data.get("inherited"):
                meter.clear()
                awaiting_seed = False
            if kind in {"model/selection", "request/context", "request/header"}:
                header = data.get("header") if isinstance(data.get("header"), dict) else {}
                config = header.get("config") if isinstance(header.get("config"), dict) else {}
                usage_model = data.get("model") or config.get("model") or usage_model
            if not awaiting_seed and kind in {"assistant/message", "assistant/attempt", "compaction/summary"}:
                settled = data.get("usage")
                if not isinstance(settled, dict):
                    for chunk in reversed(data.get("stream") or []):
                        if isinstance(chunk, dict) and chunk.get("type") == "chunk" and isinstance(chunk.get("chunk"), dict) and chunk["chunk"].get("type") == "usage":
                            settled = chunk["chunk"].get("usage")
                            break
                meter.add(obj.get("seq") or f"line:{len(meter.events)}", ts,
                    data.get("model") or usage_model, settled, "dsh", failed=kind == "assistant/attempt")
            if ts:
                sess.started_at_ms = min(sess.started_at_ms, ts) if sess.started_at_ms else ts
                sess.ended_at_ms = max(sess.ended_at_ms, ts)
            if kind == "session/title":
                sess.title = clean_title(str(data.get("title") or ""))
            if kind == "model/selection":
                sess.model = str(data.get("model") or "") or None
            msg = None
            if kind == "user/message":
                source = data.get("source") if isinstance(data.get("source"), dict) else {}
                role = "user" if source.get("kind") == "user" else "system"
                msg = dict(data, role=role)
            elif kind == "assistant/message" and isinstance(data.get("message"), dict):
                msg = data["message"]
            if msg:
                text = extract_text_from_blocks(msg.get("content"))
                role = str(msg.get("role") or "assistant")
                if text:
                    native_id = str(msg.get("id") or obj.get("seq") or len(sess.messages) + 1)
                    message = NormalizedMessage(seq=0, role=role, content=text, timestamp_ms=ts or None,
                        meta={"log_seq": obj.get("seq"), "native_message_id": native_id})
                    if native_id in positions:
                        pos = positions[native_id]
                        message.seq = sess.messages[pos].seq
                        sess.messages[pos] = message
                    else:
                        message.seq = len(sess.messages) + 1
                        positions[native_id] = len(sess.messages)
                        sess.messages.append(message)
                    if role == "user" and not sess.first_user_prompt:
                        sess.first_user_prompt = clean_title(text, 500)
            elif kind.startswith("tool/"):
                is_error = bool(data.get("error")) or data.get("status") in {"error", "failed"}
                event = "tool_call" if kind in {"tool/call", "tool/start"} else "tool_result" if kind in {"tool/result", "tool/end"} else kind
                sess.messages.append(NormalizedMessage(
                    seq=len(sess.messages) + 1, role="tool", content=json.dumps(data, ensure_ascii=False),
                    timestamp_ms=ts or None, tool_name=data.get("name") or data.get("toolName"), is_error=is_error,
                    meta={"event": event, "log_seq": obj.get("seq")},
                ))
                sess.tool_call_count += event == "tool_call"
                sess.friction.tool_error_count += is_error
        if not saw_header:
            raise SourceReadError(f"Unsupported DSH transcript schema: {zf}")
        sess.turn_count = sum(m.role == "user" for m in sess.messages)
        sess.usage_events = list(meter.events.values())
        sess.title = sess.title or clean_title(sess.first_user_prompt or f"DSH {sid[:8]}")
        sess.summary = clean_title(sess.first_user_prompt, 240)
        if not sess.ended_at_ms:
            sess.ended_at_ms = sess.started_at_ms
        return sess
