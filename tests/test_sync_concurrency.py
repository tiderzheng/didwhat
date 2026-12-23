from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import didwhat.sync as sync_module
from didwhat.adapters.base import BaseAdapter
from didwhat.cli import main as cli_main
from didwhat.config import DidWhatConfig
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage, NormalizedSession, SourceDescriptor
from didwhat.service import DidWhatService


def service(tmp_path):
    return DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))


def value(native="one"):
    return NormalizedSession("pi", "default", native, 1796785200000, 1796785200001,
        title="Work", messages=[NormalizedMessage(1, "user", "Fix worker", 1796785200000)])


def test_thread_local_transactions_close_connections_and_keep_uncommitted_writes_private(tmp_path, monkeypatch):
    svc = service(tmp_path)
    uid = svc.store.upsert_session(value(), "project", "Project", None)[0]
    connections, guard = [], threading.Lock()

    class TrackedConnection(sqlite3.Connection):
        was_closed = False

        def close(self):
            self.was_closed = True
            super().close()

    def tracked():
        conn = sqlite3.connect(str(svc.config.db_path), timeout=30, factory=TrackedConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        with guard:
            connections.append(conn)
        return conn

    monkeypatch.setattr(svc.store, "connect", tracked)
    ready, read_finished = threading.Event(), threading.Event()

    def writer():
        with svc.store.batch():
            svc.store.set_session_included(uid, False)
            ready.set()
            assert read_finished.wait(10)

    def reader():
        assert ready.wait(10)
        try:
            return svc.query_sessions(included_only=True)["total"]
        finally:
            read_finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_writer = pool.submit(writer)
        assert pool.submit(reader).result(timeout=15) == 1
        pending_writer.result(timeout=15)
    assert svc.query_sessions(included_only=True)["total"] == 0
    assert len(connections) == 3
    assert all(conn.was_closed for conn in connections)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[-1].execute("SELECT 1")


class BrokenAdapter(BaseAdapter):
    def collect(self, get_cursor, set_cursor, full_sync=False):
        yield value()
        self.acknowledge(set_cursor, "item", 1, 1, 1, "attempted")
        raise RuntimeError("Failed after first candidate")


def test_failed_source_retains_committed_items_and_errors_reach_cli_mcp(tmp_path, monkeypatch, capsys):
    svc = service(tmp_path)
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)
    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync_module, "create_adapter", lambda d: BrokenAdapter(d))
    result = svc.sync(source_keys=["pi"])
    assert not result["ok"] and result["status"] == "partial"
    assert result["total_upserted"] == 1 and result["total_merged"] == 0
    assert result["sources"][0]["attempted_upserted"] == 1
    with svc.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM sync_cursors").fetchone()[0] == 1
        assert conn.execute("SELECT last_status FROM sources").fetchone()[0] == "partial"
    assert svc.store.get_cursor("pi", "item") == (1, 1, 1)
    assert svc.store.get_revision("pi", "item") == "attempted"
    assert cli_main(["--db", str(svc.config.db_path), "sync", "--source", "pi", "--json"]) == 1
    assert not json.loads(capsys.readouterr().out)["ok"]
    reply = DidWhatMCPServer(svc).handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "sync_sessions", "arguments": {"sources": ["pi"]}}})
    assert reply["result"]["isError"]
    assert json.loads(reply["result"]["content"][0]["text"])["total_upserted"] == 1


def test_overlapping_syncs_have_one_writer_owner(tmp_path, monkeypatch):
    svc = service(tmp_path)
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)
    entered, release = threading.Event(), threading.Event()
    activity, starts = [], []
    guard = threading.Lock()

    class BlockingAdapter(BaseAdapter):
        def collect(self, get_cursor, set_cursor, full_sync=False):
            with guard:
                starts.append(1)
                activity.append(1)
                assert len(activity) == 1
                first = len(starts) == 1
            if first:
                entered.set()
                assert release.wait(10)
            yield value()
            with guard:
                activity.pop()

    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync_module, "create_adapter", lambda d: BlockingAdapter(d))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(svc.sync)
        assert entered.wait(10)
        second = pool.submit(svc.sync)
        release.set()
        assert first.result(timeout=15)["ok"] and second.result(timeout=15)["ok"]
    assert len(starts) == 2 and svc.query_sessions()["total"] == 1
