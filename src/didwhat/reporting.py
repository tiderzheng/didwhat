from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from didwhat.pagination import budget_page
from didwhat.report_execution import normalized_execution
from didwhat.source_filter import provenance_filter, source_sync_errors


def period_bounds(start: str, end: str, timezone: str) -> tuple[int, int, str, str]:
    first = datetime.fromisoformat(start)
    after = datetime.fromisoformat(end) + timedelta(days=1)
    if timezone == "local":
        first, after = first.astimezone(), after.astimezone()
    else:
        try:
            zone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Unknown timezone; use an IANA name such as UTC or Asia/Shanghai, or local") from exc
        first, after = first.replace(tzinfo=zone), after.replace(tzinfo=zone)
    return int(first.timestamp() * 1000), int(after.timestamp() * 1000), first.isoformat(), after.isoformat()


EVIDENCE_FILTER = """m.role!='system' AND ((m.timestamp_ms>=? AND m.timestamp_ms<?) OR m.timestamp_ms IS NULL OR m.timestamp_ms=0)
    AND (r.countable OR json_extract(m.meta_json,'$.event') IN ('diff','turn_summary','queue_failure'))"""
DATED_EVIDENCE_FILTER = """m.role!='system' AND (m.timestamp_ms>=? AND m.timestamp_ms<?)
    AND (r.countable OR json_extract(m.meta_json,'$.event') IN ('diff','turn_summary','queue_failure'))"""
REGISTRY_SQL = """WITH registry AS (
    SELECT json_extract(value,'$.source_id') AS source_id, json_extract(value,'$.uid') AS uid,
      json_extract(value,'$.project_id') AS project_id, json_extract(value,'$.countable') AS countable
    FROM json_each(?)
)"""


def count_evidence(conn, registry, first_ms, after_ms, *, dated_only=False):
    condition = DATED_EVIDENCE_FILTER if dated_only else EVIDENCE_FILTER
    return conn.execute(REGISTRY_SQL + "SELECT count(*) FROM source_messages m JOIN registry r ON r.source_id=m.source_id WHERE " + condition,
        (json.dumps(registry), first_ms, after_ms)).fetchone()[0]


def evidence_page(conn, registry, first_ms, after_ms, total, max_chars, offset=0, char_offset=0, *, dated_only=False):
    """Shared bounded reader; generation reuses a captured registry without rescanning transcript richness."""
    condition = DATED_EVIDENCE_FILTER if dated_only else EVIDENCE_FILTER
    metadata = conn.execute(REGISTRY_SQL + """SELECT r.uid, r.project_id, m.source_id, m.seq, m.role, m.timestamp_ms, m.tool_name, m.is_error, m.meta_json,
        v.content_version,v.chars AS indexed_chars FROM source_messages m JOIN registry r ON r.source_id=m.source_id
        LEFT JOIN report_message_versions v ON v.source_id=m.source_id AND v.seq=m.seq WHERE """ + condition + """
        ORDER BY (m.timestamp_ms IS NULL OR m.timestamp_ms=0), m.timestamp_ms DESC, r.uid, m.source_id, m.seq DESC LIMIT 400 OFFSET ?""",
        (json.dumps(registry), first_ms, after_ms, offset)).fetchall()
    entries, used = [], 0
    for index, message in enumerate(metadata):
        begin = char_offset if index == 0 else 0
        failed, _ = normalized_execution(conn, message) if message["role"] == "tool" else (bool(message["is_error"]), None)
        body = conn.execute(
            """SELECT unicode_substr(content,?,?) AS content,
                COALESCE(?,unicode_length(content)) AS content_length
                FROM source_messages m WHERE source_id=? AND seq=?""",
            (begin + 1, max_chars + 1, message["indexed_chars"], message["source_id"], message["seq"])).fetchone()
        entry = {key: message[key] for key in message.keys() if key not in {"meta_json", "indexed_chars"}}
        entry.update(content=body["content"], content_length=body["content_length"], content_offset=begin,
            meta=json.loads(message["meta_json"]), is_error=failed,
            scope="period" if message["timestamp_ms"] else "undated_context",
            evidence_id=json.dumps([message["uid"], message["source_id"], message["seq"]], separators=(",", ":")))
        entries.append(entry)
        used += min(max_chars - used, max(0, body["content_length"] - begin))
        if used >= max_chars:
            break
    return budget_page(entries, total, offset, char_offset, 400, max_chars)


