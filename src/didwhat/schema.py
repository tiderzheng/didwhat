from __future__ import annotations

import json
import sqlite3
import uuid

from didwhat.models import ProjectRule
from didwhat.project_resolver import ProjectResolver


SESSION_MESSAGES_VIEW_SQL = """CREATE VIEW session_messages AS
SELECT m.rowid AS id, s.uid AS session_uid, m.seq, m.role, m.content,
       m.timestamp_ms, m.tool_name, m.is_error, m.meta_json
FROM sessions s
JOIN source_messages m ON m.source_id = s.transcript_source_id"""

SESSION_MESSAGES_VIEW_IF_NOT_EXISTS_SQL = SESSION_MESSAGES_VIEW_SQL.replace(
    "CREATE VIEW ", "CREATE VIEW IF NOT EXISTS ", 1
)


SCHEMA_SQL = f"""
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    source_key TEXT PRIMARY KEY,
    tool TEXT NOT NULL,
    instance_name TEXT NOT NULL,
    display_name TEXT NOT NULL,
    path TEXT NOT NULL,
    exists_flag INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_sync_at_ms INTEGER,
    last_status TEXT,
    last_error TEXT,
    session_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sync_cursors (
    source_key TEXT NOT NULL,
    item_key TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source_key, item_key)
);

CREATE TABLE IF NOT EXISTS sessions (
    uid TEXT PRIMARY KEY,
    primary_source_tool TEXT NOT NULL,
    primary_instance TEXT NOT NULL,
    native_session_id TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    started_at_ms INTEGER NOT NULL,
    ended_at_ms INTEGER NOT NULL,
    primary_date TEXT NOT NULL,
    cwd TEXT,
    git_repo TEXT,
    git_branch TEXT,
    project_key TEXT NOT NULL,
    project_name TEXT NOT NULL,
    project_override TEXT,
    title TEXT NOT NULL,
    first_user_prompt TEXT NOT NULL,
    summary TEXT NOT NULL,
    model TEXT,
    turn_count INTEGER NOT NULL DEFAULT 0,
    message_count INTEGER NOT NULL DEFAULT 0,
    tool_call_count INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    friction_json TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    transcript_source_id TEXT,
    raw_ref TEXT,
    included_in_report INTEGER NOT NULL DEFAULT 1,
    synced_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_ended ON sessions(ended_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_name, ended_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_primary_date ON sessions(primary_date);
CREATE INDEX IF NOT EXISTS idx_sessions_transcript ON sessions(transcript_source_id);

CREATE TABLE IF NOT EXISTS session_aliases (
    alias_key TEXT PRIMARY KEY,
    session_uid TEXT NOT NULL,
    FOREIGN KEY (session_uid) REFERENCES sessions(uid) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_aliases_uid ON session_aliases(session_uid);

CREATE TABLE IF NOT EXISTS session_dates (
    session_uid TEXT NOT NULL,
    local_date TEXT NOT NULL,
    PRIMARY KEY (session_uid, local_date),
    FOREIGN KEY (session_uid) REFERENCES sessions(uid) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_session_dates_date ON session_dates(local_date);

{SESSION_MESSAGES_VIEW_IF_NOT_EXISTS_SQL};

CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
    uid UNINDEXED,
    title,
    project_name,
    first_user_prompt,
    summary,
    body_text
);

CREATE TABLE IF NOT EXISTS sessions_fts_map (
    doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT UNIQUE NOT NULL REFERENCES sessions(uid) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS project_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL,
    match_type TEXT NOT NULL,
    project_name TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    local_date TEXT NOT NULL,
    project_name TEXT NOT NULL,
    report_type TEXT NOT NULL DEFAULT 'daily',
    content_md TEXT NOT NULL,
    evidence_uids_json TEXT NOT NULL DEFAULT '[]',
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (local_date, project_name, report_type)
);
"""


SCHEMA_VERSION = 7

