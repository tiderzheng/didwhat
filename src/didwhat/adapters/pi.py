from __future__ import annotations

from pathlib import Path
from typing import Iterator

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


class PiAdapter(BaseAdapter):
    tool_name = "pi"

    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        sessions_dir = self.root / "sessions"
        if not sessions_dir.is_dir():
            return

        for jsonl_path in sorted(sessions_dir.rglob("*.jsonl")):
            try:
                st = jsonl_path.stat()
            except OSError as exc:
                raise SourceReadError(f"Cannot stat Pi transcript {jsonl_path}: {exc}") from exc

            item_key = str(jsonl_path.relative_to(self.root)).replace("\\", "/")
            revision = str(file_revision(jsonl_path))
            if self.unchanged(item_key, revision, full_sync):
                continue

            sess = self._parse_file(jsonl_path, st)
            if revision != str(file_revision(jsonl_path)):
                raise SourceReadError(f"Pi transcript changed while being read: {jsonl_path}")
            if sess is not None:
                yield sess
            self.acknowledge(set_cursor, item_key, st.st_mtime_ns, st.st_size, int(st.st_mtime * 1000), revision)

    def _parse_file(self, jsonl_path: Path, st: object) -> NormalizedSession | None:
        lines = iter_jsonl_objects(jsonl_path)

        session_id = jsonl_path.stem.split("_")[-1] if "_" in jsonl_path.stem else jsonl_path.stem
        cwd: str | None = None
        model: str | None = None
        started_at_ms = 0
        ended_at_ms = 0
        first_user = ""
        turn_count = 0
        tool_call_count = 0
        tokens_used = 0
        messages: list[NormalizedMessage] = []
        friction = FrictionSignals()
        seq = 0
        meter = UsageCollector()

        for line_number, obj in enumerate(lines, 1):
            if not isinstance(obj, dict):
                continue

            ts_ms = parse_timestamp_ms(obj.get("timestamp"))
            if ts_ms:
                if not started_at_ms or ts_ms < started_at_ms:
                    started_at_ms = ts_ms
                if ts_ms > ended_at_ms:
                    ended_at_ms = ts_ms

            rec_type = obj.get("type")
            if rec_type == "session":
                meter.clear()
                session_id = str(obj.get("id") or session_id)
                if obj.get("cwd"):
                    cwd = str(obj["cwd"])
            elif rec_type == "model_change":
                if obj.get("modelId") or obj.get("model"):
                    model = str(obj.get("modelId") or obj.get("model"))
            elif rec_type == "message":
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "")
                m_ts = parse_timestamp_ms(msg.get("timestamp")) or ts_ms
                if m_ts and m_ts > ended_at_ms:
                    ended_at_ms = m_ts

                usage = msg.get("usage")
                if isinstance(usage, dict):
                    tokens_used += int(usage.get("totalTokens") or (int(usage.get("input") or 0) + int(usage.get("output") or 0)))
                    if role == "assistant":
                        meter.add(obj.get("id") or msg.get("id") or f"line:{line_number}", m_ts,
                            msg.get("model") or model, usage, "pi", failed=msg.get("stopReason") in {"error", "aborted"})

                if role == "toolResult":
                    seq += 1
                    messages.append(NormalizedMessage(
                        seq=seq, role="tool", content=extract_text_from_blocks(msg.get("content")),
                        timestamp_ms=m_ts or None, tool_name=msg.get("toolName"), is_error=bool(msg.get("isError")),
                        meta={"event": "tool_result", "call_id": msg.get("toolCallId")},
                    ))
                    if msg.get("isError"):
                        friction.tool_error_count += 1
                        err_txt = extract_text_from_blocks(msg.get("content"), 200)
                        if err_txt and len(friction.highlights) < 12:
                            tname = str(msg.get("toolName") or "tool")
                            friction.highlights.append(clean_title(f"[{tname}] {err_txt}", 140))
                    continue

                if role not in ("user", "assistant"):
                    continue

                content = msg.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "toolCall":
                            tool_call_count += 1
                            tname = str(block.get("name") or "")
                            seq += 1
                            arguments = block.get("arguments") or ""
                            messages.append(NormalizedMessage(
                                seq=seq, role="tool", content=str(arguments), timestamp_ms=m_ts or None,
                                tool_name=tname, meta={"event": "tool_call", "call_id": block.get("id")},
                            ))
                            if tname in ("edit", "write", "fastctx_replace"):
                                friction.diff_count += 1

                text = extract_text_from_blocks(content)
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
                        timestamp_ms=m_ts or None,
                    )
                )

        mtime_ms = int(getattr(st, "st_mtime", 0) * 1000)
        if not started_at_ms:
            started_at_ms = mtime_ms
        if not ended_at_ms:
            ended_at_ms = mtime_ms

        if not messages and not first_user and not meter.events:
            return None

        return NormalizedSession(
            source_tool="pi",
            instance_name=self.descriptor.instance_name,
            native_session_id=session_id,
            started_at_ms=started_at_ms,
            ended_at_ms=ended_at_ms,
            cwd=cwd,
            title=clean_title(first_user or f"Pi {session_id[:8]}"),
            first_user_prompt=clean_title(first_user, 500),
            summary=clean_title(first_user, 240),
            model=model,
            turn_count=turn_count,
            tool_call_count=tool_call_count,
            tokens_used=tokens_used,
            raw_ref=str(jsonl_path),
            linked_ids=[f"pi:{session_id}", f"id:{session_id}"],
            messages=messages,
            friction=friction,
            usage_events=list(meter.events.values()),
        )