def evidence_issues(projects):
    """Session-level coverage gaps, independent of whether dated facts can be generated."""
    issues = []
    for project in projects:
        for session in project["sessions"]:
            if not session["undated_message_count"] and not session["evidence_incomplete"]:
                continue
            issue = {key: session[key] for key in (
                "uid", "title", "dated_message_count", "undated_message_count", "evidence_incomplete")}
            issue.update(project_id=project["project_id"], project_name=project["project_name"],
                sources=[{key: source[key] for key in (
                    "source_id", "tool", "instance", "extraction", "date_precision", "evidence_incomplete")}
                    for source in session["sources"]])
            issues.append(issue)
    return sorted(issues, key=lambda issue: (issue["project_name"], issue["title"], issue["uid"]))


def build_report_evidence(service, start: str, end: str, timezone: str, project_id: str | None,
                          source: str | None, search: str | None, max_chars: int,
                          offset: int, char_offset: int, *, include_messages: bool = True,
                          project_ids=None, excluded_project_ids=()) -> dict:
    """Count in SQLite; fetch only the current evidence page and its bounded text."""
    first_ms, after_ms, first_iso, after_iso = period_bounds(start, end, timezone)
    groups: dict[str, dict] = {}
    input_revision = []
    registry = []
    sync_errors: dict[str, str] = {}
    with service.store.connection() as conn:
        where, params = service._build_session_filter_sql(None, None, source=source, search=search,
            included_only=True, project_id=project_id)
        if project_ids is not None:
            where += " AND s.project_id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(sorted(project_ids)))
        if excluded_project_ids:
            where += " AND s.project_id NOT IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(sorted(excluded_project_ids)))
        if timezone == "local":
            activity = "EXISTS(SELECT 1 FROM session_dates WHERE session_uid=s.uid AND local_date BETWEEN ? AND ?)"
            activity_params = [start, end]
        else:
            activity = "((s.started_at_ms>=? AND s.started_at_ms<?) OR (s.ended_at_ms>=? AND s.ended_at_ms<?))"
            activity_params = [first_ms, after_ms, first_ms, after_ms]
        source_clause, source_params = provenance_filter(source)
        candidate = f"""EXISTS(SELECT 1 FROM source_messages m JOIN session_provenance p ON p.source_id=m.source_id
                       WHERE p.session_uid=s.uid AND m.timestamp_ms>=? AND m.timestamp_ms<? AND {source_clause})"""
        rows = conn.execute(
            f"SELECT s.* FROM sessions s WHERE {where} AND ({candidate} OR {activity}) ORDER BY s.ended_at_ms DESC, s.uid",
            params + [first_ms, after_ms] + source_params + activity_params,
        ).fetchall()
        sync_errors = source_sync_errors(conn.execute("SELECT * FROM sources"), source)
        for row in rows:
            inputs = []
            for p in conn.execute(f"SELECT * FROM session_provenance p WHERE session_uid=? AND {source_clause} ORDER BY source_id",
                                  [row["uid"], *source_params]):
                payload = json.loads(p["payload_json"])
                stats = payload.get("report_stats") or conn.execute(
                    "SELECT count(*) AS count, COALESCE(sum(unicode_length(content)),0) AS chars FROM source_messages WHERE source_id=? AND role!='system'",
                    (p["source_id"],),
                ).fetchone()
                inputs.append(dict(p, payload=payload, count=stats["count"], chars=stats["chars"]))
            native = [p for p in inputs if p["source_tool"] != "orca" and not p["payload"].get("legacy_index")]
            streams = {}
            for p in native or inputs:
                identity = (p["source_tool"], p["native_session_id"], "" if p["source_tool"] == "codex" else p["instance_name"])
                score = (not p["payload"].get("evidence_incomplete"), p["chars"], p["count"], p["payload"]["ended_at_ms"])
                if identity not in streams or score > streams[identity][0]:
                    streams[identity] = (score, p)
            selected = [(p, True) for _, p in streams.values()]
            if native:
                selected += [(p, False) for p in inputs if p["source_tool"] == "orca"]
            source_registry = []
            incomplete = False
            totals = {key: 0 for key in ("dated", "undated", "turns", "tools", "errors", "retries", "diffs")}
            for p, countable in selected:
                extra = "" if countable else "AND json_extract(meta_json,'$.event') IN ('diff','turn_summary','queue_failure')"
                stat = conn.execute(
                    f"""WITH marks AS (
                        SELECT role, is_error, COALESCE(json_extract(meta_json,'$.event'),'') AS event,
                          COALESCE(timestamp_ms>=? AND timestamp_ms<?,0) AS dated,
                          (timestamp_ms IS NULL OR timestamp_ms=0) AS undated
                        FROM source_messages WHERE source_id=? AND role!='system'
                          AND ((timestamp_ms>=? AND timestamp_ms<?) OR timestamp_ms IS NULL OR timestamp_ms=0) {extra}
                    ) SELECT COALESCE(sum(dated),0) AS dated, COALESCE(sum(undated),0) AS undated,
                        COALESCE(sum(dated AND role='user'),0) AS turns,
                        COALESCE(sum(dated AND event='tool_call'),0) AS tools,
                        COALESCE(sum(dated AND is_error AND event!='retry'),0) AS errors,
                        COALESCE(sum(dated AND event='retry'),0) AS retries,
                        COALESCE(sum(dated AND event='diff'),0) AS diffs FROM marks""",
                    (first_ms, after_ms, p["source_id"], first_ms, after_ms),
                ).fetchone()
                totals["dated"] += stat["dated"]
                totals["undated"] += stat["undated"]
                if countable:
                    for key in ("turns", "tools", "errors", "retries", "diffs"):
                        totals[key] += stat[key]
                payload = p["payload"]
                incomplete |= bool(payload.get("evidence_incomplete"))
                source_registry.append({
                    "source_id": p["source_id"], "tool": p["source_tool"], "instance": p["instance_name"],
                    "native_session_id": p["native_session_id"], "raw_ref": payload.get("raw_ref"),
                    "extraction": payload.get("meta", {}).get("extraction"),
                    "date_precision": payload.get("meta", {}).get("date_precision"),
                    "evidence_incomplete": bool(payload.get("evidence_incomplete")),
                    "countable": countable,
                })
                registry.append({"source_id": p["source_id"], "uid": row["uid"], "project_id": row["project_id"], "countable": countable})
            incomplete |= not totals["dated"] and not totals["undated"]
            input_revision.append([row["uid"], row["evidence_revision"], row["project_id"]])
            identity = row["project_id"]
            group = groups.setdefault(identity, {
                "project_id": identity, "project_key": row["project_key"], "project_name": row["project_name"],
                "session_count": 0, "turn_count": 0, "tool_call_count": 0, "friction_events": 0,
                "diff_events": 0, "dated_message_count": 0, "undated_message_count": 0,
                "evidence_incomplete": False, "sessions": [], "sources": set(), "evidence": [],
            })
            group["session_count"] += 1
            group["turn_count"] += totals["turns"]
            group["tool_call_count"] += totals["tools"]
            group["friction_events"] += totals["errors"] + totals["retries"]
            group["diff_events"] += totals["diffs"]
            group["dated_message_count"] += totals["dated"]
            group["undated_message_count"] += totals["undated"]
            group["evidence_incomplete"] |= incomplete
            group["sources"].update(p["source_tool"] for p, _ in selected)
            title = row["title"] if not source else max((p for p, _ in selected), key=lambda p: p["chars"])["payload"].get("title", "")
            group["sessions"].append({
                "uid": row["uid"], "title": title, "sources": source_registry,
                "dated_message_count": totals["dated"], "undated_message_count": totals["undated"],
                "evidence_incomplete": incomplete,
            })
        total = sum(p["dated_message_count"] + p["undated_message_count"] for p in groups.values())
        page = evidence_page(conn, registry, first_ms, after_ms, total, max_chars, offset, char_offset) if include_messages else {
            "messages": [], "has_more": bool(total), "message_count": 0,
        }
    for event in page.pop("messages"):
        groups[event["project_id"]]["evidence"].append(event)
    projects = sorted(groups.values(), key=lambda p: (-p["session_count"], p["project_name"], p["project_id"]))
    for project in projects:
        project["sources"] = sorted(project["sources"])
    undated_count = sum(p["undated_message_count"] for p in projects)
    input_complete = not undated_count and not any(p["evidence_incomplete"] for p in projects) and not sync_errors
    return {
        "date_from": start, "date_to": end, "timezone": timezone,
        "period_start": first_iso, "period_end_exclusive": after_iso,
        "counter_scope": "period", "included_only": True, "input_revision": input_revision,
        "total_message_count": total, "undated_message_count": undated_count,
        "complete": include_messages and not page["has_more"] and offset == 0 and char_offset == 0 and input_complete,
        "input_complete": input_complete, "source_sync_errors": sync_errors, "projects": projects,
        "evidence_issues": evidence_issues(projects), **page,
    }
