from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

import pytest
import zstandard

import didwhat.sync as sync_module
from didwhat.adapters.agy import AgyAdapter
from didwhat.adapters.opencode import OpenCodeAdapter, ZCodeAdapter
from didwhat.config import DidWhatConfig
from didwhat.models import SourceDescriptor
from didwhat.service import DidWhatService
from didwhat.session_store import source_identity
from didwhat.source_io import (
    SourceReadError,
    cleanup_stale_snapshots,
    iter_jsonl,
    iter_jsonl_delta,
    iter_jsonl_objects,
)


TS = 1796785200000
TOOLS = [("opencode", OpenCodeAdapter, "opencode.db"), ("zcode", ZCodeAdapter, "cli/db/db.sqlite")]


class Cursors:
    def __init__(self, adapter):
        self.values, self.revisions = {}, {}
        adapter.bind_revisions(self.revisions.get, self.revisions.__setitem__)
        self.adapter = adapter

    def set(self, key, mtime, size, updated):
        self.values[key] = (mtime, size, updated)

    def collect(self, full_sync=False):
        return list(self.adapter.collect(self.values.get, self.set, full_sync=full_sync))


def adapter_at(kind, tool, root):
    return kind(SourceDescriptor(tool, tool, "default", tool, str(root), True,
        extra={"snapshot_dir": str(root / "private-snapshots")}))


def _isolate_temp(monkeypatch, tmp_path):
    monkeypatch.setattr(sync_module.tempfile, "gettempdir", lambda: str(tmp_path))


def _service(tmp_path, name):
    data_dir = tmp_path / name
    data_dir.mkdir(parents=True, exist_ok=True)
    return DidWhatService(DidWhatConfig(data_dir=data_dir, db_path=tmp_path / f"{name}.db"))


def _drizzle_path(root, tool):
    rel = "cli/db/db.sqlite" if tool == "zcode" else "opencode.db"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _create_drizzle_db(root, tool, sessions=20):
    path = _drizzle_path(root, tool)
    writer = sqlite3.connect(path)
    try:
        writer.execute(
            "CREATE TABLE session(id TEXT PRIMARY KEY, title TEXT, directory TEXT, time_created INT, "
            "time_updated INT, time_deleted INT, tokens_input INT)"
        )
        writer.execute("CREATE TABLE message(id TEXT, session_id TEXT, time_created INT, data TEXT)")
        writer.execute(
            "CREATE TABLE part(id TEXT, message_id TEXT, session_id TEXT, time_created INT, data TEXT)"
        )
        if tool == "zcode":
            writer.execute(
                "CREATE TABLE tool_usage(session_id TEXT, tool_name TEXT, status TEXT, exit_code INT, "
                "retry_count INT, error_message TEXT)"
            )
        for index in range(sessions):
            sid = f"ses-{index:02d}"
            ts = TS + index * 1000
            writer.execute(
                "INSERT INTO session VALUES(?,?,?,?,?,NULL,0)",
                (sid, f"Session {index}", str(root / f"project-{index}"), ts, ts),
            )
            for suffix, role, body in (("u", "user", f"Task {index}"), ("a", "assistant", f"Done {index}")):
                mid = f"msg-{index}-{suffix}"
                writer.execute(
                    "INSERT INTO message VALUES(?,?,?,?)",
                    (mid, sid, ts, json.dumps({"role": role, "modelID": "test-model"})),
                )
                writer.execute(
                    "INSERT INTO part VALUES(?,?,?,?,?)",
                    (f"part-{index}-{suffix}", mid, sid, ts, json.dumps({"type": "text", "text": body})),
                )
            if tool == "zcode":
                writer.execute(
                    "INSERT INTO tool_usage VALUES(?,?,?,?,?,?)",
                    (sid, "bash", "completed", 0, 0, ""),
                )
        writer.commit()
    finally:
        writer.close()
    return path


def _append_drizzle_message(root, tool, sid="ses-05", index=5):
    path = _drizzle_path(root, tool)
    writer = sqlite3.connect(path)
    try:
        ts = TS + 500000
        writer.execute("UPDATE session SET time_updated=? WHERE id=?", (ts, sid))
        mid = f"msg-{index}-new"
        writer.execute(
            "INSERT INTO message VALUES(?,?,?,?)",
            (mid, sid, ts, json.dumps({"role": "assistant", "modelID": "test-model"})),
        )
        writer.execute(
            "INSERT INTO part VALUES(?,?,?,?,?)",
            (f"part-{index}-new", mid, sid, ts, json.dumps({"type": "text", "text": "New incremental tail"})),
        )
        writer.commit()
    finally:
        writer.close()