MIGRATION_2 = [
    "ALTER TABLE sync_cursors ADD COLUMN revision TEXT",
    "ALTER TABLE sessions ADD COLUMN project_id TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE sessions ADD COLUMN base_project_key TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE sessions ADD COLUMN base_project_name TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE sessions ADD COLUMN evidence_revision INTEGER NOT NULL DEFAULT 0",
    """CREATE TABLE projects (
        project_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
        user_named INTEGER NOT NULL DEFAULT 0, merged_into TEXT
    )""",
    """CREATE TABLE project_identities (
        project_key TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id)
    )""",
    """CREATE TABLE session_provenance (
        source_id TEXT PRIMARY KEY, session_uid TEXT NOT NULL REFERENCES sessions(uid) ON DELETE CASCADE,
        source_tool TEXT NOT NULL, instance_name TEXT NOT NULL, native_session_id TEXT NOT NULL,
        payload_json TEXT NOT NULL
    )""",
    """CREATE TABLE source_messages (
        source_id TEXT NOT NULL REFERENCES session_provenance(source_id) ON DELETE CASCADE,
        seq INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, timestamp_ms INTEGER,
        tool_name TEXT, is_error INTEGER NOT NULL DEFAULT 0, meta_json TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY(source_id, seq)
    )""",
    "CREATE INDEX idx_provenance_uid ON session_provenance(session_uid)",
    "CREATE INDEX idx_source_messages_time ON source_messages(timestamp_ms)",
    "CREATE INDEX idx_sessions_project_id ON sessions(project_id, ended_at_ms DESC)",
    """CREATE TABLE session_uid_redirects (
        old_uid TEXT PRIMARY KEY, session_uid TEXT NOT NULL REFERENCES sessions(uid) ON DELETE CASCADE
    )""",
]


def ensure_project(conn: sqlite3.Connection, key: str, name: str) -> tuple[str, str]:
    row = conn.execute(
        """SELECT p.project_id, p.display_name FROM project_identities i
           JOIN projects p ON p.project_id=i.project_id WHERE i.project_key=?""", (key,),
    ).fetchone()
    if row:
        return row["project_id"], row["display_name"]
    project_id = uuid.uuid4().hex
    conn.execute("INSERT INTO projects(project_id, display_name) VALUES (?, ?)", (project_id, name))
    conn.execute("INSERT INTO project_identities VALUES (?, ?)", (key, project_id))
    return project_id, name


