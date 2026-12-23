from __future__ import annotations

import json
import sqlite3

import pytest

from didwhat import report_v2_schema
from didwhat.report_freshness import legacy_semantic_manifest
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from didwhat.storage import DidWhatStore
from report_fixtures import seeded


V2_TABLES = ("report_call_reservations", "report_project_results", "report_steps", "report_facts", "report_material_dependencies",
    "report_materials", "report_index_sources", "report_message_versions", "report_source_revisions")


def legacy_v5(service):
    with service.store.batch() as conn:
        for trigger in ("report_version_insert", "report_version_delete", "report_version_update", "report_source_revision_insert", "report_source_revision_delete", "report_source_revision_update"):
            conn.execute("DROP TRIGGER " + trigger)
        for table in V2_TABLES:
            conn.execute("DROP TABLE " + table)
        conn.execute("UPDATE meta SET value='5' WHERE key='schema_version'")


def test_a11_v5_upgrade_preserves_legacy_v1_manifests_drafts_and_choices(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    pid = daily["projects"][0]["project_id"]
    daily = service.update_report(daily["report_id"], daily["revision"], {pid: "Preserved manual draft"})
    # A real V1 semantic manifest is retained, not relabelled to match the new algorithm.
    daily["period_manifest"] = legacy_semantic_manifest(service, daily["request"])
    scoped = dict(daily["request"], project_ids=[pid])
    daily["day_manifests"][pid + ":2026-12-08"] = legacy_semantic_manifest(service, scoped, True)
    daily = service.reports.repo.update_report(daily, daily["revision"])
    snapshot = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    item = service.create_backlog_item("Core", "Retained pool item", planned_date="2026-12-11")
    service.reports.stop()
    legacy_v5(service)
    calls = len(supplier.calls)
    upgraded = DidWhatService(service.config)
    upgraded.reports.provider_factory = supplier.provider
    read = upgraded.get_report(daily["report_id"])
    assert read["revision"] == daily["revision"] and "Preserved manual draft" in read["content_md"] and not read["stale"]
    assert not upgraded.get_snapshot(snapshot["snapshot_id"])["stale"]
    assert upgraded.list_backlog_items()["items"][0]["item_id"] == item["item_id"] and len(supplier.calls) == calls
    with upgraded.store.connection() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and not conn.execute("PRAGMA foreign_key_check").fetchall()
    backup = service.config.db_path.with_name("index.db.pre-v6.bak")
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "5"
        assert conn.execute("SELECT revision FROM reports WHERE report_id=?", (daily["report_id"],)).fetchone()[0] == daily["revision"]


def test_a11_migration_failure_is_atomic_and_recovery_backup_is_reusable(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    service.set_session_included(uid, False)
    service.create_backlog_item("Core", "Before migration")
    legacy_v5(service)
    original = report_v2_schema.ensure_report_v2_schema
    def fail(conn):
        conn.execute("CREATE TABLE migration_probe(value TEXT)")
        raise RuntimeError("Injected migration failure")
    monkeypatch.setattr(report_v2_schema, "ensure_report_v2_schema", fail)
    with pytest.raises(RuntimeError, match="Injected migration failure"):
        DidWhatStore(service.config.db_path)
    with sqlite3.connect(service.config.db_path) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "5"
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='migration_probe'").fetchone()
        assert conn.execute("SELECT included_in_report FROM sessions WHERE uid=?", (uid,)).fetchone()[0] == 0
    monkeypatch.setattr(report_v2_schema, "ensure_report_v2_schema", original)
    restored = DidWhatService(service.config)
    assert restored.list_backlog_items()["items"][0]["text"] == "Before migration" and not supplier.calls


def test_a11_compatible_fallback_keeps_v2_history_readable(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    yearly = service.generate_report(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC", wait=True)
    service.configure_reports(dict(service.reports.settings(), engine_v2=False))
    assert service.get_report(yearly["report_id"])["content_md"] == yearly["content_md"]
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert daily["report_type"] == "daily" and daily["projects"][0]["items"][0]["references"]
    with pytest.raises(ReportError) as failure:
        service.generate_report(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", wait=True)
    assert failure.value.code == "engine_v2_disabled"
    service.configure_reports(dict(service.reports.settings(), engine_v2=True))
    calls = len(supplier.calls)
    again = service.generate_report(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC", wait=True)
    assert len(supplier.calls) == calls and again["content_md"] == yearly["content_md"]


def test_a11_restore_to_new_v5_path_keeps_upgraded_history_intact(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    original = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    legacy_v5(service)
    upgraded = DidWhatService(service.config)
    upgraded.reports.provider_factory = supplier.provider
    newer = upgraded.generate_report(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC", wait=True)
    upgraded.reports.stop()
    backup = service.config.db_path.with_name("index.db.pre-v6.bak")
    recovered = tmp_path / "recovered-v5.db"
    with sqlite3.connect(backup) as source, sqlite3.connect(recovered) as destination:
        source.backup(destination)
    with sqlite3.connect(recovered) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "5"
        assert conn.execute("SELECT report_id FROM reports").fetchall() == [(original["report_id"],)]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert upgraded.get_report(newer["report_id"])["report_type"] == "yearly"
    assert len(upgraded.list_reports()["reports"]) == 2


def test_a06_revision_conflict_never_overwrites_a_manual_edit(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    pid = daily["projects"][0]["project_id"]
    edited = []
    def edit_once():
        if "facts" in supplier.calls[-1] and not edited:
            edited.append(service.update_report(daily["report_id"], daily["revision"], {pid: "Other client manual edit"}))
    supplier.on_request = edit_once
    with pytest.raises(ReportError) as failure:
        service.rewrite_report(daily["report_id"], pid, daily["revision"], "new wording", wait=True)
    assert failure.value.code == "revision_conflict"
    assert service.get_report(daily["report_id"])["projects"][0]["content_md"] == "Other client manual edit"


def test_v4_metadata_and_v6_ddl_roll_back_together_and_reopen_is_idempotent(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    service.set_session_included(uid, False)
    legacy_v5(service)
    with service.store.batch() as conn:
        conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
        conn.execute("UPDATE session_provenance SET payload_json=json_remove(payload_json,'$.report_stats')")
        before = conn.execute("SELECT source_id,payload_json FROM session_provenance ORDER BY source_id").fetchall()
        before = [tuple(row) for row in before]
    original = report_v2_schema.ensure_report_v2_schema
    def fail(conn):
        assert conn.execute("SELECT json_extract(payload_json,'$.report_stats.count') FROM session_provenance").fetchone()[0] is not None
        conn.execute("CREATE TABLE migration_probe(value TEXT)")
        raise RuntimeError("Injected v4 migration failure")
    monkeypatch.setattr(report_v2_schema, "ensure_report_v2_schema", fail)
    with pytest.raises(RuntimeError, match="Injected v4 migration failure"):
        DidWhatStore(service.config.db_path)
    with sqlite3.connect(service.config.db_path) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "4"
        assert conn.execute("SELECT source_id,payload_json FROM session_provenance ORDER BY source_id").fetchall() == before
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='migration_probe'").fetchone()
        assert conn.execute("SELECT included_in_report FROM sessions WHERE uid=?", (uid,)).fetchone()[0] == 0
    monkeypatch.setattr(report_v2_schema, "ensure_report_v2_schema", original)
    for _ in range(2):
        reopened = DidWhatStore(service.config.db_path)
        with reopened.connection() as conn:
            assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"
            assert conn.execute("SELECT included_in_report FROM sessions WHERE uid=?", (uid,)).fetchone()[0] == 0
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    assert not supplier.calls


def test_v4_execution_flag_repair_preserves_transcript_ids_user_state_and_rebuilds_lean_fts(tmp_path, monkeypatch):
    from didwhat.models import NormalizedMessage
    from didwhat.session_store import SessionStore
    from report_fixtures import ms, put
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    uid, _ = put(service, "old-tool", [NormalizedMessage(1, "tool",
        "Process exited with code 1\nOutput:\nfailed", ms("2026-12-08T10:00:00Z"), is_error=False)])
    service.set_session_project(uid, "Manual project")
    service.set_session_included(uid, False)
    legacy_v5(service)
    with service.store.batch() as conn:
        conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
        source_id = json.loads(conn.execute("SELECT meta_json FROM sessions WHERE uid=?", (uid,)).fetchone()[0])["transcript_source_id"]
        conn.execute("UPDATE source_messages SET is_error=0 WHERE source_id=?", (source_id,))
        # v7 stores session_messages as a compatibility VIEW over source_messages;
        # there is no physical duplicate transcript table to update separately.
        conn.execute("UPDATE session_provenance SET payload_json=json_set(payload_json,'$.friction.tool_error_count',0) WHERE source_id=?", (source_id,))
        conn.execute("UPDATE sessions SET title='Manual session title',friction_json=json_set(friction_json,'$.tool_error_count',0) WHERE uid=?", (uid,))
        conn.execute("UPDATE sessions_fts SET title='Manual session title' WHERE uid=?", (uid,))
        before = dict(conn.execute("SELECT * FROM sessions WHERE uid=?", (uid,)).fetchone())
        messages = [tuple(r) for r in conn.execute("SELECT id,seq,role,content,timestamp_ms,meta_json FROM session_messages WHERE session_uid=?", (uid,))]
    monkeypatch.setattr(SessionStore, "_refresh_fts", lambda *args: pytest.fail("Execution repair must not rewrite unchanged FTS"))
    upgraded = DidWhatStore(service.config.db_path)
    with upgraded.connection() as conn:
        after = dict(conn.execute("SELECT * FROM sessions WHERE uid=?", (uid,)).fetchone())
        assert {k:v for k,v in before.items() if k not in {"friction_json","evidence_revision"}} == {
            k:v for k,v in after.items() if k not in {"friction_json","evidence_revision"}}
        assert json.loads(after["friction_json"])["tool_error_count"] == 1
        assert after["evidence_revision"] == before["evidence_revision"] + 1
        assert conn.execute("SELECT is_error FROM source_messages WHERE source_id=?", (source_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT is_error FROM session_messages WHERE session_uid=?", (uid,)).fetchone()[0] == 1
        assert [tuple(r) for r in conn.execute("SELECT id,seq,role,content,timestamp_ms,meta_json FROM session_messages WHERE session_uid=?", (uid,))] == messages
        # v7 intentionally converts session_messages to a view (ids are source_messages.rowid)
        # and rebuilds the lean FTS index once through sessions_fts_map. The old rowid/title-only
        # FTS snapshot therefore cannot be compared byte-for-byte; instead verify the view rowids
        # and the map-based FTS rebuild honestly.
        assert conn.execute("SELECT type FROM sqlite_master WHERE name='session_messages'").fetchone()[0] == "view"
        view_ids = [r[0] for r in conn.execute("SELECT id FROM session_messages WHERE session_uid=? ORDER BY seq", (uid,))]
        source_ids = [r[0] for r in conn.execute("SELECT rowid FROM source_messages WHERE source_id=? ORDER BY seq", (source_id,))]
        assert view_ids == source_ids
        mapping = conn.execute("SELECT doc_id FROM sessions_fts_map WHERE uid=?", (uid,)).fetchone()
        fts_row = conn.execute(
            "SELECT rowid,uid,title,project_name,first_user_prompt,summary,body_text FROM sessions_fts WHERE uid=?",
            (uid,),
        ).fetchone()
        assert mapping is not None and fts_row is not None and fts_row["rowid"] == mapping["doc_id"]
        assert fts_row["title"] == "Manual session title" and fts_row["project_name"] == "Manual project"
        assert "Process exited with code 1" not in fts_row["body_text"]
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"
    assert not supplier.calls