def _soft_delete_drizzle(root, tool, sid="ses-01"):
    path = _drizzle_path(root, tool)
    writer = sqlite3.connect(path)
    try:
        writer.execute("UPDATE session SET time_deleted=?, time_updated=? WHERE id=?", (TS + 700000, TS + 700000, sid))
        writer.commit()
    finally:
        writer.close()


def _hard_delete_drizzle(root, tool, sid="ses-01"):
    path = _drizzle_path(root, tool)
    writer = sqlite3.connect(path)
    try:
        writer.execute("DELETE FROM session WHERE id=?", (sid,))
        writer.commit()
    finally:
        writer.close()


def _index_snapshot(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        queries = {
            "sessions": (
                "SELECT uid,primary_source_tool,primary_instance,native_session_id,sources_json,started_at_ms,"
                "ended_at_ms,primary_date,cwd,git_repo,git_branch,project_key,project_name,project_override,"
                "title,first_user_prompt,summary,model,turn_count,message_count,tool_call_count,tokens_used,"
                "friction_json,meta_json,raw_ref,included_in_report FROM sessions ORDER BY uid"
            ),
            "provenance": (
                "SELECT source_id,session_uid,source_tool,instance_name,native_session_id,payload_json "
                "FROM session_provenance ORDER BY source_id"
            ),
            "source_messages": (
                "SELECT source_id,seq,role,content,timestamp_ms,tool_name,is_error,meta_json "
                "FROM source_messages ORDER BY source_id,seq"
            ),
            "session_messages": (
                "SELECT session_uid,seq,role,content,timestamp_ms,tool_name,is_error,meta_json "
                "FROM session_messages ORDER BY session_uid,seq"
            ),
            "aliases": "SELECT alias_key,session_uid FROM session_aliases ORDER BY alias_key",
            "dates": "SELECT session_uid,local_date FROM session_dates ORDER BY session_uid,local_date",
            "cursors": (
                "SELECT source_key,item_key,mtime_ns,size,updated_at_ms,revision "
                "FROM sync_cursors ORDER BY source_key,item_key"
            ),
        }
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "source_model_usage" in tables:
            queries["usage"] = "SELECT * FROM source_model_usage ORDER BY source_id,event_id"
        return {
            name: [tuple(row) for row in conn.execute(sql).fetchall()]
            for name, sql in queries.items()
        }
    finally:
        conn.close()


def _prefix_hash(path, offset):
    with path.open("rb") as file:
        return hashlib.sha256(file.read(min(4096, offset))).hexdigest()


@pytest.mark.parametrize("tool, adapter_cls, db_rel", TOOLS)
def test_opencode_zcode_incremental_append_skips_unchanged_sessions_and_matches_full_sync(
    tmp_path, monkeypatch, tool, adapter_cls, db_rel
):
    _isolate_temp(monkeypatch, tmp_path)
    root = tmp_path / "source"
    _create_drizzle_db(root, tool, sessions=20)
    desc = SourceDescriptor(tool, tool, "default", tool.title(), str(root), True)
    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])

    svc = _service(tmp_path, "incremental")
    first = svc.sync(source_keys=[tool])
    assert first["ok"] and first["status"] == "ok"
    assert first["total_upserted"] == 20

    _append_drizzle_message(root, tool)
    second = svc.sync(source_keys=[tool])
    assert second["ok"] and second["status"] == "ok"
    source = second["sources"][0]
    assert source["status"] == "ok"
    assert source["upserted"] == 1
    assert source["skipped_items"] == 19
    assert source["checked_items"] >= 20
    assert source["collect_ms"] >= 0 and source["resolve_ms"] >= 0 and source["write_ms"] >= 0
    with svc.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 20
        assert conn.execute(
            "SELECT count(*) FROM source_messages WHERE content='New incremental tail'"
        ).fetchone()[0] == 1

    fresh = _service(tmp_path, "fresh")
    full = fresh.sync(source_keys=[tool], full_sync=True)
    assert full["ok"] and full["total_upserted"] == 20
    assert _index_snapshot(svc.config.db_path) == _index_snapshot(fresh.config.db_path)