def migrate_evidence_metadata(conn: sqlite3.Connection) -> None:
    """Repair derived execution flags and materialize transcript richness once on upgrade."""
    from didwhat.tool_results import execution_result

    conn.execute("CREATE INDEX IF NOT EXISTS idx_source_messages_source_time ON source_messages(source_id,timestamp_ms)")
    affected = set()
    for source in conn.execute("SELECT * FROM session_provenance").fetchall():
        payload = json.loads(source["payload_json"])
        changed = False
        for message in conn.execute("SELECT seq,content,is_error,meta_json FROM source_messages WHERE source_id=? AND role='tool'",
                                    (source["source_id"],)):
            meta = json.loads(message["meta_json"])
            if meta.get("event") == "tool_call":
                continue
            failed, code = execution_result(message["content"], meta)
            failed = failed if source["source_tool"] == "codex" and code is not None else bool(message["is_error"] or failed)
            if failed != bool(message["is_error"]):
                conn.execute("UPDATE source_messages SET is_error=? WHERE source_id=? AND seq=?",
                             (int(failed), source["source_id"], message["seq"]))
                changed = True
        stats = conn.execute("SELECT count(*) AS count,COALESCE(sum(unicode_length(content)),0) AS chars FROM source_messages WHERE source_id=? AND role!='system'",
                             (source["source_id"],)).fetchone()
        payload["report_stats"] = dict(stats)
        if changed:
            payload.setdefault("friction", {})["tool_error_count"] = conn.execute(
                "SELECT count(*) FROM source_messages WHERE source_id=? AND role='tool' AND is_error=1", (source["source_id"],)).fetchone()[0]
            affected.add(source["session_uid"])
        conn.execute("UPDATE session_provenance SET payload_json=? WHERE source_id=?",
                     (json.dumps(payload, ensure_ascii=False), source["source_id"]))
    session_messages_obj = conn.execute("SELECT type FROM sqlite_master WHERE name='session_messages'").fetchone()
    session_messages_is_table = bool(session_messages_obj and session_messages_obj[0] == "table")
    for uid in affected:
        # Only execution flags changed. Rebuilding the transcript/FTS would rescan
        # the unindexed FTS uid column and rewrite unrelated user/session state.
        session = conn.execute("SELECT meta_json,friction_json FROM sessions WHERE uid=?", (uid,)).fetchone()
        transcript = json.loads(session["meta_json"])["transcript_source_id"]
        if session_messages_is_table:
            conn.execute("""UPDATE session_messages SET is_error=(SELECT m.is_error FROM source_messages m
                WHERE m.source_id=? AND m.seq=session_messages.seq)
                WHERE session_uid=? AND role='tool' AND EXISTS(SELECT 1 FROM source_messages m
                    WHERE m.source_id=? AND m.seq=session_messages.seq AND m.is_error!=session_messages.is_error)""",
                (transcript, uid, transcript))
        friction = json.loads(session["friction_json"])
        friction["tool_error_count"] = max(int(json.loads(p[0])["friction"].get("tool_error_count", 0))
            for p in conn.execute("SELECT payload_json FROM session_provenance WHERE session_uid=?", (uid,)))
        conn.execute("UPDATE sessions SET friction_json=?,evidence_revision=evidence_revision+1 WHERE uid=?",
            (json.dumps(friction, ensure_ascii=False), uid))


def build_fts_body(conn: sqlite3.Connection, uid: str, max_chars: int = 200_000) -> str:
    """Index only readable transcript content and friction highlights, bounded per session."""
    chunks: list[str] = []
    length = 0

    def append(value) -> bool:
        nonlocal length
        if length >= max_chars or not value:
            return False
        prefix = "\n" if chunks else ""
        room = max_chars - length - len(prefix)
        if room <= 0:
            return False
        piece = str(value)[:room]
        if piece:
            chunks.append(prefix + piece)
            length += len(prefix) + len(piece)
        return length < max_chars

    rows = conn.execute(
        """SELECT m.content FROM source_messages m
           JOIN session_provenance p ON p.source_id=m.source_id
           WHERE p.session_uid=? AND m.role IN ('user', 'assistant', 'event')
           ORDER BY p.source_id, m.seq""",
        (uid,),
    )
    for row in rows:
        if not append(row[0]):
            break
    if length < max_chars:
        session = conn.execute("SELECT friction_json FROM sessions WHERE uid=?", (uid,)).fetchone()
        if session:
            try:
                friction = json.loads(session[0] or "{}")
            except (TypeError, ValueError):
                friction = {}
            for highlight in friction.get("highlights") or []:
                if not append(highlight):
                    break
    return "".join(chunks)


