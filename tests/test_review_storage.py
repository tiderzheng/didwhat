from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from didwhat import schema
from didwhat.config import DidWhatConfig
from didwhat.models import NormalizedMessage, NormalizedSession
from didwhat.service import DidWhatService
from didwhat.storage import DidWhatStore
from report_fixtures import seeded
from test_review_regressions import DAY, TS, make_planner


@pytest.mark.parametrize("version", [0, 2, 3, 4])
def test_every_schema_path_initializes_backlog_before_business_reads(tmp_path, version):
    config = DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db")
    if version:
        original = DidWhatService(config)
        with original.store.batch() as conn:
            conn.execute("DROP TABLE report_backlog_items")
            conn.execute("DROP TABLE report_backlog_plans")
            if version == 2:
                for table in ("report_model_usage", "source_model_usage", "report_extraction_cache", "reports", "report_snapshots", "report_jobs", "report_runtime_leases"):
                    conn.execute(f"DROP TABLE {table}")
            elif version == 3:
                conn.execute("DROP TABLE report_model_usage")
                conn.execute("DROP TABLE source_model_usage")
            conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(version),))
    service = DidWhatService(config)
    with service.store.connection() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"
        assert "revision" in {r[1] for r in conn.execute("PRAGMA table_info(report_backlog_items)")}
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    item = service.create_backlog_item("Synthetic", "original")
    with pytest.raises(RuntimeError):
        with service.store.batch() as conn:
            service.update_backlog_item(item["item_id"], {"text": "rolled back"})
            assert service.list_backlog_items()["items"][0]["text"] == "rolled back" and conn.in_transaction
            raise RuntimeError("rollback")
    assert service.list_backlog_items()["items"][0]["text"] == "original"