def _install_delete_hook(monkeypatch, store):
    if callable(getattr(store, "delete_provenance_session", None)):
        return

    def delete_provenance_session(source_tool, instance_name, native_session_id):
        source_id = source_identity(source_tool, instance_name, native_session_id)
        with store.batch() as conn:
            row = conn.execute(
                "SELECT session_uid FROM session_provenance WHERE source_id=?", (source_id,)
            ).fetchone()
            if row is None:
                return False
            uid = row["session_uid"]
            conn.execute("DELETE FROM session_provenance WHERE source_id=?", (source_id,))
            remaining = conn.execute(
                "SELECT count(*) FROM session_provenance WHERE session_uid=?", (uid,)
            ).fetchone()[0]
            if remaining == 0:
                conn.execute("DELETE FROM sessions_fts WHERE uid=?", (uid,))
                conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
            else:
                store._refresh_session(conn, uid)
            return True

    monkeypatch.setattr(store, "delete_provenance_session", delete_provenance_session, raising=False)


@pytest.mark.parametrize("tool, adapter_cls, db_rel", TOOLS)
def test_opencode_zcode_soft_delete_matches_fresh_full_sync(
    tmp_path, monkeypatch, tool, adapter_cls, db_rel
):
    _isolate_temp(monkeypatch, tmp_path)
    root = tmp_path / "source"
    _create_drizzle_db(root, tool, sessions=4)
    desc = SourceDescriptor(tool, tool, "default", tool.title(), str(root), True)
    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])

    svc = _service(tmp_path, "incremental-delete")
    _install_delete_hook(monkeypatch, svc.store)
    assert svc.sync(source_keys=[tool])["total_upserted"] == 4

    _soft_delete_drizzle(root, tool, sid="ses-01")
    deleted = svc.sync(source_keys=[tool])
    assert deleted["ok"] and deleted["status"] == "ok"
    assert deleted["total_upserted"] == 0
    assert deleted["sources"][0]["skipped_items"] == 3
    with svc.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 3

    fresh = _service(tmp_path, "fresh-delete")
    full = fresh.sync(source_keys=[tool], full_sync=True)
    assert full["ok"] and full["total_upserted"] == 3
    assert _index_snapshot(svc.config.db_path) == _index_snapshot(fresh.config.db_path)


@pytest.mark.parametrize("tool, adapter_cls, db_rel", TOOLS)
def test_opencode_zcode_hard_delete_matches_fresh_full_sync(
    tmp_path, monkeypatch, tool, adapter_cls, db_rel
):
    _isolate_temp(monkeypatch, tmp_path)
    root = tmp_path / "source"
    _create_drizzle_db(root, tool, sessions=4)
    desc = SourceDescriptor(tool, tool, "default", tool.title(), str(root), True)
    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])

    svc = _service(tmp_path, "incremental-hard-delete")
    assert svc.sync(source_keys=[tool])["total_upserted"] == 4

    _hard_delete_drizzle(root, tool, sid="ses-01")
    deleted = svc.sync(source_keys=[tool])
    assert deleted["ok"] and deleted["status"] == "ok"
    assert deleted["total_upserted"] == 0
    with svc.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 3
        assert conn.execute(
            "SELECT count(*) FROM sync_cursors WHERE source_key=? AND item_key='session:ses-01'",
            (desc.key,),
        ).fetchone()[0] == 0

    fresh = _service(tmp_path, "fresh-hard-delete")
    full = fresh.sync(source_keys=[tool], full_sync=True)
    assert full["ok"] and full["total_upserted"] == 3
    assert _index_snapshot(svc.config.db_path) == _index_snapshot(fresh.config.db_path)


