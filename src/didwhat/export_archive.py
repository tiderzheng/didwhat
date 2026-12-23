"""Unified incremental Markdown archive exporter.

Reads only local SQLite tables and writes deterministic Markdown artifacts plus a
JSON manifest. No model calls or network access are involved.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Iterable

from didwhat.source_filter import matches_source, provenance_filter

ARCHIVE_FORMAT_VERSION = 1
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_ILLEGAL_DIR_CHARS = set('<>:"/\\|?*')
def get_archive_dir(config: Any, output_dir: Path | str | None = None) -> Path:
    """Resolve the archive directory without creating it."""
    if output_dir is not None and str(output_dir).strip():
        return Path(output_dir).expanduser()
    configured = getattr(config, "archive_dir", None)
    if configured is not None and str(configured).strip():
        return Path(configured).expanduser()
    return Path(config.data_dir).expanduser() / "archive"
def validate_archive_dir(archive_dir: Path) -> None:
    if archive_dir.exists() and not archive_dir.is_dir():
        raise ValueError(f"Archive path is not a directory: {archive_dir}")
    for name in ("sessions", "reports"):
        path = archive_dir / name
        if path.exists() and not path.is_dir():
            raise ValueError(f"Archive {name} path is not a directory: {path}")
def _total_bytes(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    total = 0
    try:
        paths = sorted(directory.rglob("*"))
    except OSError:
        return 0
    for path in paths:
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total
def _read_manifest_file(manifest_path: Path) -> dict[str, Any] | None:
    if not manifest_path.is_file():
        return None
    try:
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None
def _string_list(value: Any) -> list[str]:
    return [str(item) for item in value if isinstance(item, str)] if isinstance(value, list) else []
def get_archive_info(config: Any, output_dir: Path | str | None = None) -> dict[str, Any]:
    """Inspect an archive directory without creating or modifying anything."""
    archive_dir = get_archive_dir(config, output_dir)
    manifest_path = archive_dir / "manifest.json"
    index_path = archive_dir / "INDEX.md"
    exists = archive_dir.is_dir()
    manifest = _read_manifest_file(manifest_path)
    raw_last = manifest.get("last_export_at_ms") if manifest else None
    last_export_at_ms = raw_last if isinstance(raw_last, int) and not isinstance(raw_last, bool) else None
    sessions = manifest.get("sessions") if manifest and isinstance(manifest.get("sessions"), dict) else {}
    reports = manifest.get("reports") if manifest and isinstance(manifest.get("reports"), dict) else {}
    return {
        "archive_dir": str(archive_dir),
        "exists": bool(exists),
        "manifest_present": manifest is not None,
        "last_export_at_ms": last_export_at_ms,
        "session_count": len(sessions),
        "report_count": len(reports),
        "total_bytes": _total_bytes(archive_dir) if exists else 0,
        "index_path": str(index_path),
        "manifest_path": str(manifest_path),
        "sources_included": _string_list(manifest.get("sources_included")) if manifest else [],
        "sources_excluded": _string_list(manifest.get("sources_excluded")) if manifest else [],
    }

def _safe_slug(value: Any, max_length: int = 80, fallback: str = "item") -> str:
    """Create a deterministic path component safe on Windows, macOS and Linux."""
    text = unicodedata.normalize("NFC", "" if value is None else str(value))
    slug = "".join(
        "-" if ord(char) < 32 or ord(char) == 127 or char in _ILLEGAL_DIR_CHARS or char.isspace()
        else char
        for char in text
    )
    slug = re.sub(r"-{2,}", "-", re.sub(r"_{2,}", "_", slug)).strip(" .-")
    if not slug or slug in {".", ".."}:
        slug = fallback
    return _finish_slug(slug, max_length, fallback)
def _finish_slug(slug: str, max_length: int, fallback: str) -> str:
    if slug.split(".", 1)[0].upper() in _WINDOWS_RESERVED: slug = "_" + slug
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip(" .-") or fallback
        if slug.split(".", 1)[0].upper() in _WINDOWS_RESERVED: slug = "_" + slug
    return fallback if not slug or slug in {".", ".."} else slug
def _needs_yaml_quotes(text: str) -> bool:
    if not text or text != text.strip() or any(char in text for char in "\n\r\t"):
        return True
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        return True
    return (
        text[0] in "-?:,[]{}#&*!|>'\"%@`"
        or ": " in text or " #" in text or text.endswith(":")
    )
def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value)
    return json.dumps(text, ensure_ascii=False) if _needs_yaml_quotes(text) else text
def _frontmatter(fields: list[tuple[str, Any]]) -> str:
    lines = ["---"]
    for key, value in fields:
        if isinstance(value, (list, tuple)):
            if value:
                lines.append(f"{key}:")
                lines.extend(f"  - {_yaml_scalar(item)}" for item in value)
            else:
                lines.append(f"{key}: []")
        else:
            lines.append(f"{key}: {_yaml_scalar(value)}")
    lines.append("---")
    return "\n".join(lines) + "\n"
def _inline_text(value: Any) -> str:
    return re.sub(r"\s+", " ", "" if value is None else str(value)).strip()
def _md_link_text(value: Any) -> str:
    text = _inline_text(value) or "Untitled"
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")

def _md_code(value: Any) -> str:
    text = "" if value is None else str(value)
    longest = max((len(match) for match in re.findall(r"`+", text)), default=0)
    fence = "`" * max(1, longest + 1)
    padding = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{padding}{text}{padding}{fence}"

def _render_tool_block(content: str, tool_name: Any, is_error: bool, meta: dict[str, Any],
                       uid: str, max_chars: int) -> str:
    name = _inline_text(tool_name) or "unknown"
    status = "call" if meta.get("event") == "tool_call" else "error" if is_error else "ok"
    clipped = len(content) > max_chars
    shown = content[:max_chars] if clipped else content
    longest = max((len(match) for match in re.findall(r"`+", shown)), default=0)
    fence = "`" * max(3, longest + 1)
    block = f"\n### Tool: {name} · status: {status}\n\n{fence}text\n{shown}\n{fence}\n"
    if clipped:
        block += (
            f"\n> Output truncated: showing {max_chars} of {len(content)} characters. "
            f"Run `didwhat show {uid}` to view the full transcript.\n"
        )
    return block

def _render_session_markdown(session: dict[str, Any], max_chars: int) -> str:
    uid = session["uid"]
    title = _inline_text(session.get("title")) or f"Session {uid[:8]}"
    fields = [
        ("uid", uid), ("project", session["project_name"]), ("project_id", session["project_id"]),
        ("sources", session["sources"]), ("dates", session["dates"]), ("model", session.get("model")),
        ("cwd", session.get("cwd")), ("git_repo", session.get("git_repo")),
        ("git_branch", session.get("git_branch")), ("raw_ref", session.get("raw_ref")),
        ("restore_cmd", f"didwhat show {uid}"),
    ]
    parts = [_frontmatter(fields), f"\n# {title}\n"]
    summary = "" if session.get("summary") is None else str(session["summary"]).strip()
    if summary and summary != title:
        parts.append(f"\n{summary}\n")
    parts.append("\n## Transcript\n")
    messages = session.get("messages", [])
    if not messages:
        parts.append("\n_No messages recorded._\n")
    for message in messages:
        role, content = message["role"], message["content"]
        if role == "tool":
            parts.append(_render_tool_block(
                content, message.get("tool_name"), bool(message.get("is_error")),
                message.get("meta") or {}, uid, max_chars,
            ))
            continue
        if role == "system":
            continue
        meta = message.get("meta") or {}
        if role == "event":
            event = _inline_text(meta.get("event"))
            heading = f"Event ({event})" if event else "Event"
        else:
            heading = {"user": "User", "assistant": "Assistant"}.get(role, role or "Message")
        parts.append(f"\n### {heading}\n\n{content}\n")
    return "".join(parts).rstrip("\n") + "\n"

def _render_report_markdown(report: dict[str, Any], payload: dict[str, Any]) -> str:
    report_type = str(report.get("report_type") or "report")
    date_from, date_to = str(report.get("date_from") or ""), str(report.get("date_to") or "")
    date_label = date_from if date_from == date_to else f"{date_from}_{date_to}"
    markdown = payload.get("markdown")
    if not isinstance(markdown, str):
        markdown = payload.get("content_md") if isinstance(payload.get("content_md"), str) else ""
    title = payload.get("title")
    if not isinstance(title, str) or not title.strip():
        title = f"{report_type} · {date_label}".strip(" ·")
    fields = [
        ("report_id", str(report.get("report_id") or "")), ("report_type", report_type),
        ("date_from", date_from), ("date_to", date_to),
        ("timezone", str(report.get("timezone") or "")),
        ("revision", int(report.get("revision") or 0)), ("title", title),
    ]
    text = _frontmatter(fields) + "\n" + markdown
    return text if text.endswith("\n") else text + "\n"

def _row_value(row: Any, key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (IndexError, KeyError):
        return default
    return default if value is None else value

def _json_dict(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}

def _json_list(raw: Any) -> list[Any]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []

def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _export_key(rel_path: str, content_hash: str) -> str:
    return _hash_bytes(f"{ARCHIVE_FORMAT_VERSION}\n{rel_path}\n{content_hash}".encode("utf-8"))

def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise

def _safe_relative_path(archive_dir: Path, rel_path: Any) -> Path | None:
    if not isinstance(rel_path, str) or not rel_path:
        return None
    pure = Path(rel_path)
    if (pure.is_absolute() or ".." in pure.parts or len(pure.parts) < 2
            or pure.parts[0] not in {"sessions", "reports"}):
        return None
    try:
        target = (archive_dir / pure).resolve()
        target.relative_to(archive_dir.resolve())
    except (OSError, ValueError):
        return None
    return target

def _load_archive_documents(conn: sqlite3.Connection, wanted: list[str] | None,
                            included_only: bool, max_chars: int) -> dict[str, Any]:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
    transcript_expr = (
        "COALESCE(NULLIF(s.transcript_source_id,''), json_extract(s.meta_json,'$.transcript_source_id'))"
        if "transcript_source_id" in columns
        else "json_extract(s.meta_json,'$.transcript_source_id')"
    )
    try:
        project_names = {
            str(row["project_id"]): str(row["display_name"] or "")
            for row in conn.execute("SELECT project_id, display_name FROM projects")
        }
    except sqlite3.OperationalError:
        project_names = {}
    try:
        source_rows = conn.execute(
            "SELECT source_key, tool, instance_name, display_name, path, last_status, session_count "
            "FROM sources ORDER BY source_key"
        ).fetchall()
    except sqlite3.OperationalError:
        try:
            source_rows = conn.execute(
                "SELECT source_key, tool, instance_name, display_name, path FROM sources ORDER BY source_key"
            ).fetchall()
        except sqlite3.OperationalError:
            source_rows = []

    where, params = ["1=1"], []
    if included_only:
        where.append("s.included_in_report=1")
    if wanted is not None:
        clauses, clause_params = [], []
        for source in wanted:
            clause, values = provenance_filter(source, "p")
            clauses.append(f"({clause})")
            clause_params.extend(values)
        where.append(
            "EXISTS(SELECT 1 FROM session_provenance p WHERE p.session_uid=s.uid AND ("
            + " OR ".join(clauses) + "))"
        )
        params.extend(clause_params)
    session_rows = conn.execute(
        f"SELECT s.*, {transcript_expr} AS _archive_transcript_source_id "
        f"FROM sessions s WHERE {' AND '.join(where)} ORDER BY s.uid", params,
    ).fetchall()

    sessions_map: dict[str, dict[str, Any]] = {}
    session_docs: dict[str, bytes] = {}
    session_index: list[dict[str, Any]] = []
    for row in session_rows:
        uid = str(row["uid"])
        project_id = str(_row_value(row, "project_id", "")).strip()
        project_name = str(_row_value(row, "project_name", "")).strip()
        if not project_name and project_id in project_names:
            project_name = project_names[project_id].strip()
        project_name = project_name or "Unprojected"
        if not project_id:
            project_id = hashlib.sha1(("project:" + project_name.casefold()).encode("utf-8")).hexdigest()
        dates = [
            str(item[0]) for item in conn.execute(
                "SELECT local_date FROM session_dates WHERE session_uid=? ORDER BY local_date", (uid,)
            ).fetchall()
        ]
        primary_date = str(_row_value(row, "primary_date", "")).strip()
        if not primary_date:
            primary_date = max(dates) if dates else "unknown-date"
        if not dates:
            dates = [primary_date]
        sources = sorted({
            str(item) for item in _json_list(_row_value(row, "sources_json", "[]"))
            if item is not None and str(item)
        })
        provenance_rows = conn.execute(
            """SELECT source_id, source_tool, instance_name, native_session_id
               FROM session_provenance WHERE session_uid=? ORDER BY source_id""", (uid,)
        ).fetchall()
        provenance_ids = [str(item["source_id"]) for item in provenance_rows]
        if not sources:
            sources = sorted({
                str(item["source_tool"]) + (
                    f":{item['instance_name']}" if str(item["instance_name"]) != "default" else ""
                )
                for item in provenance_rows
            })
        transcript_id = str(_row_value(row, "_archive_transcript_source_id", "") or "").strip()
        if transcript_id not in provenance_ids and provenance_ids:
            primary = (
                str(_row_value(row, "primary_source_tool", "")),
                str(_row_value(row, "primary_instance", "default")),
                str(_row_value(row, "native_session_id", "")),
            )
            transcript_id = next((
                str(item["source_id"]) for item in provenance_rows
                if (str(item["source_tool"]), str(item["instance_name"]),
                    str(item["native_session_id"])) == primary
            ), provenance_ids[0])
        if not transcript_id and provenance_ids:
            transcript_id = provenance_ids[0]
        messages: list[dict[str, Any]] = []
        if transcript_id:
            for message in conn.execute(
                """SELECT seq, role, content, tool_name, is_error, meta_json
                   FROM source_messages WHERE source_id=? ORDER BY seq""", (transcript_id,)
            ).fetchall():
                messages.append({
                    "seq": message["seq"], "role": str(message["role"] or ""),
                    "content": "" if message["content"] is None else str(message["content"]),
                    "tool_name": message["tool_name"], "is_error": bool(message["is_error"]),
                    "meta": _json_dict(message["meta_json"]),
                })

        title = str(_row_value(row, "title", "")).strip()
        session = {
            "uid": uid, "project_id": project_id, "project_name": project_name,
            "primary_date": primary_date, "dates": dates, "sources": sources,
            "title": title, "summary": _row_value(row, "summary", ""), "messages": messages,
            **{key: _row_value(row, key, None) for key in (
                "model", "cwd", "git_repo", "git_branch", "raw_ref"
            )},
        }
        data = _render_session_markdown(session, max_chars).encode("utf-8")
        content_hash = _hash_bytes(data)
        rel_path = (
            f"sessions/{_safe_slug(project_name, 80, 'project')}-"
            f"{_safe_slug(project_id, 8, 'noproject')}/"
            f"{_safe_slug(primary_date, 32, 'unknown-date')}_{_safe_slug(uid, 12, 'session')}.md"
        )
        sessions_map[uid] = {
            "export_key": _export_key(rel_path, content_hash), "content_hash": content_hash,
            "rel_path": rel_path, "project_id": project_id, "project_name": project_name,
            "primary_date": primary_date, "sources": sources,
        }
        session_docs[uid] = data
        session_index.append({
            "uid": uid, "project_id": project_id, "project_name": project_name,
            "primary_date": primary_date, "title": title or f"Session {uid[:8]}",
            "sources": sources, "rel_path": rel_path,
        })

    reports_map: dict[str, dict[str, Any]] = {}
    report_docs: dict[str, bytes] = {}
    report_index: list[dict[str, Any]] = []
    for row in conn.execute(
        """SELECT report_id, report_type, date_from, date_to, timezone,
                  payload_json, revision FROM reports ORDER BY report_id"""
    ).fetchall():
        report_id = str(row["report_id"])
        report = {
            "report_id": report_id, "report_type": str(row["report_type"] or "report"),
            "date_from": str(row["date_from"] or ""), "date_to": str(row["date_to"] or ""),
            "timezone": str(row["timezone"] or ""), "revision": int(row["revision"] or 0),
        }
        payload = _json_dict(row["payload_json"])
        data = _render_report_markdown(report, payload).encode("utf-8")
        content_hash = _hash_bytes(data)
        date_label = report["date_from"] if report["date_from"] == report["date_to"] else (
            f"{report['date_from']}_{report['date_to']}"
        )
        rel_path = (
            f"reports/{_safe_slug(date_label, 48, 'unknown-date')}_"
            f"{_safe_slug(report['report_type'], 32, 'report')}_"
            f"{_safe_slug(report_id, 8, 'report')}.md"
        )
        reports_map[report_id] = {
            "export_key": _export_key(rel_path, content_hash), "content_hash": content_hash,
            "rel_path": rel_path, "revision": report["revision"],
        }
        report_docs[report_id] = data
        title = payload.get("title")
        if not isinstance(title, str) or not title.strip():
            title = f"{report['report_type']} · {date_label}".strip(" ·")
        report_index.append({
            "report_id": report_id, "report_type": report["report_type"],
            "date_from": report["date_from"], "date_to": report["date_to"],
            "date_label": date_label, "revision": report["revision"],
            "title": title.strip(), "rel_path": rel_path,
        })

    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add_source(key: str, tool: str, instance: str, display: str, path: str) -> None:
        identity = (tool.lower(), instance.lower())
        if identity in seen:
            return
        seen.add(identity)
        entries.append({
            "source_key": key, "tool": tool, "instance_name": instance,
            "display_name": display, "path": path,
        })

    detected_unadapted_sources: list[dict[str, Any]] = []
    for row in source_rows:
        entry = {
            "source_key": str(row["source_key"]), "tool": str(row["tool"] or ""),
            "instance_name": str(row["instance_name"] or "default"),
            "display_name": str(row["display_name"] or row["source_key"]), "path": str(row["path"] or ""),
        }
        if (str(_row_value(row, "last_status", "") or "") == "detected_unadapted"
                and int(_row_value(row, "session_count", 0) or 0) == 0):
            detected_unadapted_sources.append(entry)
            continue
        add_source(entry["source_key"], entry["tool"], entry["instance_name"],
                   entry["display_name"], entry["path"])
    try:
        provenance_sources = conn.execute(
            """SELECT DISTINCT source_tool, instance_name
               FROM session_provenance ORDER BY source_tool, instance_name"""
        ).fetchall()
    except sqlite3.OperationalError:
        provenance_sources = []
    for row in provenance_sources:
        tool, instance = str(row["source_tool"] or ""), str(row["instance_name"] or "default")
        add_source(tool if instance == "default" else f"{tool}:{instance}", tool, instance,
                   tool if instance == "default" else f"{tool}:{instance}", "")
    entries.sort(key=lambda item: (item["source_key"].lower(), item["source_key"]))
    included_sources = [
        entry for entry in entries
        if wanted is None or any(
            matches_source(source, entry["tool"], entry["instance_name"]) for source in wanted
        )
    ]
    excluded_sources = [entry for entry in entries if entry not in included_sources]
    return {
        "sessions_map": sessions_map, "session_docs": session_docs, "session_index": session_index,
        "reports_map": reports_map, "report_docs": report_docs, "report_index": report_index,
        "included_sources": included_sources, "excluded_sources": excluded_sources,
        "detected_unadapted_sources": detected_unadapted_sources,
        "sources_included": [item["source_key"] for item in included_sources],
        "sources_excluded": [item["source_key"] for item in excluded_sources],
    }

def _render_index(documents: dict[str, Any]) -> str:
    sessions = sorted(documents["session_index"], key=lambda item: (
        item["project_name"].casefold(), item["project_id"], item["primary_date"], item["uid"],
    ))
    reports = sorted(documents["report_index"], key=lambda item: (
        item["date_from"], item["date_to"], item["report_type"], item["report_id"],
    ))
    projects: dict[tuple[str, str], list[dict[str, Any]]] = {}
    dates: dict[str, list[dict[str, Any]]] = {}
    for session in sessions:
        projects.setdefault((session["project_name"], session["project_id"]), []).append(session)
        dates.setdefault(session["primary_date"], []).append(session)
    lines = [
        "# DidWhat Archive", "", f"Format version: {ARCHIVE_FORMAT_VERSION}", "", "## Summary", "",
        f"- Sessions: {len(sessions)}", f"- Projects: {len(projects)}", f"- Reports: {len(reports)}",
        f"- Included sources: {len(documents['included_sources'])}",
        f"- Excluded sources: {len(documents['excluded_sources'])}",
        "", "## Sources", "", "### Included Harnesses", "",
    ]

    def source_lines(items: list[dict[str, Any]]) -> list[str]:
        if not items:
            return ["_None._"]
        return [
            f"- `{item['source_key']}` — {_md_link_text(item['display_name'])} "
            f"(harness: `{item['tool']}`, instance: `{item['instance_name']}`), "
            f"native directory: {_md_code(item['path']) if item.get('path') else '_not recorded_'}"
            for item in items
        ]

    lines.extend(source_lines(documents["included_sources"]))
    if documents.get("detected_unadapted_sources"):
        lines.extend(["", "### Detected (Unadapted)", ""])
        lines.extend(source_lines(documents["detected_unadapted_sources"]))
    lines.extend(["", "### Excluded Harnesses", ""])
    lines.extend(source_lines(documents["excluded_sources"]))
    lines.extend(["", "## Projects", ""])
    if not projects:
        lines.append("_No sessions._")
    for (project_name, project_id), items in sorted(
        projects.items(), key=lambda pair: (pair[0][0].casefold(), pair[0][1]),
    ):
        lines.append(f"### {_md_link_text(project_name)} (`{project_id[:8]}`)")
        lines.append("")
        for item in items:
            lines.append(
                f"- {item['primary_date']} — [{_md_link_text(item['title'])}]"
                f"({item['rel_path']}) — `{item['uid']}` "
                f"(sources: {', '.join(item['sources']) or 'none'})"
            )
        lines.append("")
    lines.extend(["## Dates", ""])
    if not dates:
        lines.append("_No sessions._")
    for day in sorted(dates):
        lines.extend([f"### {day}", ""])
        for item in sorted(dates[day], key=lambda row: (row["project_name"].casefold(), row["uid"])):
            lines.append(
                f"- [{_md_link_text(item['project_name'])} · {_md_link_text(item['title'])}]"
                f"({item['rel_path']}) — `{item['uid']}`"
            )
        lines.append("")
    lines.extend(["## Reports", ""])
    if not reports:
        lines.append("_No reports._")
    for item in reports:
        lines.append(
            f"- [{_md_link_text(item['title'])}]({item['rel_path']}) — "
            f"{item['report_type']}, {item['date_label']}, revision {item['revision']} "
            f"(`{item['report_id']}`)"
        )
    return "\n".join(lines).rstrip("\n") + "\n"

def _delete_orphan_markdown(archive_dir: Path, new_paths: set[str], old_valid: bool) -> tuple[int, int]:
    removed = {"sessions": 0, "reports": 0}
    if not old_valid:
        return 0, 0
    prefixes = {
        "sessions": (b"---\nuid: ", b"---\r\nuid: "),
        "reports": (b"---\nreport_id: ", b"---\r\nreport_id: "),
    }
    for root_name in ("sessions", "reports"):
        root = archive_dir / root_name
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            try:
                rel_path = path.relative_to(archive_dir).as_posix()
            except ValueError:
                continue
            if rel_path in new_paths or not path.is_file():
                continue
            try:
                with path.open("rb") as handle:
                    head = handle.read(64)
            except OSError:
                continue
            if not head.startswith(prefixes[root_name]):
                continue
            try:
                path.unlink()
                removed[root_name] += 1
            except OSError:
                continue
    return removed["sessions"], removed["reports"]

def _prune_empty_directories(archive_dir: Path) -> None:
    for root_name in ("sessions", "reports"):
        root = archive_dir / root_name
        if not root.is_dir():
            continue
        directories = sorted(
            (path for path in root.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts), reverse=True,
        )
        for directory in directories:
            try:
                directory.rmdir()
            except OSError:
                continue

def _write_changed(archive_dir: Path, entries: dict[str, dict[str, Any]], docs: dict[str, bytes],
                   old_entries: dict[str, Any], full: bool) -> tuple[int, int]:
    written = skipped = 0
    for key in sorted(entries):
        entry = entries[key]
        target = archive_dir.joinpath(*entry["rel_path"].split("/"))
        old_entry = old_entries.get(key)
        can_skip = (
            not full and isinstance(old_entry, dict)
            and old_entry.get("export_key") == entry["export_key"]
            and old_entry.get("rel_path") == entry["rel_path"] and target.is_file()
        )
        if can_skip and old_entry.get("content_hash"):
            try:
                can_skip = _hash_bytes(target.read_bytes()) == old_entry["content_hash"]
            except OSError:
                can_skip = False
        if can_skip:
            skipped += 1
        else:
            _atomic_write_bytes(target, docs[key])
            written += 1
    return written, skipped

def _remove_stale(archive_dir: Path, old_map: dict[str, Any], new_map: dict[str, Any],
                  new_paths: set[str]) -> int:
    protected = {
        os.path.normcase(str(path)) for rel in new_paths
        if (path := _safe_relative_path(archive_dir, rel)) is not None
    }
    removed = 0
    for key in sorted(old_map):
        old_entry = old_map.get(key)
        if not isinstance(old_entry, dict):
            continue
        old_rel = old_entry.get("rel_path")
        current = new_map.get(key)
        if current is not None and current.get("rel_path") == old_rel:
            continue
        if not isinstance(old_rel, str) or old_rel in new_paths:
            continue
        target = _safe_relative_path(archive_dir, old_rel)
        if target is None or os.path.normcase(str(target)) in protected:
            continue
        try:
            target.unlink()
            removed += 1
        except FileNotFoundError:
            removed += 1
        except OSError as exc:
            raise OSError(f"Failed to remove stale archive file {target}: {exc}") from exc
    return removed

def export_archive(
    store: Any, config: Any, *, output_dir: Path | str | None = None, full: bool = False,
    source_keys: Iterable[str] | None = None, included_only: bool = True,
    max_tool_output_chars: int = 2000,
) -> dict[str, Any]:
    """Export deterministic Markdown archive incrementally (or fully)."""
    started = time.perf_counter()
    wanted: list[str] | None = None
    if source_keys is not None:
        selected = {str(key).strip().lower() for key in source_keys if str(key).strip()}
        if not selected:
            raise ValueError(
                "An explicit source selection must not be empty; omit it to export all sources"
            )
        wanted = sorted(selected)
    limit = max(0, int(max_tool_output_chars))
    archive_dir = get_archive_dir(config, output_dir)
    validate_archive_dir(archive_dir)
    index_path, manifest_path = archive_dir / "INDEX.md", archive_dir / "manifest.json"
    with store.connection() as conn:
        documents = _load_archive_documents(conn, wanted, bool(included_only), limit)

    old_manifest = _read_manifest_file(manifest_path)
    old_sessions = old_manifest.get("sessions") if isinstance(old_manifest, dict) else None
    old_reports = old_manifest.get("reports") if isinstance(old_manifest, dict) else None
    old_sessions = old_sessions if isinstance(old_sessions, dict) else {}
    old_reports = old_reports if isinstance(old_reports, dict) else {}
    old_valid = bool(
        isinstance(old_manifest, dict)
        and old_manifest.get("format_version") == ARCHIVE_FORMAT_VERSION
        and isinstance(old_manifest.get("last_export_at_ms"), int)
        and not isinstance(old_manifest.get("last_export_at_ms"), bool)
    )
    sessions_map, reports_map = documents["sessions_map"], documents["reports_map"]
    sessions_written, sessions_skipped = _write_changed(
        archive_dir, sessions_map, documents["session_docs"], old_sessions, bool(full)
    )
    reports_written, reports_skipped = _write_changed(
        archive_dir, reports_map, documents["report_docs"], old_reports, bool(full)
    )
    new_session_paths = {entry["rel_path"] for entry in sessions_map.values()}
    new_report_paths = {entry["rel_path"] for entry in reports_map.values()}
    new_paths = new_session_paths | new_report_paths
    sessions_removed = _remove_stale(archive_dir, old_sessions, sessions_map, new_session_paths)
    reports_removed = _remove_stale(archive_dir, old_reports, reports_map, new_report_paths)
    if full:
        orphan_sessions, orphan_reports = _delete_orphan_markdown(archive_dir, new_paths, old_valid)
        sessions_removed += orphan_sessions
        reports_removed += orphan_reports
    _prune_empty_directories(archive_dir)

    index_bytes = _render_index(documents).encode("utf-8")
    try:
        existing_index = index_path.read_bytes() if index_path.is_file() else None
    except OSError:
        existing_index = None
    new_manifest = {
        "format_version": ARCHIVE_FORMAT_VERSION,
        "last_export_at_ms": old_manifest.get("last_export_at_ms") if old_valid else None,
        "selection_signature": {
            "source_keys": wanted, "included_only": bool(included_only),
            "max_tool_output_chars": limit,
        },
        "sources_included": documents["sources_included"],
        "sources_excluded": documents["sources_excluded"],
        "sessions": {key: sessions_map[key] for key in sorted(sessions_map)},
        "reports": {key: reports_map[key] for key in sorted(reports_map)},
    }
    old_without_timestamp = (
        {key: value for key, value in old_manifest.items() if key != "last_export_at_ms"}
        if isinstance(old_manifest, dict) else None
    )
    new_without_timestamp = {
        key: value for key, value in new_manifest.items() if key != "last_export_at_ms"
    }
    structural_changed = (not old_valid) or old_without_timestamp != new_without_timestamp
    any_change = bool(sessions_written or reports_written or sessions_removed or reports_removed)
    index_dirty = bool(
        full or existing_index != index_bytes or existing_index is None
        or structural_changed or any_change
    )
    if full or structural_changed or index_dirty or any_change:
        new_manifest["last_export_at_ms"] = int(time.time() * 1000)
        manifest_bytes = (
            json.dumps(new_manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")
        _atomic_write_bytes(manifest_path, manifest_bytes)
    index_written = False
    if index_dirty:
        _atomic_write_bytes(index_path, index_bytes)
        index_written = True
    return {
        "archive_dir": str(archive_dir),
        "index_path": str(index_path),
        "manifest_path": str(manifest_path),
        "mode": "full" if full else "incremental",
        "sessions_total": len(sessions_map),
        "sessions_written": sessions_written,
        "sessions_skipped": sessions_skipped,
        "sessions_removed": sessions_removed,
        "reports_total": len(reports_map),
        "reports_written": reports_written,
        "reports_skipped": reports_skipped,
        "reports_removed": reports_removed,
        "index_written": index_written,
        "total_bytes": _total_bytes(archive_dir),
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }
