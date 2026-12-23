from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from didwhat.models import NormalizedSession, SourceDescriptor
from didwhat.source_io import open_sqlite_readonly


CursorGetter = Callable[[str], tuple[int, int, int] | None]
CursorSetter = Callable[[str, int, int, int], None]


def parse_timestamp_ms(val: Any) -> int:
    """Parse ISO-8601 string, epoch seconds, or epoch milliseconds into epoch milliseconds."""
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        num = float(val)
        if num <= 0:
            return 0
        # Heuristic: < 1e11 is seconds, >= 1e11 is milliseconds, >= 1e14 is microseconds/nanoseconds
        if num < 1e11:
            return int(num * 1000)
        if num < 1e14:
            return int(num)
        if num < 1e17:
            return int(num / 1000)
        return int(num / 1_000_000)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return 0
        if s.isdigit():
            return parse_timestamp_ms(int(s))
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except Exception:
            return 0
    return 0


def extract_text_from_blocks(content: Any, max_len: int | None = None) -> str:
    """Extract clean readable text from string or Anthropic/OpenAI/Pi style content blocks."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()[:max_len]
    if isinstance(content, list):
        parts: list[str] = []
        total = 0
        for item in content:
            if isinstance(item, str):
                chunk = item.strip()
            elif isinstance(item, dict):
                t = item.get("type", "")
                if t in ("thinking", "reasoning", "image", "image_url", "signature"):
                    continue
                if t in ("tool_use", "toolCall", "function_call"):
                    continue
                chunk = extract_text_from_blocks(item.get("text") or item.get("content") or item.get("value"))
            else:
                chunk = ""
            if chunk:
                parts.append(chunk)
                total += len(chunk)
                if max_len is not None and total >= max_len:
                    break
        return "\n".join(parts)[:max_len]
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or "").strip()[:max_len]
    return ""


_WS_COLLAPSE_RE = re.compile(r"\s+")
_CLIPBOARD_HEADER_RE = re.compile(
    r"^#\s*Files mentioned by the user:\s*(?:##\s*[^\n]+\n+)+",
    re.IGNORECASE,
)


def clean_prompt_text(text: str) -> str:
    """Strip common wrapper headers (clipboard file preambles, image preambles, Orca handover preambles)."""
    s = (text or "").strip()
    if not s:
        return ""
    s = _CLIPBOARD_HEADER_RE.sub("", s).strip()
    # Codex desktop image attachment preamble: "... ## My request: <actual prompt>"
    if "## My request:" in s[:350]:
        tail = s.split("## My request:", 1)[1].strip()
        if tail:
            s = tail
    # Handle Orca session handover preamble: extract the real user prompt if present
    for marker in ("New user message:", "User message:", "Current user request:"):
        if marker in s and ("prior Orca session" in s[:300] or "saved chat history below" in s[:300]):
            tail = s.split(marker, 1)[1].strip()
            if tail:
                s = tail
                break
    return s


def clean_title(text: str, max_len: int = 120) -> str:
    s = _WS_COLLAPSE_RE.sub(" ", clean_prompt_text(text))
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


def safe_json_loads(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


class BaseAdapter(ABC):
    tool_name: str = ""

    def __init__(self, descriptor: SourceDescriptor) -> None:
        self.descriptor = descriptor
        self.root = Path(descriptor.path)
        self._get_revision: Callable[[str], str | None] | None = None
        self._set_revision: Callable[[str, str], None] | None = None
        self.snapshot_revisions: dict[str, str] = {}
        self.checked_items = 0
        self.skipped_items = 0
        self._commit: Callable[[], None] | None = None
        self._delete: Callable[[str], None] | None = None
        self._list_items: Callable[[], list[str]] | None = None

    def bind_revisions(self, get: Callable[[str], str | None], set: Callable[[str, str], None]) -> None:
        """Enable durable incremental revisions without changing the legacy cursor callback contract."""
        self._get_revision, self._set_revision = get, set

    def unchanged(self, item_key: str, revision: str, full_sync: bool) -> bool:
        # Standalone adapters without a revision store perform a fresh read, never a stale skip.
        self.checked_items += 1
        same = not full_sync and self._get_revision is not None and self._get_revision(item_key) == revision
        self.skipped_items += int(same)
        return same

    def bind_commit(self, commit: Callable[[], None] | None) -> None:
        """The synchronizer commits an acknowledged source item; standalone readers need no hook."""
        self._commit = commit

    def bind_delete(self, delete_fn: Callable[[str], None] | None) -> None:
        """Enable durable source deletion hooks; standalone readers have no store to update."""
        self._delete = delete_fn

    def bind_list_items(self, list_fn: Callable[[], list[str]] | None) -> None:
        """Enable listing of previously synced item keys; standalone readers have no store to list."""
        self._list_items = list_fn

    def mark_deleted(self, native_session_id: str) -> None:
        if self._delete is not None:
            self._delete(native_session_id)

    def acknowledge(self, set_cursor: CursorSetter, item_key: str, mtime: int, size: int, updated: int, revision: str) -> None:
        set_cursor(item_key, mtime, size, updated)
        if self._set_revision is not None:
            self._set_revision(item_key, revision)
        if self._commit is not None:
            self._commit()

    def open_db(self, path: Path):
        snapshot_dir = self.descriptor.extra.get("snapshot_dir")
        conn = open_sqlite_readonly(path, Path(snapshot_dir) if snapshot_dir else None)
        self.snapshot_revisions[str(path)] = conn.source_revision
        return conn

    @abstractmethod
    def collect(
        self,
        get_cursor: CursorGetter,
        set_cursor: CursorSetter,
        full_sync: bool = False,
    ) -> Iterator[NormalizedSession]:
        """Yield NormalizedSession records for new or changed sessions."""
        raise NotImplementedError
