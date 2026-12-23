from __future__ import annotations

import hashlib
import json

from didwhat.report_input import capture_input
from didwhat.report_models import json_text
from didwhat.report_execution import normalized_execution
from didwhat.reporting import DATED_EVIDENCE_FILTER, REGISTRY_SQL, period_bounds


def semantic_manifest(service, request, confirmed=False, *, groups=None, version=2):
    if version == 2:
        from didwhat.report_versions import indexed_plan
        if groups is None:
            groups, _ = capture_input(service, request)
        return indexed_plan(service, request, groups, confirmed=confirmed)["period_manifest"]
    return legacy_semantic_manifest(service, request, confirmed, groups=groups)


def legacy_semantic_manifest(service, request, confirmed=False, *, groups=None):
    """Period-local evidence identity: later-day activity and display renames are not new past work."""
    with service.store.connection() as conn:
        if groups is None:
            groups, _ = capture_input(service, request)
        first, after, _, _ = period_bounds(request["date_from"], request["date_to"], request["timezone"])
        projects = []
        for project in sorted(groups.values(), key=lambda p: p["project_id"]):
            registry, sources = [], []
            for session in project["sessions"]:
                for source in session["sources"]:
                    registry.append({"uid": session["uid"], "project_id": project["project_id"], "source_id": source["source_id"], "countable": source["countable"]})
                    sources.append([session["uid"], source["source_id"], source["tool"], source["instance"], source["native_session_id"],
                        source["evidence_incomplete"], source["extraction"], source["date_precision"]])
            digest = hashlib.sha256()
            where = DATED_EVIDENCE_FILTER
            params = [json.dumps(registry), first, after]
            rows = conn.execute(REGISTRY_SQL + """SELECT r.uid,m.source_id,m.seq,m.role,m.timestamp_ms,m.tool_name,m.is_error,
                COALESCE(json_extract(m.meta_json,'$.event'),'') AS event,m.content
                FROM source_messages m JOIN registry r ON r.source_id=m.source_id WHERE """ + where +
                " ORDER BY r.uid,m.source_id,m.seq", params)
            dated_uids, dated_sources = set(), set()
            for row in rows:
                failed, _ = normalized_execution(conn, row) if row["role"] == "tool" else (bool(row["is_error"]), None)
                if row["timestamp_ms"]:
                    dated_uids.add(row["uid"]); dated_sources.add((row["uid"], row["source_id"]))
                content = row["content"].encode("utf-8")
                header = json_text([row[key] for key in ("uid", "source_id", "seq", "role", "timestamp_ms", "tool_name")]
                    + [int(failed), row["event"], len(content)]).encode("utf-8")
                digest.update(str(len(header)).encode("ascii") + b":" + header + content)
            projects.append({"project_id": project["project_id"], "uids": sorted(dated_uids),
                "sources": sorted((s for s in sources if (s[0], s[1]) in dated_sources), key=lambda s: (s[0], s[1])),
                "evidence_digest": digest.hexdigest(), "incomplete": project["evidence_incomplete"] if dated_sources else False})
        return {"version": 1, "date_from": request["date_from"], "date_to": request["date_to"], "timezone": request["timezone"],
            "source": request.get("source"), "search": request.get("search"), "confirmed_scope": confirmed,
            "projects": projects, "source_sync_errors": {}}
