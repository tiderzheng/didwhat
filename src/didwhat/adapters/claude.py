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


class ClaudeAdapter(BaseAdapter):
    """Read-only adapter for Claude Code JSONL transcripts (~/.claude/projects/**/*.jsonl)."""

    tool_name = "claude"

    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        projects_dir = self.root / "projects"
        if not projects_dir.is_dir():
            return

        for jsonl_path in sorted(projects_dir.rglob("*.jsonl")):
            # Skip subagent nested transcripts if stored under subagents/
            if "subagents" in jsonl_path.parts:
                continue
            try:
                st = jsonl_path.stat()
            except OSError as exc:
                raise SourceReadError(f"Cannot stat Claude transcript {jsonl_path}: {exc}") from exc

            item_key = str(jsonl_path.relative_to(self.root)).replace("\\", "/")
            revision = str(file_revision(jsonl_path))
            if self.unchanged(item_key, revision, full_sync):
                continue

            sess = self._parse_file(jsonl_path, st)
            if revision != str(file_revision(jsonl_path)):
                raise SourceReadError(f"Claude transcript changed while being read: {jsonl_path}")
            if sess is not None:
                yield sess
            self.acknowledge(set_cursor, item_key, st.st_mtime_ns, st.st_size, int(st.st_mtime * 1000), revision)

    def _parse_file(self, jsonl_path: Path, st: object) -> NormalizedSession | None:
        lines = iter_jsonl_objects(jsonl_path)

        session_id = jsonl_path.stem
        cwd: str | None = None
        git_branch: str | None = None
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

            ts_ms = parse_timestamp_ms(obj.get("timestamp") or obj.get("sentAtMs"))
            if ts_ms:
                if not started_at_ms or ts_ms < started_at_ms:
                    started_at_ms = ts_ms
                if ts_ms > ended_at_ms:
                    ended_at_ms = ts_ms

            if obj.get("sessionId"):
                session_id = str(obj["sessionId"])
            if not cwd and obj.get("cwd"):
                cwd = str(obj["cwd"])
            if not git_branch and obj.get("gitBranch"):
                git_branch = str(obj["gitBranch"])

            rec_type = obj.get("type")
            if rec_type not in ("user", "assistant"):
                continue

            msg = obj.get("message")
            if not isinstance(msg, dict):
                continue

            if not model and msg.get("model"):
                model = str(msg["model"])
            usage = msg.get("usage")
            if isinstance(usage, dict):
                tokens_used += int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
                if rec_type == "assistant":
                    meter.add(msg.get("id") or obj.get("uuid") or f"line:{line_number}", ts_ms,
                        msg.get("model"), usage, "anthropic")

            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    bt = block.get("type")
                    if bt == "tool_use":
                        tool_call_count += 1
                        tname = str(block.get("name") or "")
                        seq += 1
                        messages.append(NormalizedMessage(seq=seq, role="tool", content=str(block.get("input") or ""),
                            timestamp_ms=ts_ms or None, tool_name=tname, meta={"event": "tool_call", "call_id": block.get("id")}))
                        if tname in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                            friction.diff_count += 1
                    elif bt == "tool_result":
                        result = extract_text_from_blocks(block.get("content"))
                        seq += 1
                        messages.append(NormalizedMessage(seq=seq, role="tool", content=result, timestamp_ms=ts_ms or None,
                            is_error=bool(block.get("is_error")), meta={"event": "tool_result", "call_id": block.get("tool_use_id")}))
                        if block.get("is_error"):
                            friction.tool_error_count += 1
                            if result and len(friction.highlights) < 12:
                                friction.highlights.append(clean_title(result, 140))

            text = extract_text_from_blocks([b for b in content if not isinstance(b, dict) or b.get("type") not in {"tool_use", "tool_result"}]) if isinstance(content, list) else extract_text_from_blocks(content)
            if not text:
                continue
            if rec_type == "user":
                turn_count += 1
                if not first_user:
                    first_user = text[:500]
            seq += 1
            messages.append(
                NormalizedMessage(
                    seq=seq,
                    role=rec_type,
                    content=text,
                    timestamp_ms=ts_ms or None,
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
            source_tool="claude",
            instance_name=self.descriptor.instance_name,
            native_session_id=session_id,
            started_at_ms=started_at_ms,
            ended_at_ms=ended_at_ms,
            cwd=cwd,
            git_branch=git_branch,
            title=clean_title(first_user or f"Claude {session_id[:8]}"),
            first_user_prompt=clean_title(first_user, 500),
            summary=clean_title(first_user, 240),
            model=model,
            turn_count=turn_count,
            tool_call_count=tool_call_count,
            tokens_used=tokens_used,
            raw_ref=str(jsonl_path),
            linked_ids=[f"claude:{session_id}", f"id:{session_id}"],
            messages=messages,
            friction=friction,
            usage_events=list(meter.events.values()),
        )