def test_v4_upgrade_preserves_history_choices_cursors_and_backlog(tmp_path, monkeypatch):
    service, _, uid, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
    snapshot = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    item = service.create_backlog_item("Core", "preserved", planned_date="2026-12-11", tags=["stable"])
    service.set_session_included(uid, False)
    service.set_session_project(uid, "Manual")
    service.store.set_cursor("codex:default", "synthetic", 1, 2, 3)
    with service.store.batch() as conn:
        conn.execute("ALTER TABLE report_backlog_items DROP COLUMN revision")
        conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
    upgraded = DidWhatService(service.config)
    assert upgraded.get_session_detail(uid)["project_override"] == "Manual"
    assert not upgraded.get_session_detail(uid)["included_in_report"]
    assert upgraded.store.get_cursor("codex:default", "synthetic") == (1, 2, 3)
    current = upgraded.list_backlog_items()["items"][0]
    assert current["text"] == item["text"] and current["planned_date"] == "2026-12-11" and current["tags"] == ["stable"]
    assert upgraded.reports.repo.report(daily["report_id"])["content_md"] == daily["content_md"]
    assert upgraded.reports.repo.snapshot(snapshot["snapshot_id"])["content_md"] == snapshot["content_md"]
    backup = service.config.db_path.with_name("index.db.pre-v5.bak")
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "4"
        assert conn.execute("SELECT text FROM report_backlog_items").fetchone()[0] == "preserved"
    with upgraded.store.connection() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_v4_derived_execution_flags_and_transcript_richness_are_repaired(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    value = NormalizedSession("codex", "default", "old-tool", TS, TS, messages=[
        NormalizedMessage(1, "tool", "Process exited with code 127\nOutput:\nfailed", TS, meta={"event": "tool_result"}),
        NormalizedMessage(2, "tool", "Process exited with code 0\nOutput:\nError: sample", TS, meta={"event": "tool_result"}),
    ])
    uid = service.store.upsert_session(value, "old", "Old", None)[0]
    with service.store.batch() as conn:
        sid = conn.execute("SELECT source_id FROM session_provenance WHERE session_uid=?", (uid,)).fetchone()[0]
        conn.execute("UPDATE source_messages SET is_error=CASE seq WHEN 1 THEN 0 ELSE 1 END WHERE source_id=?", (sid,))
        payload = json.loads(conn.execute("SELECT payload_json FROM session_provenance WHERE source_id=?", (sid,)).fetchone()[0])
        payload.pop("report_stats")
        conn.execute("UPDATE session_provenance SET payload_json=? WHERE source_id=?", (json.dumps(payload), sid))
        conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
    upgraded = DidWhatService(service.config)
    messages = upgraded.get_session_detail(uid)["messages"]
    assert [m["is_error"] for m in messages] == [True, False]
    assert upgraded.get_session_detail(uid)["friction"]["tool_error_count"] == 1
    with upgraded.store.connection() as conn:
        payload = json.loads(conn.execute("SELECT payload_json FROM session_provenance WHERE source_id=?", (sid,)).fetchone()[0])
        assert payload["report_stats"] == {"count": 2, "chars": sum(len(m.content) for m in value.messages)}


def test_failed_upgrade_rolls_back_ddl_and_leaves_a_recovery_database(tmp_path, monkeypatch):
    config = DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db")
    original = DidWhatService(config)
    original.create_backlog_item("Core", "preserved")
    with original.store.batch() as conn:
        conn.execute("ALTER TABLE report_backlog_items DROP COLUMN revision")
        conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
    monkeypatch.setattr(schema, "migrate_evidence_metadata", lambda conn: (_ for _ in ()).throw(RuntimeError("migration failure")))
    with pytest.raises(RuntimeError, match="migration failure"):
        DidWhatStore(config.db_path)
    with sqlite3.connect(config.db_path) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "4"
        assert "revision" not in {r[1] for r in conn.execute("PRAGMA table_info(report_backlog_items)")}
        assert conn.execute("SELECT text FROM report_backlog_items").fetchone()[0] == "preserved"
    assert config.db_path.with_name("index.db.pre-v5.bak").is_file()


def test_plan_update_failure_rolls_back_every_item_and_applied_flag(tmp_path, monkeypatch):
    service, _ = make_planner(tmp_path, monkeypatch)
    service.create_backlog_item("Other", "second")
    plan = service.plan_backlog_spread([DAY])
    before = service.list_backlog_items()["items"]
    class Connection(sqlite3.Connection):
        updates = 0
        def execute(self, sql, *args, **kwargs):
            if sql.startswith("UPDATE report_backlog_items SET planned_date="):
                self.updates += 1
                if self.updates == 2:
                    raise sqlite3.OperationalError("synthetic write failure")
            return super().execute(sql, *args, **kwargs)
    def connect():
        conn = sqlite3.connect(service.config.db_path, factory=Connection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn
    monkeypatch.setattr(service.store, "connect", connect)
    with pytest.raises(sqlite3.OperationalError, match="synthetic write failure"):
        service.apply_backlog_plan(plan["plan_id"])
    current = service.list_backlog_items()
    assert current["items"] == before and not current["latest_plan"]["applied"]


def test_backlog_read_does_not_publish_an_outer_transaction(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    item = service.create_backlog_item("Core", "original")
    reader = DidWhatService(service.config)
    ready, read = threading.Event(), threading.Event()
    def writer():
        with pytest.raises(RuntimeError):
            with service.store.batch() as conn:
                service.update_backlog_item(item["item_id"], {"text": "private"})
                assert service.list_backlog_items()["items"][0]["text"] == "private" and conn.in_transaction
                ready.set()
                assert read.wait(10)
                raise RuntimeError("abort")
    def observe():
        assert ready.wait(10)
        try:
            return reader.list_backlog_items()["items"][0]["text"]
        finally:
            read.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        work = pool.submit(writer)
        assert pool.submit(observe).result(timeout=15) == "original"
        work.result(timeout=15)
    assert service.list_backlog_items()["items"][0]["text"] == "original"