def test_opencode_soft_delete_hook_and_mark_deleted_standalone(tmp_path):
    root = tmp_path / "source"
    path = _create_drizzle_db(root, "opencode", sessions=1)
    writer = sqlite3.connect(path)
    writer.execute("UPDATE session SET time_deleted=?, time_updated=? WHERE id='ses-00'", (TS + 9, TS + 9))
    writer.commit()
    writer.close()

    adapter = adapter_at(OpenCodeAdapter, "opencode", root)
    adapter.mark_deleted("ses-00")  # Standalone no-op before a delete hook is bound.
    deleted = []
    adapter.bind_delete(deleted.append)
    state = Cursors(adapter)
    assert state.collect() == []
    assert deleted == ["ses-00"]
    assert state.values["session:ses-00"][2] == TS + 9
    assert "session:ses-00" in state.revisions
    assert state.collect() == []
    assert deleted == ["ses-00"]


@pytest.mark.parametrize("compressed", [False, True])
def test_jsonl_objects_parses_once_and_rejects_like_iter_jsonl(tmp_path, compressed):
    def write(payload: bytes):
        target = tmp_path / ("records.jsonl.zst" if compressed else "records.jsonl")
        target.write_bytes(zstandard.ZstdCompressor().compress(payload) if compressed else payload)
        return target

    good = write(b'{"a":1}\n\n{"b":[2,3]}\n{"final":true}')
    assert list(iter_jsonl_objects(good)) == [{"a": 1}, {"b": [2, 3]}, {"final": True}]
    assert [json.loads(line) for line in iter_jsonl(good)] == list(iter_jsonl_objects(good))

    oversized = write(b'{"message":"' + b"x" * 10000 + b'"}\n')
    for kwargs in ({"max_bytes": 100}, {"max_record": 1000}):
        with pytest.raises(SourceReadError) as legacy_error:
            list(iter_jsonl(oversized, **kwargs))
        with pytest.raises(SourceReadError) as objects_error:
            list(iter_jsonl_objects(oversized, **kwargs))
        assert str(objects_error.value) == str(legacy_error.value)

    for invalid in (b'{"bad":', b"\xff\n"):
        bad = write(invalid)
        with pytest.raises(SourceReadError) as legacy_error:
            list(iter_jsonl(bad))
        with pytest.raises(SourceReadError) as objects_error:
            list(iter_jsonl_objects(bad))
        assert str(objects_error.value) == str(legacy_error.value)
        assert "Invalid JSONL" in str(objects_error.value)


def test_iter_jsonl_delta_append_and_mismatches_reset(tmp_path):
    path = tmp_path / "delta.jsonl"
    path.write_bytes(b'{"n":1}\n{"n":2}\n')
    st = path.stat()
    initial = iter_jsonl_delta(path, 0, hashlib.sha256(b"").hexdigest(), st.st_dev, st.st_ino)
    assert not initial.reset
    assert list(initial.records) == [{"n": 1}, {"n": 2}]
    assert initial.new_offset == st.st_size
    assert initial.prefix_sha256 == _prefix_hash(path, initial.new_offset)
    assert (initial.dev, initial.ino) == (st.st_dev, st.st_ino)

    with path.open("ab") as file:
        file.write(b'{"n":3}\n')
    appended = iter_jsonl_delta(
        path, initial.new_offset, initial.prefix_sha256, initial.dev, initial.ino
    )
    assert not appended.reset
    assert list(appended.records) == [{"n": 3}]
    assert appended.new_offset == path.stat().st_size
    assert appended.prefix_sha256 == _prefix_hash(path, appended.new_offset)

    with path.open("r+b") as file:
        file.truncate(initial.new_offset - 1)
    truncated = iter_jsonl_delta(
        path, initial.new_offset, initial.prefix_sha256, initial.dev, initial.ino
    )
    assert truncated.reset and list(truncated.records) == []

    content = b'{"n":1}\n{"n":2}\n{"n":3}\n'
    path.write_bytes(content)
    current = path.stat()
    full_offset = len(content)
    prefix = _prefix_hash(path, full_offset)
    path.write_bytes(b'{"x":1}\n{"n":2}\n{"n":3}\n')  # Same size, different prefix.
    rewritten = iter_jsonl_delta(path, full_offset, prefix, current.st_dev, current.st_ino)
    assert rewritten.reset and list(rewritten.records) == []

    inode_mismatch = iter_jsonl_delta(
        path, full_offset, _prefix_hash(path, full_offset), current.st_dev, current.st_ino + 1
    )
    assert inode_mismatch.reset and list(inode_mismatch.records) == []
    dev_mismatch = iter_jsonl_delta(
        path, full_offset, _prefix_hash(path, full_offset), current.st_dev + 1, current.st_ino
    )
    assert dev_mismatch.reset and list(dev_mismatch.records) == []
    boundary_mismatch = iter_jsonl_delta(
        path, 3, _prefix_hash(path, 3), current.st_dev, current.st_ino
    )
    assert boundary_mismatch.reset and list(boundary_mismatch.records) == []


