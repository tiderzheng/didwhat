from __future__ import annotations

from didwhat.report_models import ReportError
from didwhat.reporting import period_bounds
from didwhat.source_filter import provenance_filter, source_sync_errors
from didwhat.report_models import json_text


def source_versions(conn, request, uids):
    clause, params = provenance_filter(request.get("source"))
    return [list(row) for row in conn.execute(f"""SELECT p.source_id,COALESCE(v.revision,0) FROM session_provenance p
        LEFT JOIN report_source_revisions v ON v.source_id=p.source_id WHERE p.session_uid IN (SELECT value FROM json_each(?))
        AND {clause} ORDER BY p.source_id""", [json_text(sorted(set(uids))), *params])]


def project_filters(service, request):
    selected = None if request["project_ids"] is None else {service.store.canonical_project_id(i) for i in request["project_ids"]}
    excluded = {service.store.canonical_project_id(i) for i in request.get("excluded_project_ids", [])}
    if excluded:
        with service.store.connection() as conn:
            for project_id in excluded:
                if not conn.execute("SELECT 1 FROM projects WHERE project_id=? AND merged_into IS NULL", (project_id,)).fetchone():
                    raise ReportError("invalid_project", "An excluded project no longer exists; reload the project list.")
    return selected, excluded


def capture_input(service, request):
    selected, excluded = project_filters(service, request)
    evidence = service.get_report_evidence(date_from=request["date_from"], date_to=request["date_to"],
        timezone=request["timezone"], source=request.get("source"), search=request.get("search"), max_chars=500,
        project_id=next(iter(selected)) if selected is not None and len(selected) == 1 else None, _metadata_only=True,
        _project_ids=selected, _excluded_project_ids=excluded)
    notes = {service.store.canonical_project_id(n["project_id"]) for n in request["notes"]}
    wanted = notes | (selected or set())
    if request.get("report_type") in {"weekly", "monthly", "quarterly", "yearly"}:
        wanted |= service.reports.repo.snapshot_project_ids(request)
    if selected is not None and notes - selected:
        raise ReportError("invalid_notes", "An offline note refers to a project outside the selected projects.")
    if notes & excluded:
        raise ReportError("invalid_notes", "An offline note refers to an excluded project.")
    groups = {p["project_id"]: p for p in evidence["projects"] if p["project_id"] not in excluded and (selected is None or p["project_id"] in selected)}
    with service.store.connection() as conn:
        for project_id in wanted:
            row = conn.execute("SELECT display_name FROM projects WHERE project_id=? AND merged_into IS NULL", (project_id,)).fetchone()
            if not row:
                raise ReportError("invalid_project", "A selected project no longer exists; reload the project list.")
            groups.setdefault(project_id, {"project_id": project_id, "project_name": row[0], "sessions": [],
                "evidence_incomplete": False, "undated_message_count": 0, "dated_message_count": 0})
    revisions = {r[0]: r for r in evidence["input_revision"]}
    manifest = {key: request[key] for key in ("date_from", "date_to", "timezone", "source", "search")}
    manifest["projects"] = [{"project_id": p["project_id"], "project_name": p["project_name"],
        "inputs": sorted([revisions[s["uid"]] for s in p["sessions"]]),
        "incomplete": p["evidence_incomplete"], "undated_count": p["undated_message_count"]}
        for p in sorted(groups.values(), key=lambda p: p["project_id"])]
    manifest["source_sync_errors"] = evidence["source_sync_errors"]
    with service.store.connection() as conn:
        manifest["source_versions"] = source_versions(conn, request, [r[0] for p in manifest["projects"] for r in p["inputs"]])
    return groups, manifest


def identity_manifest(service, request):
    """Cheap revision/membership check; never rescan message bodies before a commit or read."""
    first, after, _, _ = period_bounds(request["date_from"], request["date_to"], request["timezone"])
    with service.store.connection() as conn:
        where, params = service._build_session_filter_sql(None, None, source=request.get("source"), search=request.get("search"), included_only=True)
        selected, excluded = project_filters(service, request)
        if selected is not None:
            where += " AND s.project_id IN (SELECT value FROM json_each(?))"
            from didwhat.report_models import json_text
            params.append(json_text(sorted(selected)))
        if excluded:
            where += " AND s.project_id NOT IN (SELECT value FROM json_each(?))"
            from didwhat.report_models import json_text
            params.append(json_text(sorted(excluded)))
        if request["timezone"] == "local":
            activity = "EXISTS(SELECT 1 FROM session_dates WHERE session_uid=s.uid AND local_date BETWEEN ? AND ?)"
            activity_params = [request["date_from"], request["date_to"]]
        else:
            activity = "((s.started_at_ms>=? AND s.started_at_ms<?) OR (s.ended_at_ms>=? AND s.ended_at_ms<?))"
            activity_params = [first, after, first, after]
        source_clause, source_params = provenance_filter(request.get("source"))
        candidate = f"""EXISTS(SELECT 1 FROM source_messages m JOIN session_provenance p ON p.source_id=m.source_id
            WHERE p.session_uid=s.uid AND m.timestamp_ms>=? AND m.timestamp_ms<? AND {source_clause})"""
        rows = conn.execute(f"SELECT s.uid,s.project_id,s.project_name,s.evidence_revision FROM sessions s WHERE {where} AND ({candidate} OR {activity})",
            params + [first, after] + source_params + activity_params).fetchall()
        selected, excluded = project_filters(service, request)
        wanted = {service.store.canonical_project_id(n["project_id"]) for n in request["notes"]} | (selected or set())
        if request.get("report_type") in {"weekly", "monthly", "quarterly", "yearly"}:
            wanted |= service.reports.repo.snapshot_project_ids(request)
        groups = {}
        for row in rows:
            if row["project_id"] not in excluded and (selected is None or row["project_id"] in selected):
                group = groups.setdefault(row["project_id"], {"project_id": row["project_id"], "project_name": row["project_name"], "inputs": []})
                group["inputs"].append([row["uid"], row["evidence_revision"], row["project_id"]])
        for project_id in wanted:
            row = conn.execute("SELECT display_name FROM projects WHERE project_id=? AND merged_into IS NULL", (project_id,)).fetchone()
            if not row:
                raise ReportError("stale_input", "A selected project changed; regenerate.", 409)
            groups.setdefault(project_id, {"project_id": project_id, "project_name": row[0], "inputs": []})
        errors = source_sync_errors(conn.execute("SELECT * FROM sources"), request.get("source"))
        versions = source_versions(conn, request, [r[0] for p in groups.values() for r in p["inputs"]])
    for group in groups.values():
        group["inputs"].sort()
    value = {key: request[key] for key in ("date_from", "date_to", "timezone", "source", "search")}
    value.update(projects=sorted(groups.values(), key=lambda p: p["project_id"]), source_sync_errors=errors, source_versions=versions)
    return value



