"""Exact tool/instance selection, shared by membership, evidence and sync coverage."""
from __future__ import annotations


def source_parts(source: str | None) -> tuple[str, str | None]:
    tool, separator, instance = (source or "").strip().lower().partition(":")
    return tool, instance if separator else None


def provenance_filter(source: str | None, alias: str = "p") -> tuple[str, list[str]]:
    tool, instance = source_parts(source)
    if not tool:
        return "1=1", []
    sql, params = f"LOWER({alias}.source_tool)=?", [tool]
    if instance is not None:
        sql += f" AND LOWER({alias}.instance_name)=?"
        params.append(instance)
    return sql, params


def matches_source(source: str | None, tool: str, instance: str) -> bool:
    selected_tool, selected_instance = source_parts(source)
    return not selected_tool or (tool.lower() == selected_tool and
        (selected_instance is None or instance.lower() == selected_instance))


def source_sync_errors(rows, source: str | None) -> dict[str, str]:
    errors = {}
    for row in rows:
        if not matches_source(source, row["tool"], row["instance_name"]):
            continue
        status = row["last_status"]
        requested_unavailable = bool(source) and status in {"missing", "disabled"}
        if requested_unavailable or row["enabled"] and status in {"error", "partial", "syncing", "unsupported"}:
            errors[row["source_key"]] = row["last_error"] or status
    return errors