def test_cleanup_stale_snapshots_removes_only_old_matching_directories(tmp_path):
    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    old = snapshot_dir / "didwhat-source-old"
    old.mkdir()
    (old / "source.db").write_bytes(b"old")
    fresh = snapshot_dir / "didwhat-source-fresh"
    fresh.mkdir()
    (fresh / "source.db").write_bytes(b"fresh")
    unrelated = snapshot_dir / "other-old"
    unrelated.mkdir()
    (unrelated / "keep.txt").write_text("keep", encoding="utf-8")
    named_file = snapshot_dir / "didwhat-source-file"
    named_file.write_text("not a directory", encoding="utf-8")
    old_time = time.time() - 7200
    for target in (old, unrelated, named_file):
        os.utime(target, (old_time, old_time))

    assert cleanup_stale_snapshots(snapshot_dir, max_age_seconds=3600) == 1
    assert not old.exists()
    assert fresh.exists() and unrelated.exists() and named_file.exists()
    assert cleanup_stale_snapshots(snapshot_dir, max_age_seconds=3600) == 0
    assert cleanup_stale_snapshots(tmp_path / "missing", max_age_seconds=3600) == 0


def test_sync_marks_adapted_false_as_unadapted_without_failure(tmp_path, monkeypatch):
    _isolate_temp(monkeypatch, tmp_path)
    svc = _service(tmp_path, "unadapted")
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)
    desc.adapted = False
    cleanup_calls = []
    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync_module, "create_adapter", lambda _: (_ for _ in ()).throw(
        AssertionError("unadapted source must not create an adapter")
    ))
    monkeypatch.setattr(
        sync_module, "cleanup_stale_snapshots", lambda directory: cleanup_calls.append(directory) or 0
    )

    result = svc.sync()
    assert cleanup_calls == [tmp_path / "didwhat-source-snapshots"]
    assert result["ok"] is True and result["status"] == "ok"
    assert result["total_upserted"] == 0
    source = result["sources"][0]
    assert source["status"] == "unadapted" and source["error"] is None
    with svc.store.connection() as conn:
        row = conn.execute(
            "SELECT last_status,last_error FROM sources WHERE source_key='pi'"
        ).fetchone()
        assert row["last_status"] == "unadapted" and row["last_error"] is None


def test_agy_handles_empty_and_desktop_style_conversation_dbs(tmp_path):
    root = tmp_path / "agy"
    conversations = root / "conversations"
    conversations.mkdir(parents=True)
    (conversations / "empty.db").write_bytes(b"")
    sqlite3.connect(conversations / "no-steps.db").close()

    desktop = conversations / "desktop.db"
    writer = sqlite3.connect(desktop)
    try:
        writer.execute("CREATE TABLE trajectory_meta(trajectory_id TEXT)")
        writer.execute(
            "CREATE TABLE steps(idx INT, step_type INT, status INT, has_subtrajectory INT, "
            "metadata BLOB, error_details BLOB, permissions BLOB, task_details BLOB, "
            "render_info BLOB, step_payload BLOB, step_format INT)"
        )
        user_text = b"Desktop request"
        assistant_text = b"Desktop answer"
        writer.execute(
            "INSERT INTO steps VALUES(0,14,3,0,?,NULL,NULL,NULL,NULL,?,0)",
            (user_text, bytes([10, len(user_text)]) + user_text),
        )
        writer.execute(
            "INSERT INTO steps VALUES(1,15,3,0,?,NULL,NULL,NULL,NULL,?,0)",
            (assistant_text, bytes([10, len(assistant_text)]) + assistant_text),
        )
        writer.commit()
    finally:
        writer.close()

    state = Cursors(adapter_at(AgyAdapter, "agy", root))
    sessions = state.collect()
    assert [s.native_session_id for s in sessions] == ["desktop"]
    assert sessions[0].messages[0].role == "user"
    assert state.collect() == []
