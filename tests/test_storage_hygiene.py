from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime

from didwhat import disk_hygiene, storage
from didwhat.config import DidWhatConfig
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.schema import SCHEMA_VERSION, build_fts_body
from didwhat.service import DidWhatService
from didwhat.storage import DidWhatStore
from report_fixtures import seeded


TS = int(datetime.fromisoformat("2026-12-08T10:00:00+00:00").timestamp() * 1000)
COUNTED_TABLES = {
    "sessions",
    "session_provenance",
    "source_messages",
    "sessions_fts_map",
    "report_materials",
    "report_facts",
}


def make_session(tool="codex", native="native-1", instance="default", project_text="delivery evidence",
                 title="Session title", tool_output=None, highlights=None, usage_events=None):
    messages = [
        NormalizedMessage(1, "user", "Implement the feature", TS),
        NormalizedMessage(2, "assistant", project_text, TS + 1),
    ]
    if tool_output is not None:
        messages.append(
            NormalizedMessage(3, "tool", tool_output, TS + 2, tool_name="shell",
                              meta={"event": "tool_result"})
        )
    return NormalizedSession(
        tool, instance, native, TS, TS + 3000,
        title=title, first_user_prompt="Implement the feature", summary="",
        messages=messages,
        friction=FrictionSignals(highlights=list(highlights or [])),
        usage_events=list(usage_events or []),
    )


def assert_fts_map_invariant(conn):
    sessions = conn.execute("SELECT count(*) FROM sessions").fetchone()[0]
    mapped = conn.execute("SELECT count(*) FROM sessions_fts_map").fetchone()[0]
    indexed = conn.execute("SELECT count(*) FROM sessions_fts").fetchone()[0]
    assert mapped == sessions == indexed
    assert not conn.execute(
        """SELECT 1 FROM sessions_fts_map m LEFT JOIN sessions_fts f ON f.rowid=m.doc_id
           WHERE f.rowid IS NULL"""
    ).fetchall()
    assert not conn.execute(
        """SELECT 1 FROM sessions_fts f LEFT JOIN sessions_fts_map m ON m.doc_id=f.rowid
           WHERE m.uid IS NULL"""
    ).fetchall()
    assert not conn.execute(
        """SELECT 1 FROM sessions_fts_map m LEFT JOIN sessions s ON s.uid=m.uid
           WHERE s.uid IS NULL"""
    ).fetchall()
    for row in conn.execute(
        """SELECT m.uid, m.doc_id, f.uid FROM sessions_fts_map m
           JOIN sessions_fts f ON f.rowid=m.doc_id"""
    ):
        assert row[0] == row[2]


def test_fresh_database_uses_compatibility_view_and_schema_v7(tmp_path):
    store = DidWhatStore(tmp_path / "index.db")
    assert SCHEMA_VERSION == 7
    uid, _ = store.upsert_session(make_session(), "core", "Core", None)
    with store.connection() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"
        obj = conn.execute("SELECT type FROM sqlite_master WHERE name='session_messages'").fetchone()
        assert obj is not None and obj[0] == "view"
        columns = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        assert "transcript_source_id" in columns
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_sessions_transcript'"
        ).fetchone()
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions_fts_map'"
        ).fetchone()
        rows = conn.execute(
            "SELECT seq, role, content FROM session_messages WHERE session_uid=? ORDER BY seq", (uid,)
        ).fetchall()
        assert [(r[0], r[1], r[2]) for r in rows] == [
            (1, "user", "Implement the feature"),
            (2, "assistant", "delivery evidence"),
        ]
        transcript = conn.execute(
            "SELECT transcript_source_id, meta_json FROM sessions WHERE uid=?", (uid,)
        ).fetchone()
        assert transcript[0] == json.loads(transcript[1])["transcript_source_id"]
        assert_fts_map_invariant(conn)


