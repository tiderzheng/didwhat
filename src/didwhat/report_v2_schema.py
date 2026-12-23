"""Additive report engine storage. DDL runs only during initialization/migration."""
from __future__ import annotations


STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS report_source_revisions (
        source_id TEXT PRIMARY KEY REFERENCES session_provenance(source_id) ON DELETE CASCADE,
        revision INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS report_message_versions (
        source_id TEXT NOT NULL, seq INTEGER NOT NULL, content_version TEXT NOT NULL,
        chars INTEGER NOT NULL, timestamp_ms INTEGER, role TEXT NOT NULL, tool_name TEXT,
        is_error INTEGER NOT NULL, event TEXT NOT NULL,
        PRIMARY KEY(source_id,seq),
        FOREIGN KEY(source_id,seq) REFERENCES source_messages(source_id,seq) ON DELETE CASCADE
    )""",
    "CREATE INDEX IF NOT EXISTS idx_report_message_activity ON report_message_versions(source_id,timestamp_ms,seq)",
    """CREATE TABLE IF NOT EXISTS report_index_sources (
        source_id TEXT PRIMARY KEY REFERENCES session_provenance(source_id) ON DELETE CASCADE
    )""",
    """CREATE TRIGGER IF NOT EXISTS report_version_insert AFTER INSERT ON source_messages BEGIN
        DELETE FROM report_index_sources WHERE source_id=NEW.source_id;
    END""",
    """CREATE TRIGGER IF NOT EXISTS report_source_revision_insert AFTER INSERT ON source_messages BEGIN
        INSERT INTO report_source_revisions VALUES(NEW.source_id,1)
            ON CONFLICT(source_id) DO UPDATE SET revision=revision+1;
    END""",
    """CREATE TRIGGER IF NOT EXISTS report_source_revision_delete AFTER DELETE ON source_messages BEGIN
        INSERT INTO report_source_revisions SELECT OLD.source_id,1 WHERE EXISTS(SELECT 1 FROM session_provenance WHERE source_id=OLD.source_id)
            ON CONFLICT(source_id) DO UPDATE SET revision=revision+1;
    END""",
    """CREATE TRIGGER IF NOT EXISTS report_source_revision_update AFTER UPDATE ON source_messages BEGIN
        INSERT INTO report_source_revisions VALUES(NEW.source_id,1)
            ON CONFLICT(source_id) DO UPDATE SET revision=revision+1;
    END""",
    """CREATE TRIGGER IF NOT EXISTS report_version_delete AFTER DELETE ON source_messages BEGIN
        DELETE FROM report_index_sources WHERE source_id=OLD.source_id;
    END""",
    """CREATE TRIGGER IF NOT EXISTS report_version_update AFTER UPDATE ON source_messages BEGIN
        DELETE FROM report_message_versions WHERE source_id=OLD.source_id AND seq=OLD.seq;
        DELETE FROM report_index_sources WHERE source_id=OLD.source_id;
    END""",
    """CREATE TABLE IF NOT EXISTS report_materials (
        cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, project_id TEXT NOT NULL,
        date_from TEXT NOT NULL, date_to TEXT NOT NULL, scope_json TEXT NOT NULL,
        spec_json TEXT NOT NULL, payload_json TEXT NOT NULL, created_at_ms INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_report_material_period ON report_materials(kind,project_id,date_from,date_to)",
    """CREATE TABLE IF NOT EXISTS report_material_dependencies (
        parent_key TEXT NOT NULL REFERENCES report_materials(cache_key) ON DELETE CASCADE,
        child_key TEXT NOT NULL, PRIMARY KEY(parent_key,child_key)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_report_material_dependents ON report_material_dependencies(child_key,parent_key)",
    """CREATE TABLE IF NOT EXISTS report_facts (
        material_key TEXT NOT NULL REFERENCES report_materials(cache_key) ON DELETE CASCADE,
        fact_id TEXT NOT NULL, project_id TEXT NOT NULL, occurred_at_ms INTEGER,
        status TEXT NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY(material_key,fact_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_report_facts_period ON report_facts(project_id,occurred_at_ms,material_key)",
    """CREATE TABLE IF NOT EXISTS report_steps (
        job_id TEXT NOT NULL REFERENCES report_jobs(job_id) ON DELETE CASCADE,
        step_key TEXT NOT NULL, project_id TEXT, stage TEXT NOT NULL, input_key TEXT NOT NULL,
        state TEXT NOT NULL, owner TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        result_key TEXT, error_code TEXT, error_message TEXT,
        started_at_ms INTEGER NOT NULL, finished_at_ms INTEGER, duration_ms INTEGER,
        PRIMARY KEY(job_id,step_key)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_report_steps_project ON report_steps(job_id,project_id,stage,state)",
    """CREATE TABLE IF NOT EXISTS report_project_results (
        job_id TEXT NOT NULL REFERENCES report_jobs(job_id) ON DELETE CASCADE,
        project_id TEXT NOT NULL, project_name TEXT NOT NULL, state TEXT NOT NULL,
        input_key TEXT NOT NULL, result_key TEXT, error_code TEXT, error_message TEXT,
        updated_at_ms INTEGER NOT NULL, PRIMARY KEY(job_id,project_id)
    )""",
    """CREATE TABLE IF NOT EXISTS report_simplifications (
        report_id TEXT NOT NULL, level INTEGER NOT NULL, project_id TEXT NOT NULL,
        spec_digest TEXT NOT NULL, source_digest TEXT NOT NULL, text TEXT NOT NULL,
        meta_json TEXT NOT NULL, created_at_ms INTEGER NOT NULL,
        PRIMARY KEY(report_id, level, project_id)
    )""",
    """CREATE TABLE IF NOT EXISTS report_call_reservations (
        job_id TEXT NOT NULL REFERENCES report_jobs(job_id) ON DELETE CASCADE,
        call_number INTEGER NOT NULL, project_id TEXT, stage TEXT NOT NULL,
        requested_model TEXT NOT NULL, state TEXT NOT NULL,
        created_at_ms INTEGER NOT NULL, finished_at_ms INTEGER,
        PRIMARY KEY(job_id,call_number)
    )""",
]


def ensure_report_v2_schema(conn):
    for statement in STATEMENTS:
        conn.execute(statement)
