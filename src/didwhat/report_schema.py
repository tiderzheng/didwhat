from __future__ import annotations

import json
import uuid


MIGRATION_3 = [
    """CREATE TABLE report_extraction_cache (
        cache_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL, created_at_ms INTEGER NOT NULL
    )""",
    """CREATE TABLE reports (
        report_id TEXT PRIMARY KEY, report_type TEXT NOT NULL, date_from TEXT NOT NULL,
        date_to TEXT NOT NULL, timezone TEXT NOT NULL, payload_json TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL
    )""",
    "CREATE INDEX idx_reports_period ON reports(date_from,date_to,created_at_ms DESC)",
    """CREATE TABLE report_snapshots (
        snapshot_id TEXT PRIMARY KEY, project_id TEXT REFERENCES projects(project_id),
        project_name TEXT NOT NULL, date_from TEXT NOT NULL, date_to TEXT NOT NULL,
        report_type TEXT NOT NULL, timezone TEXT NOT NULL, state TEXT NOT NULL,
        payload_json TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        confirmed_at_ms INTEGER, updated_at_ms INTEGER NOT NULL
    )""",
    """CREATE UNIQUE INDEX idx_confirmed_daily_snapshot ON report_snapshots(date_from,project_id,timezone)
        WHERE state='confirmed' AND report_type='daily'""",
    """CREATE TABLE report_jobs (
        job_id TEXT PRIMARY KEY, work_key TEXT UNIQUE, kind TEXT NOT NULL, request_json TEXT NOT NULL,
        settings_json TEXT NOT NULL, state TEXT NOT NULL, progress_json TEXT NOT NULL DEFAULT '{}',
        owner TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0, error_code TEXT, error_message TEXT,
        report_id TEXT, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL
    )""",
    "CREATE INDEX idx_report_jobs_state ON report_jobs(state,created_at_ms)",
    """CREATE TABLE report_runtime_leases (
        name TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at_ms INTEGER NOT NULL
    )""",
]


def migrate_reports(conn) -> None:
    for statement in MIGRATION_3:
        conn.execute(statement)
    # Retain the original table for recovery. Legacy summaries lack verified facts/input revisions.
    for row in conn.execute("SELECT * FROM daily_snapshots").fetchall():
        matches = conn.execute("SELECT project_id FROM projects WHERE display_name=? AND merged_into IS NULL", (row["project_name"],)).fetchall()
        project_id = matches[0][0] if len(matches) == 1 else None
        legacy = dict(row)
        payload = {"content_md": row["content_md"], "facts": [], "input_manifest": None,
            "provenance": {"origin": "legacy_daily_snapshots", "legacy": legacy},
            "warning": "Legacy summary has no verified period/evidence revision. Regenerate and confirm before weekly reuse."}
        conn.execute(
            """INSERT INTO report_snapshots(snapshot_id,project_id,project_name,date_from,date_to,report_type,
               timezone,state,payload_json,updated_at_ms) VALUES(?,?,?,?,?,?,?,'legacy',?,?)""",
            (uuid.uuid4().hex, project_id, row["project_name"], row["local_date"], row["local_date"],
             row["report_type"], "local", json.dumps(payload, ensure_ascii=False), row["updated_at_ms"]),
        )