def test_v6_to_v7_migration_preserves_all_data_and_creates_pre_v7_backup(tmp_path, monkeypatch, capsys):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    snapshot = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    item = service.create_backlog_item("Core", "Preserved backlog item", planned_date="2026-12-11")
    rule = service.store.upsert_project_rule("Core", "keyword", "Core")
    usage = make_session(
        native="usage-session",
        usage_events=[{
            "event_id": "event-1", "timestamp_ms": TS, "model": "gpt-test", "failed": False,
            "input_tokens": 5, "output_tokens": 7, "cache_read_tokens": 0,
            "cache_write_tokens": 0, "other_tokens": 0, "total_tokens": 12,
        }],
    )
    service.store.upsert_session(usage, "core", "Core", None)
    service.reports.stop()
    db_path = service.config.db_path
    tables = (
        "sessions", "session_provenance", "source_messages", "reports", "report_snapshots",
        "session_aliases", "project_rules", "source_model_usage", "report_model_usage",
        "report_backlog_items", "daily_snapshots",
    )
    with service.store.connection() as conn:
        counts = {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}
        sessions_before = [
            tuple(r) for r in conn.execute(
                "SELECT uid, title, project_name, included_in_report FROM sessions ORDER BY uid"
            )
        ]
        aliases_before = sorted(
            tuple(r) for r in conn.execute("SELECT alias_key, session_uid FROM session_aliases")
        )
        rules_before = sorted(
            tuple(r) for r in conn.execute("SELECT id, pattern, match_type, project_name FROM project_rules")
        )
        reports_before = sorted(
            tuple(r) for r in conn.execute("SELECT report_id, revision, updated_at_ms FROM reports")
        )
        snapshots_before = sorted(
            tuple(r) for r in conn.execute(
                "SELECT snapshot_id, state, revision, updated_at_ms FROM report_snapshots"
            )
        )
        source_usage_before = sorted(
            tuple(r) for r in conn.execute(
                "SELECT source_id, event_id, model, total_tokens FROM source_model_usage"
            )
        )
        report_usage_before = sorted(
            tuple(r) for r in conn.execute(
                "SELECT event_id, model, total_tokens FROM report_model_usage"
            )
        )
    assert counts["source_model_usage"] >= 1 and counts["report_model_usage"] >= 1

    # Recreate a genuine v6 physical layout: duplicated session_messages table,
    # no transcript_source_id column/index, and no sessions_fts_map lookup table.
    conn = sqlite3.connect(str(db_path))
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        """CREATE TABLE session_messages_v6 (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_uid TEXT NOT NULL, seq INTEGER NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL, timestamp_ms INTEGER, tool_name TEXT,
            is_error INTEGER NOT NULL DEFAULT 0, meta_json TEXT NOT NULL DEFAULT '{}',
            FOREIGN KEY (session_uid) REFERENCES sessions(uid) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """INSERT INTO session_messages_v6(
               session_uid, seq, role, content, timestamp_ms, tool_name, is_error, meta_json
           )
           SELECT session_uid, seq, role, content, timestamp_ms, tool_name, is_error, meta_json
           FROM session_messages"""
    )
    conn.execute("DROP VIEW session_messages")
    conn.execute("ALTER TABLE session_messages_v6 RENAME TO session_messages")
    conn.execute("CREATE INDEX idx_messages_uid_seq ON session_messages(session_uid, seq)")
    conn.execute("DROP INDEX IF EXISTS idx_sessions_transcript")
    conn.execute("DROP TABLE sessions_fts_map")
    conn.execute("ALTER TABLE sessions DROP COLUMN transcript_source_id")
    conn.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
    conn.commit()
    conn.close()
    capsys.readouterr()

    backup = db_path.with_name(db_path.name + ".pre-v7.bak")
    assert not backup.exists()
    calls_before = len(supplier.calls)
    upgraded = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=db_path))
    stderr = capsys.readouterr().err
    assert backup.is_file()
    assert str(backup) in stderr and "MB" in stderr
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "6"
        assert conn.execute(
            "SELECT type FROM sqlite_master WHERE name='session_messages'"
        ).fetchone()[0] == "table"
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == counts["sessions"]
    with upgraded.store.connection() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"
        assert conn.execute(
            "SELECT type FROM sqlite_master WHERE name='session_messages'"
        ).fetchone()[0] == "view"
        assert "transcript_source_id" in {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        for table in tables:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == counts[table]
        assert [
            tuple(r) for r in conn.execute(
                "SELECT uid, title, project_name, included_in_report FROM sessions ORDER BY uid"
            )
        ] == sessions_before
        assert sorted(
            tuple(r) for r in conn.execute("SELECT alias_key, session_uid FROM session_aliases")
        ) == aliases_before
        assert sorted(
            tuple(r) for r in conn.execute(
                "SELECT id, pattern, match_type, project_name FROM project_rules"
            )
        ) == rules_before
        assert sorted(
            tuple(r) for r in conn.execute("SELECT report_id, revision, updated_at_ms FROM reports")
        ) == reports_before
        assert sorted(
            tuple(r) for r in conn.execute(
                "SELECT snapshot_id, state, revision, updated_at_ms FROM report_snapshots"
            )
        ) == snapshots_before
        assert sorted(
            tuple(r) for r in conn.execute(
                "SELECT source_id, event_id, model, total_tokens FROM source_model_usage"
            )
        ) == source_usage_before
        assert sorted(
            tuple(r) for r in conn.execute(
                "SELECT event_id, model, total_tokens FROM report_model_usage"
            )
        ) == report_usage_before
        for row in conn.execute("SELECT uid, transcript_source_id, meta_json FROM sessions"):
            assert row[1] == json.loads(row[2])["transcript_source_id"]
        assert_fts_map_invariant(conn)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    assert upgraded.get_report(daily["report_id"])["revision"] == daily["revision"]
    assert upgraded.get_snapshot(snapshot["snapshot_id"])["state"] == "confirmed"
    assert upgraded.list_backlog_items()["items"][0]["item_id"] == item["item_id"]
    assert any(r["id"] == rule for r in upgraded.list_project_rules())
    assert upgraded.query_sessions(search="Fix parser")["total"] >= 1
    assert len(supplier.calls) == calls_before


def test_large_tool_output_is_stored_but_not_indexed_in_fts(tmp_path):
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    huge = "TOOL_DUMP_MARKER " + ("x" * 2_000_000)
    value = NormalizedSession(
        "codex", "default", "large-tool", TS, TS + 4000,
        title="TitleNeedleVisible", first_user_prompt="PromptNeedleVisible",
        summary="SummaryNeedleVisible",
        messages=[
            NormalizedMessage(1, "user", "UserNeedleVisible", TS),
            NormalizedMessage(2, "assistant", "AssistantNeedleVisible", TS + 1),
            NormalizedMessage(3, "tool", huge, TS + 2, tool_name="shell",
                              meta={"event": "tool_result"}),
            NormalizedMessage(4, "system", "SystemNeedleHidden", TS + 3),
        ],
        friction=FrictionSignals(highlights=["HighlightNeedleVisible"]),
    )
    uid, _ = service.store.upsert_session(value, "core", "ProjectNeedleVisible", None)
    with service.store.connection() as conn:
        source_id = json.loads(
            conn.execute("SELECT meta_json FROM sessions WHERE uid=?", (uid,)).fetchone()[0]
        )["transcript_source_id"]
        stored = conn.execute(
            "SELECT content FROM source_messages WHERE source_id=? AND role='tool'", (source_id,)
        ).fetchone()[0]
        assert len(stored) > 2_000_000
        body = conn.execute("SELECT body_text FROM sessions_fts WHERE uid=?", (uid,)).fetchone()[0]
        assert len(body) <= 200_000
        assert "TOOL_DUMP_MARKER" not in body and "SystemNeedleHidden" not in body
        for marker in ("UserNeedleVisible", "AssistantNeedleVisible", "HighlightNeedleVisible"):
            assert marker in body
        short = build_fts_body(conn, uid, max_chars=64)
        assert len(short) <= 64 and body.startswith(short)
    for marker in (
        "UserNeedleVisible", "AssistantNeedleVisible", "TitleNeedleVisible",
        "ProjectNeedleVisible", "PromptNeedleVisible", "SummaryNeedleVisible",
        "HighlightNeedleVisible",
    ):
        assert service.query_sessions(search=marker)["total"] == 1
    assert service.query_sessions(search="TOOL_DUMP_MARKER")["total"] == 0
    assert service.query_sessions(search="SystemNeedleHidden")["total"] == 0


def test_sessions_fts_map_tracks_inserts_project_changes_merges_and_deletes(tmp_path):
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    store = service.store
    uid, _ = store.upsert_session(
        make_session(native="alpha", project_text="Alpha readable"), "alpha", "AlphaProj", None
    )
    with store.connection() as conn:
        assert_fts_map_invariant(conn)
        mapping = conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid,)).fetchone()[0]
        row = conn.execute(
            "SELECT rowid, project_name FROM sessions_fts WHERE rowid=?", (mapping,)
        ).fetchone()
        assert row[0] == mapping and row[1] == "AlphaProj"

    assert store.rename_project("AlphaProj", "RenamedProj") == 1
    with store.connection() as conn:
        assert conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid,)).fetchone()[0] == mapping
        assert conn.execute(
            "SELECT project_name FROM sessions_fts WHERE rowid=?", (mapping,)
        ).fetchone()[0] == "RenamedProj"
        assert_fts_map_invariant(conn)
    assert service.query_sessions(search="RenamedProj")["total"] == 1

    assert store.set_session_project_override(uid, "ManualProj")
    with store.connection() as conn:
        assert conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid,)).fetchone()[0] == mapping
        assert conn.execute(
            "SELECT project_name FROM sessions_fts WHERE rowid=?", (mapping,)
        ).fetchone()[0] == "ManualProj"
    assert service.query_sessions(search="ManualProj")["total"] == 1
    assert store.set_session_project_override(uid, "   ")
    with store.connection() as conn:
        assert conn.execute(
            "SELECT project_name FROM sessions_fts WHERE rowid=?", (mapping,)
        ).fetchone()[0] == "RenamedProj"
        assert_fts_map_invariant(conn)

    first, _ = store.upsert_session(make_session(native="one", project_text="First body"), "p", "MergeProj", None)
    second, _ = store.upsert_session(make_session(native="two", project_text="Second body"), "p", "MergeProj", None)
    with store.connection() as conn:
        docs = {
            uid_: conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid_,)).fetchone()[0]
            for uid_ in (first, second)
        }
    bridge = make_session(tool="orca", native="bridge", project_text="Bridge body")
    bridge.linked_ids = ["codex:one", "codex:two"]
    canonical, merged = store.upsert_session(bridge, "p", "MergeProj", None)
    assert merged and canonical in {first, second}
    retired = second if canonical == first else first
    with store.connection() as conn:
        assert not conn.execute("SELECT 1 FROM sessions WHERE uid=?", (retired,)).fetchone()
        assert not conn.execute("SELECT 1 FROM sessions_fts_map WHERE uid=?", (retired,)).fetchone()
        assert not conn.execute(
            "SELECT 1 FROM sessions_fts WHERE rowid=?", (docs[retired],)
        ).fetchone()
        assert conn.execute("SELECT 1 FROM sessions_fts_map WHERE uid=?", (canonical,)).fetchone()
        assert_fts_map_invariant(conn)

    multi, _ = store.upsert_session(
        make_session(native="multi", project_text="Multi source body"), "p", "DeleteProj", None
    )
    linked = make_session(tool="orca", native="multi-orca", project_text="Orca body")
    linked.linked_ids = ["codex:multi"]
    assert store.upsert_session(linked, "p", "DeleteProj", None)[0] == multi
    with store.connection() as conn:
        assert conn.execute(
            "SELECT count(*) FROM session_provenance WHERE session_uid=?", (multi,)
        ).fetchone()[0] == 2
    assert store.delete_provenance_session("orca", "default", "multi-orca") is True
    with store.connection() as conn:
        assert conn.execute("SELECT 1 FROM sessions WHERE uid=?", (multi,)).fetchone()
        assert conn.execute(
            "SELECT count(*) FROM session_provenance WHERE session_uid=?", (multi,)
        ).fetchone()[0] == 1
        assert_fts_map_invariant(conn)
    assert store.delete_provenance_session("codex", "default", "multi") is True
    assert store.delete_provenance_session("codex", "default", "missing") is False
    with store.connection() as conn:
        assert not conn.execute("SELECT 1 FROM sessions WHERE uid=?", (multi,)).fetchone()
        assert not conn.execute("SELECT 1 FROM sessions_fts_map WHERE uid=?", (multi,)).fetchone()
        assert not conn.execute(
            "SELECT 1 FROM session_aliases WHERE session_uid=?", (multi,)
        ).fetchone()
        assert not conn.execute(
            "SELECT 1 FROM session_dates WHERE session_uid=?", (multi,)
        ).fetchone()
        assert_fts_map_invariant(conn)


def test_diagnose_storage_is_read_only_and_reports_without_content_leaks(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    secret = "DIAGNOSE_SECRET_CONTENT_123"
    service.store.upsert_session(
        make_session(native="diagnose-large", tool_output="output head " + secret + " " + ("z" * 150_000)),
        "core", "Core", None,
    )
    db_path = service.config.db_path
    backup = tmp_path / "index.db.pre-v7.bak"
    with sqlite3.connect(backup) as conn:
        conn.execute("CREATE TABLE marker(value TEXT)")
        conn.execute("INSERT INTO marker VALUES ('backup')")
        conn.commit()
    user_backup = tmp_path / "index.db.bak"
    user_backup.write_bytes(b"user-backup-data")
    temp_root = tmp_path / "temp"
    snapshot_root = temp_root / "didwhat-source-snapshots"
    stale = snapshot_root / "didwhat-source-stale"
    stale.mkdir(parents=True)
    (stale / "source.db").write_bytes(b"a" * 1024)
    old_mtime = time.time() - 7200
    os.utime(stale, (old_mtime, old_mtime))
    monkeypatch.setattr(disk_hygiene.tempfile, "gettempdir", lambda: str(temp_root))
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "a.txt").write_bytes(b"hello")
    (archive / "sub").mkdir()
    (archive / "sub" / "b.bin").write_bytes(b"12345")
    before_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()
    before_mtime = db_path.stat().st_mtime_ns

    report = disk_hygiene.diagnose_storage(service.store, service.config, archive_dir=archive)
    assert report["db_path"] == str(db_path)
    assert report["schema_version"] == 7
    assert report["db_bytes"] == db_path.stat().st_size
    wal = tmp_path / "index.db-wal"
    assert report["wal_bytes"] == (wal.stat().st_size if wal.exists() else 0)
    assert report["page_size"] > 0 and report["page_count"] > 0
    assert report["freelist_bytes"] == report["freelist_count"] * report["page_size"]
    assert set(report["table_counts"]) == COUNTED_TABLES
    with service.store.connection() as conn:
        for table in COUNTED_TABLES:
            assert report["table_counts"][table] == conn.execute(
                f"SELECT count(*) FROM {table}"
            ).fetchone()[0]
    largest = report["largest_messages_bytes"]
    assert 1 <= len(largest) <= 5
    assert largest[0]["bytes"] >= 150_000 and largest[0]["role"] == "tool"
    assert set(largest[0]) == {"bytes", "role", "tool_name"}
    assert secret not in json.dumps(report, ensure_ascii=False)
    backups = {path_name: size for path_name, size in (
        (item["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1], item["bytes"])
        for item in report["backup_files"]
    )}
    assert backups["index.db.pre-v7.bak"] == backup.stat().st_size
    assert backups["index.db.bak"] == len(b"user-backup-data")
    assert report["stale_snapshots"] == {"dir": str(snapshot_root), "count": 1, "bytes": 1024}
    assert report["archive"] == {"dir": str(archive), "exists": True, "file_count": 2, "bytes": 10}
    assert isinstance(report["recommendations"], list) and report["recommendations"]
    assert all(isinstance(item, str) for item in report["recommendations"])
    assert any("snapshot" in item for item in report["recommendations"])
    assert any("backup" in item for item in report["recommendations"])
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_hash
    assert db_path.stat().st_mtime_ns == before_mtime
    assert not list(tmp_path.glob("*.pre-v6.bak")) and not list(tmp_path.glob("*.pre-v2.bak"))
    wrapped = storage.get_storage_report(service.config, archive_dir=archive)
    assert wrapped["schema_version"] == 7 and wrapped["db_path"] == str(db_path)
    assert not supplier.calls


def test_diagnose_storage_never_migrates_a_legacy_marked_database(tmp_path, monkeypatch):
    temp_root = tmp_path / "temp"
    monkeypatch.setattr(disk_hygiene.tempfile, "gettempdir", lambda: str(temp_root))
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES ('schema_version','6')")
    conn.commit()
    conn.close()
    before = db_path.read_bytes()
    config = DidWhatConfig(data_dir=tmp_path, db_path=db_path)
    report = disk_hygiene.diagnose_storage(None, config)
    assert report["schema_version"] == 6
    assert db_path.read_bytes() == before
    assert not list(tmp_path.glob("*.bak"))
    assert report["table_counts"]["sessions"] == 0


def test_compact_storage_reclaims_space_and_keeps_integrity(tmp_path, monkeypatch):
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    keeper, _ = service.store.upsert_session(
        make_session(native="keeper", project_text="KeeperNeedle searchable"), "core", "Core", None
    )
    service.store.upsert_session(
        make_session(native="bloated", tool_output="y" * 6_000_000), "core", "Core", None
    )
    assert service.store.delete_provenance_session("codex", "default", "bloated") is True
    temp_root = tmp_path / "temp"
    snapshot_root = temp_root / "didwhat-source-snapshots"
    stale = snapshot_root / "didwhat-source-old"
    stale.mkdir(parents=True)
    (stale / "source.db").write_bytes(b"b" * 2048)
    old_mtime = time.time() - 7200
    os.utime(stale, (old_mtime, old_mtime))
    monkeypatch.setattr(disk_hygiene.tempfile, "gettempdir", lambda: str(temp_root))

    result = disk_hygiene.compact_storage(service.store, service.config, clean_temp=True, vacuum=True)
    assert set(result) == {
        "before_bytes", "after_bytes", "reclaimed_bytes", "cleaned_snapshots",
        "vacuumed", "wal_checkpointed",
    }
    assert result["cleaned_snapshots"] == 1 and not stale.exists()
    assert result["vacuumed"] is True and result["wal_checkpointed"] is True
    assert result["before_bytes"] > result["after_bytes"]
    assert result["reclaimed_bytes"] == result["before_bytes"] - result["after_bytes"]
    with sqlite3.connect(service.config.db_path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
    assert service.query_sessions(search="KeeperNeedle")["total"] == 1
    assert service.query_sessions(search="y" * 50)["total"] == 0

    wrapped = storage.compact_storage(service.config, clean_temp=False, vacuum=True)
    assert set(wrapped) == set(result)
    assert wrapped["vacuumed"] is True and wrapped["wal_checkpointed"] is True
    assert wrapped["cleaned_snapshots"] == 0
    with sqlite3.connect(service.config.db_path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_diagnose_storage_creates_no_wal_or_shm_sidecars_on_settled_db(tmp_path, monkeypatch):
    temp_root = tmp_path / "temp"
    monkeypatch.setattr(disk_hygiene.tempfile, "gettempdir", lambda: str(temp_root))
    store = DidWhatStore(tmp_path / "settled.db")
    store.upsert_session(make_session(), "core", "Core", None)
    db_path = store.db_path
    wal = db_path.with_name(db_path.name + "-wal")
    shm = db_path.with_name(db_path.name + "-shm")
    assert not wal.exists() and not shm.exists()

    report = disk_hygiene.diagnose_storage(store, DidWhatConfig(data_dir=tmp_path, db_path=db_path))

    assert report["schema_version"] == SCHEMA_VERSION
    assert report["table_counts"]["sessions"] == 1
    assert report["wal_bytes"] == 0
    assert not wal.exists() and not shm.exists()


def test_snapshot_detection_and_cleanup_only_touch_stale_dirs(tmp_path, monkeypatch):
    temp_root = tmp_path / "temp"
    snapshot_root = temp_root / "didwhat-source-snapshots"
    old = snapshot_root / "didwhat-source-old"
    fresh = snapshot_root / "didwhat-source-fresh"
    old.mkdir(parents=True)
    fresh.mkdir(parents=True)
    (old / "source.db").write_bytes(b"o" * 2048)
    (fresh / "source.db").write_bytes(b"f" * 4096)
    now = time.time()
    old_mtime = now - 7200
    os.utime(old, (old_mtime, old_mtime))
    os.utime(fresh, (now, now))
    monkeypatch.setattr(disk_hygiene.tempfile, "gettempdir", lambda: str(temp_root))
    store = DidWhatStore(tmp_path / "index.db")
    config = DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db")

    report = disk_hygiene.diagnose_storage(store, config)
    assert report["stale_snapshots"] == {"dir": str(snapshot_root), "count": 1, "bytes": 2048}

    result = disk_hygiene.compact_storage(store, config, clean_temp=True, vacuum=False)
    assert result["cleaned_snapshots"] == 1
    assert not old.exists()
    assert fresh.is_dir() and (fresh / "source.db").read_bytes() == b"f" * 4096


def test_archive_dir_resolution_respects_config_archive_dir(tmp_path, monkeypatch):
    temp_root = tmp_path / "temp"
    monkeypatch.setattr(disk_hygiene.tempfile, "gettempdir", lambda: str(temp_root))
    db_path = tmp_path / "index.db"
    store = DidWhatStore(db_path)
    archive = tmp_path / "custom-archive"
    archive.mkdir()
    (archive / "report.txt").write_bytes(b"1234")
    config = DidWhatConfig(data_dir=tmp_path, db_path=db_path, archive_dir=archive)

    for report in (
        storage.get_storage_report(config),
        disk_hygiene.diagnose_storage(store, config),
    ):
        assert report["archive"] == {
            "dir": str(archive),
            "exists": True,
            "file_count": 1,
            "bytes": 4,
        }
