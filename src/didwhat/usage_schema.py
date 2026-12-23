from __future__ import annotations

import json

from didwhat.usage_metrics import TOKEN_FIELDS, normalize_usage


def migrate_usage(conn):
    tokens = ", ".join(name + " INTEGER" for name in TOKEN_FIELDS)
    conn.execute(f"""CREATE TABLE source_model_usage (
        source_id TEXT NOT NULL REFERENCES session_provenance(source_id) ON DELETE CASCADE,
        event_id TEXT NOT NULL, timestamp_ms INTEGER, model TEXT NOT NULL, failed INTEGER NOT NULL DEFAULT 0,
        {tokens}, PRIMARY KEY(source_id,event_id))""")
    conn.execute("CREATE INDEX idx_model_usage_time ON source_model_usage(timestamp_ms)")
    conn.execute(f"""CREATE TABLE report_model_usage (
        event_id TEXT PRIMARY KEY, job_id TEXT REFERENCES report_jobs(job_id) ON DELETE CASCADE,
        report_id TEXT REFERENCES reports(report_id) ON DELETE CASCADE, timestamp_ms INTEGER,
        model TEXT NOT NULL, actual_model TEXT, stage TEXT NOT NULL, project_id TEXT,
        project_name TEXT NOT NULL, failed INTEGER NOT NULL, error_code TEXT, duration_ms INTEGER,
        origin TEXT NOT NULL, {tokens})""")
    conn.execute("CREATE INDEX idx_report_usage_time ON report_model_usage(timestamp_ms)")
    for row in conn.execute("SELECT report_id,created_at_ms,payload_json FROM reports").fetchall():
        payload = json.loads(row["payload_json"])
        generation = payload.get("generation", {})
        responses = [(f"legacy:{row['report_id']}:{index}", response, row["created_at_ms"], "legacy_report", None)
            for index, response in enumerate(generation.get("responses", []))]
        responses.extend((f"legacy-rewrite:{row['report_id']}:{rewrite_index}:{index}", response, None, "legacy_rewrite", rewrite.get("project_id"))
            for rewrite_index, rewrite in enumerate(generation.get("rewrites", [])) for index, response in enumerate(rewrite.get("responses", [])))
        names = {p["project_id"]: p["project_name"] for p in payload.get("projects", [])}
        for event_id, response, timestamp, origin, project_id in responses:
            usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
            values = dict(event_id=event_id, job_id=None, report_id=row["report_id"],
                timestamp_ms=timestamp, model=response.get("requested_model") or response.get("model") or "未注明模型",
                actual_model=response.get("model"), stage="history", project_id=project_id, project_name=names.get(project_id, "历史报告（未分项目）"),
                failed=0, error_code=None, duration_ms=None, origin=origin,
                **normalize_usage(usage, payload.get("generation", {}).get("protocol", "anthropic" if "input_tokens" in usage else "openai")))
            insert_call(conn, values)


def insert_call(conn, values):
    conn.execute(f"INSERT INTO report_model_usage({','.join(values)}) VALUES({','.join('?' for _ in values)})", list(values.values()))
