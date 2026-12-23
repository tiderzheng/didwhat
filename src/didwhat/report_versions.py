"""Versioned, scope-first evidence manifests without reading unchanged source TEXT."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from didwhat.report_models import json_text
from didwhat.report_execution import normalized_execution, remember_execution_check
from didwhat.reporting import REGISTRY_SQL, period_bounds


def version_row(source_id, seq, role, content, timestamp_ms, tool_name, is_error, meta):
    event = meta.get("event", "")
    # Content identities are computed on ingestion, not on every report/read.
    version = hashlib.sha256(json_text([role, content, timestamp_ms, tool_name, bool(is_error), event]).encode("utf-8")).hexdigest()
    return source_id, seq, version, len(content), timestamp_ms, role, tool_name, int(is_error), event


def index_messages(conn, source_id, messages):
    conn.executemany("INSERT OR REPLACE INTO report_message_versions VALUES (?,?,?,?,?,?,?,?,?)",
        (version_row(source_id, m.seq, m.role, m.content, m.timestamp_ms, m.tool_name, m.is_error, m.meta) for m in messages))
    for message in messages:
        if message.role == "tool" and not message.is_error and message.meta.get("event") != "tool_call":
            version = version_row(source_id, message.seq, message.role, message.content, message.timestamp_ms,
                message.tool_name, message.is_error, message.meta)[2]
            remember_execution_check(conn, source_id, message.seq, version, message.meta)
    conn.execute("INSERT OR IGNORE INTO report_index_sources VALUES (?)", (source_id,))


def ensure_source_versions(conn, source_ids, first, after):
    """Old indexes are filled only for selected sources; unchanged messages keep their identity."""
    missing = conn.execute("""SELECT p.source_id FROM session_provenance p
        LEFT JOIN report_index_sources i ON i.source_id=p.source_id
        WHERE i.source_id IS NULL AND p.source_id IN (SELECT value FROM json_each(?))""", (json_text(sorted(set(source_ids))),)).fetchall()
    for source in missing:
        source_id = source[0]
        rows = conn.execute("""SELECT m.* FROM source_messages m LEFT JOIN report_message_versions v
            ON v.source_id=m.source_id AND v.seq=m.seq WHERE m.source_id=? AND v.source_id IS NULL
            AND m.timestamp_ms>=? AND m.timestamp_ms<? ORDER BY m.seq""", (source_id, first, after))
        for row in rows:
            conn.execute("INSERT INTO report_message_versions VALUES (?,?,?,?,?,?,?,?,?)", version_row(source_id,
                row["seq"], row["role"], row["content"], row["timestamp_ms"], row["tool_name"], row["is_error"], json.loads(row["meta_json"])))
        unindexed = conn.execute("""SELECT 1 FROM source_messages m LEFT JOIN report_message_versions v
            ON v.source_id=m.source_id AND v.seq=m.seq WHERE m.source_id=? AND v.source_id IS NULL LIMIT 1""", (source_id,)).fetchone()
        if unindexed is None:
            conn.execute("INSERT OR IGNORE INTO report_index_sources VALUES (?)", (source_id,))


def _day(timestamp_ms, timezone):
    if timezone == "local":
        return datetime.fromtimestamp(timestamp_ms / 1000).astimezone().date().isoformat()
    return datetime.fromtimestamp(timestamp_ms / 1000, ZoneInfo(timezone)).date().isoformat()


def indexed_plan(service, request, groups, *, confirmed=False):
    """One metadata pass for all active project-days. No calendar-by-project loop."""
    registry, source_meta, sessions = [], {}, {}
    for project in groups.values():
        for session in project["sessions"]:
            sessions[session["uid"]] = session
            for source in session["sources"]:
                registry.append({"uid": session["uid"], "project_id": project["project_id"],
                    "source_id": source["source_id"], "countable": source["countable"]})
                source_meta[session["uid"], source["source_id"]] = [session["uid"], source["source_id"], source["tool"], source["instance"],
                    source["native_session_id"], source["evidence_incomplete"], source["extraction"], source["date_precision"]]
    first, after, _, _ = period_bounds(request["date_from"], request["date_to"], request["timezone"])
    accumulators, daily, units = {}, {}, {}
    corrections = 0
    countable_sources = {(r["uid"], r["source_id"]) for r in registry if r["countable"]}

    def accumulator():
        return {"digest": hashlib.sha256(), "uids": set(), "sources": set(), "count": 0, "chars": 0}

    with service.store.connection() as conn:
        ensure_source_versions(conn, [r["source_id"] for r in registry], first, after)
        rows = conn.execute(REGISTRY_SQL + """SELECT r.uid,r.project_id,v.* FROM report_message_versions v
            JOIN registry r ON r.source_id=v.source_id WHERE v.role!='system' AND v.timestamp_ms>=? AND v.timestamp_ms<?
            AND (r.countable OR v.event IN ('diff','turn_summary','queue_failure')) ORDER BY r.uid,v.source_id,v.seq""",
            (json_text(registry), first, after))
        for row in rows:
            pid, uid, sid = row["project_id"], row["uid"], row["source_id"]
            version = row["content_version"]
            if row["role"] == "tool" and not row["is_error"] and row["event"] != "tool_call":
                failed, version = normalized_execution(conn, row)
                corrections += int(failed)
                if failed and (uid, sid) in countable_sources:
                    groups[pid]["friction_events"] = groups[pid].get("friction_events", 0) + 1
            day = _day(row["timestamp_ms"], request["timezone"])
            header = json_text([uid, sid, row["seq"], version]).encode("utf-8") + b"\n"
            for key, target in ((pid, accumulators), ((pid, day), daily), ((pid, day, uid), units)):
                current = target.setdefault(key, accumulator())
                current["digest"].update(header)
                current["uids"].add(uid)
                current["sources"].add((uid, sid))
                current["count"] += 1
                current["chars"] += row["chars"]

    def project_value(pid, current):
        current = current or accumulator()
        return {"project_id": pid, "uids": sorted(current["uids"]),
            "sources": sorted((source_meta[k] for k in current["sources"]), key=lambda s: (s[0], s[1])),
            "evidence_digest": current["digest"].hexdigest(),
            "incomplete": any(source_meta[k][5] for k in current["sources"])}

    def manifest(start, end, project_values, is_confirmed):
        if not is_confirmed:
            project_values = [dict(value, contexts=[[uid, sessions[uid]["title"]] for uid in value["uids"]]) for value in project_values]
        return {"version": 2, "date_from": start, "date_to": end, "timezone": request["timezone"],
            "source": request.get("source"), "search": request.get("search"), "confirmed_scope": is_confirmed,
            "projects": project_values, "source_sync_errors": {}}

    period = manifest(request["date_from"], request["date_to"],
        [project_value(pid, accumulators.get(pid)) for pid in sorted(groups)], confirmed)
    days = {pid: {} for pid in groups}
    for (pid, day), current in daily.items():
        days[pid][day] = {"sessions": [sessions[uid] for uid in sorted(current["uids"])],
            "manifest": manifest(day, day, [project_value(pid, current)], True)}
    unit_versions = {}
    for (pid, day, uid), current in units.items():
        unit_versions[pid, day, uid] = {"digest": current["digest"].hexdigest(), "count": current["count"], "chars": current["chars"],
            "sources": sorted((source_meta[k] for k in current["sources"]), key=lambda s: (s[0], s[1]))}
    return {"period_manifest": period, "days": days, "units": unit_versions,
        "active_project_days": len(daily), "dated_message_count": sum(a["count"] for a in accumulators.values()),
        "execution_corrections": corrections}


def empty_day_manifest(request, project_id, day):
    return {"version": 2, "date_from": day, "date_to": day, "timezone": request["timezone"], "source": request.get("source"),
        "search": request.get("search"), "confirmed_scope": True, "source_sync_errors": {},
        "projects": [{"project_id": project_id, "uids": [], "sources": [], "evidence_digest": hashlib.sha256().hexdigest(), "incomplete": False}]}