def upsert_fts(conn: sqlite3.Connection, uid: str) -> None:
    row = conn.execute(
        "SELECT title, project_name, first_user_prompt, summary FROM sessions WHERE uid=?",
        (uid,),
    ).fetchone()
    if row is None:
        delete_fts(conn, uid)
        return
    conn.execute("INSERT OR IGNORE INTO sessions_fts_map(uid) VALUES (?)", (uid,))
    mapping = conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid,)).fetchone()
    doc_id = int(mapping[0])
    conn.execute("DELETE FROM sessions_fts WHERE rowid=?", (doc_id,))
    conn.execute(
        """INSERT INTO sessions_fts(rowid, uid, title, project_name, first_user_prompt, summary, body_text)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (doc_id, uid, row[0], row[1], row[2], row[3], build_fts_body(conn, uid)),
    )


def delete_fts(conn: sqlite3.Connection, uid: str) -> None:
    mapping = conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid,)).fetchone()
    if not mapping:
        return
    conn.execute("DELETE FROM sessions_fts WHERE rowid=?", (int(mapping[0]),))
    conn.execute("DELETE FROM sessions_fts_map WHERE uid=?", (uid,))


def update_fts_project(conn: sqlite3.Connection, uids, project_name: str) -> None:
    if isinstance(uids, str):
        uids = [uids]
    seen: set[str] = set()
    for uid in uids:
        if uid in seen:
            continue
        seen.add(uid)
        mapping = conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid,)).fetchone()
        if mapping:
            conn.execute("UPDATE sessions_fts SET project_name=? WHERE rowid=?", (project_name, int(mapping[0])))


def rebuild_fts(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM sessions_fts")
    conn.execute("DELETE FROM sessions_fts_map")
    for row in conn.execute("SELECT uid FROM sessions ORDER BY uid").fetchall():
        upsert_fts(conn, row[0])


def migrate_v7(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
    if "transcript_source_id" not in columns:
        conn.execute("ALTER TABLE sessions ADD COLUMN transcript_source_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_transcript ON sessions(transcript_source_id)")
    conn.execute(
        """UPDATE sessions SET transcript_source_id=json_extract(meta_json, '$.transcript_source_id')
           WHERE (transcript_source_id IS NULL OR transcript_source_id='')
             AND json_valid(meta_json)
             AND COALESCE(json_extract(meta_json, '$.transcript_source_id'), '')!=''"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS sessions_fts_map (
            doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT UNIQUE NOT NULL REFERENCES sessions(uid) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
            uid UNINDEXED, title, project_name, first_user_prompt, summary, body_text
        )"""
    )
    obj = conn.execute("SELECT type FROM sqlite_master WHERE name='session_messages'").fetchone()
    if obj and obj[0] == "table":
        for index in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='session_messages'"
        ).fetchall():
            name = index[0]
            if name and not name.startswith("sqlite_autoindex"):
                conn.execute('DROP INDEX IF EXISTS "' + str(name).replace('"', '""') + '"')
        conn.execute("DROP TABLE session_messages")
    conn.execute("DROP VIEW IF EXISTS session_messages")
    conn.execute(SESSION_MESSAGES_VIEW_SQL)
    rebuild_fts(conn)


def initialize_schema(conn: sqlite3.Connection) -> None:
    from didwhat.report_backlog import ensure_backlog_schema
    from didwhat.report_v2_schema import ensure_report_v2_schema
    has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
    existing = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() if has_meta else None
    if existing and int(existing[0]) > SCHEMA_VERSION:
        raise RuntimeError(f"Index schema {existing[0]} is newer than supported schema {SCHEMA_VERSION}")
    version = int(existing[0]) if existing else 0
    if version == SCHEMA_VERSION:
        conn.executescript(SCHEMA_SQL)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            ensure_backlog_schema(conn)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_messages_source_time ON source_messages(source_id,timestamp_ms)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_transcript ON sessions(transcript_source_id)")
            ensure_report_v2_schema(conn)
        return
    if version == 0:
        conn.executescript(SCHEMA_SQL)
    else:
        # Legacy migrations create v7 objects inside their own transaction.
        # Base schema DDL is safe only after transcript_source_id exists.
        conn.commit()
    if version in (5, 6):
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            ensure_backlog_schema(conn)
            ensure_report_v2_schema(conn)
            migrate_v7(conn)
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.executescript(SCHEMA_SQL)
        return
    if version == 4:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            ensure_backlog_schema(conn)
            migrate_evidence_metadata(conn)
            ensure_report_v2_schema(conn)
            migrate_v7(conn)
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.executescript(SCHEMA_SQL)
        return
    if version == 3:
        from didwhat.usage_schema import migrate_usage
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            migrate_usage(conn)
            ensure_backlog_schema(conn)
            migrate_evidence_metadata(conn)
            ensure_report_v2_schema(conn)
            migrate_v7(conn)
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.executescript(SCHEMA_SQL)
        return
    if version == 2:
        from didwhat.report_schema import migrate_reports
        from didwhat.usage_schema import migrate_usage
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            migrate_reports(conn)
            migrate_usage(conn)
            ensure_backlog_schema(conn)
            migrate_evidence_metadata(conn)
            ensure_report_v2_schema(conn)
            migrate_v7(conn)
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.executescript(SCHEMA_SQL)
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for statement in MIGRATION_2:
            conn.execute(statement)
        rules = [
            ProjectRule(r["id"], r["pattern"], r["match_type"], r["project_name"], r["priority"], bool(r["enabled"]))
            for r in conn.execute("SELECT * FROM project_rules")
        ]
        resolver = ProjectResolver(rules)
        conn.execute("DELETE FROM session_aliases")
        for r in conn.execute("SELECT * FROM sessions").fetchall():
            key, name, _ = resolver.resolve(r["cwd"], r["git_repo"], r["title"], r["first_user_prompt"])
            base_key, base_name = key, name
            if r["project_override"]:
                key, name = f"override:{r['project_override'].strip().casefold()}", r["project_override"].strip()
            project_id, display = ensure_project(conn, key, name)
            conn.execute(
                """UPDATE sessions SET project_id=?, project_key=?, project_name=?,
                   base_project_key=?, base_project_name=?, meta_json=? WHERE uid=?""",
                (project_id, key, display, base_key, base_name,
                 json.dumps(dict(json.loads(r["meta_json"]), legacy_reindex_required=True, evidence_incomplete=True, transcript_source_id="legacy:"+r["uid"]), ensure_ascii=False), r["uid"]),
            )
            # Version 1 discarded some evidence. Preserve it and mark it until authoritative reindex.
            payload = {
                key: r[key] for key in (
                    "native_session_id", "started_at_ms", "ended_at_ms", "cwd", "git_repo",
                    "git_branch", "title", "first_user_prompt", "summary", "model",
                    "turn_count", "message_count", "tool_call_count", "tokens_used", "raw_ref"
                )
            }
            payload.update(
                source_tool=r["primary_source_tool"], instance_name=r["primary_instance"],
                project_key=base_key, project_name=base_name,
                friction=json.loads(r["friction_json"]), meta=json.loads(r["meta_json"]),
                evidence_incomplete=True, legacy_index=True,
            )
            source_id = "legacy:" + r["uid"]
            conn.execute(
                "INSERT INTO session_provenance VALUES (?, ?, ?, ?, ?, ?)",
                (source_id, r["uid"], r["primary_source_tool"], r["primary_instance"],
                 r["native_session_id"], json.dumps(payload, ensure_ascii=False)),
            )
            conn.execute(
                """INSERT INTO source_messages(source_id, seq, role, content, timestamp_ms, tool_name, is_error, meta_json)
                   SELECT ?, seq, role, content, timestamp_ms, tool_name, is_error, meta_json
                   FROM session_messages WHERE session_uid=?""", (source_id, r["uid"]),
            )
            alias = json.dumps([r["primary_source_tool"], r["primary_instance"], r["native_session_id"]], separators=(",", ":"))
            conn.execute("INSERT OR IGNORE INTO session_aliases VALUES (?, ?)", (alias, r["uid"]))
        conn.execute("DELETE FROM sync_cursors")
        from didwhat.report_schema import migrate_reports
        migrate_reports(conn)
        from didwhat.usage_schema import migrate_usage
        migrate_usage(conn)
        ensure_backlog_schema(conn)
        migrate_evidence_metadata(conn)
        ensure_report_v2_schema(conn)
        migrate_v7(conn)
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.executescript(SCHEMA_SQL)
