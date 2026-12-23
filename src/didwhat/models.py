from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class NormalizedMessage:
    seq: int
    role: str  # user | assistant | tool | system | event
    content: str
    timestamp_ms: int | None = None
    tool_name: str | None = None
    is_error: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class FrictionSignals:
    tool_error_count: int = 0
    retry_count: int = 0
    diff_count: int = 0
    files_changed: int = 0
    additions: int = 0
    deletions: int = 0
    subagent_tasks: int = 0
    highlights: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_error_count": self.tool_error_count,
            "retry_count": self.retry_count,
            "diff_count": self.diff_count,
            "files_changed": self.files_changed,
            "additions": self.additions,
            "deletions": self.deletions,
            "subagent_tasks": self.subagent_tasks,
            "highlights": self.highlights[:20],
        }


@dataclass
class NormalizedSession:
    """Unified intermediate representation (Session IR) emitted by every harness adapter."""

    source_tool: str  # codex | opencode | zcode | dsh | pi | agy | orca | claude
    instance_name: str  # default | work-profile | ...
    native_session_id: str
    started_at_ms: int
    ended_at_ms: int
    cwd: str | None = None
    git_repo: str | None = None
    git_branch: str | None = None
    title: str = ""
    first_user_prompt: str = ""
    summary: str = ""
    model: str | None = None
    turn_count: int = 0
    tool_call_count: int = 0
    tokens_used: int = 0
    raw_ref: str | None = None  # file path or db:table:id for auditability
    linked_ids: list[str] = field(default_factory=list)  # cross-source dedup keys
    active_dates: list[str] = field(default_factory=list)  # YYYY-MM-DD in local tz
    messages: list[NormalizedMessage] = field(default_factory=list)
    friction: FrictionSignals = field(default_factory=FrictionSignals)
    meta: dict[str, Any] = field(default_factory=dict)
    usage_events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def source_tag(self) -> str:
        if self.instance_name and self.instance_name != "default":
            return f"{self.source_tool}:{self.instance_name}"
        return self.source_tool


@dataclass
class SourceDescriptor:
    key: str  # e.g. "codex:default", "codex:work-profile", "opencode", "orca"
    tool: str
    instance_name: str
    display_name: str
    path: str
    exists: bool
    enabled: bool = True
    extra: dict[str, Any] = field(default_factory=dict)
    adapted: bool = True
    status_hint: str = ""  # "" | "detected_unadapted" | "unsupported"
    detected_reason: str = ""


@dataclass
class ProjectRule:
    id: int | None
    pattern: str
    match_type: str  # path_prefix | repo | keyword | regex
    project_name: str
    priority: int = 100
    enabled: bool = True


@dataclass
class SyncSourceResult:
    source_key: str
    tool: str
    instance_name: str
    status: str  # ok | skipped | missing | error
    scanned: int = 0
    upserted: int = 0
    merged: int = 0
    duration_ms: int = 0
    error: str | None = None
    attempted_upserted: int = 0
    checked_items: int = 0
    skipped_items: int = 0
    collect_ms: int = 0
    resolve_ms: int = 0
    write_ms: int = 0
