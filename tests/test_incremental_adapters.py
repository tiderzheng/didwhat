from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import zstandard

from didwhat.adapters.agy import AgyAdapter, extract_protobuf_strings
from didwhat.adapters.claude import ClaudeAdapter
from didwhat.adapters.codex import CodexAdapter
from didwhat.adapters.dsh import DshAdapter
from didwhat.adapters.opencode import OpenCodeAdapter
from didwhat.adapters.orca import OrcaAdapter
from didwhat.config import DidWhatConfig, discover_sources
from didwhat.models import SourceDescriptor
from didwhat.source_io import SourceReadError


TS = 1796785200000


def adapter_at(kind, tool, root):
    return kind(SourceDescriptor(tool, tool, "default", tool, str(root), True,
        extra={"snapshot_dir": str(root / "private-snapshots")}))


class Cursors:
    def __init__(self, adapter):
        self.values, self.revisions = {}, {}
        adapter.bind_revisions(self.revisions.get, self.revisions.__setitem__)
        self.adapter = adapter

    def set(self, key, mtime, size, updated):
        self.values[key] = (mtime, size, updated)

    def collect(self):
        return list(self.adapter.collect(self.values.get, self.set))


def protobuf(field, text):
    raw = text.encode()
    return bytes([(field << 3) | 2, len(raw)]) + raw


def test_agy_wal_only_and_brain_revision_are_not_skipped(tmp_path):
    directory = tmp_path / "conversations"; directory.mkdir()
    db = directory / "native.db"
    writer = sqlite3.connect(db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE steps(idx INT, step_type INT, status INT, error_details BLOB, step_payload BLOB, metadata BLOB)")
        writer.execute("INSERT INTO steps VALUES(0,14,1,NULL,?,NULL)", (protobuf(1, "Investigate worker"),))
        writer.commit()
        state = Cursors(adapter_at(AgyAdapter, "agy", tmp_path))
        assert len(state.collect()[0].messages) == 1
        assert state.collect() == []
        main = (db.stat().st_mtime_ns, db.stat().st_size)
        writer.execute("INSERT INTO steps VALUES(1,15,1,NULL,?,NULL)", (protobuf(1, "Delivery and tests completed"),))
        writer.commit()
        assert main == (db.stat().st_mtime_ns, db.stat().st_size)
        assert state.collect()[0].messages[-1].content == "Delivery and tests completed"
        brain = tmp_path / "brain" / "native"; brain.mkdir(parents=True)
        (brain / "walkthrough.md").write_text("Work notes", encoding="utf-8")
        assert state.collect()[0].meta["brain_artifacts"] == ["walkthrough.md"]
    finally:
        writer.close()


def test_codex_metadata_rename_without_transcript_append(tmp_path):
    sessions = tmp_path / "sessions"; sessions.mkdir()
    native = "11111111-2222-3333-4444-555555555555"
    transcript = sessions / f"rollout-{native}.jsonl"
    transcript.write_text("\n".join(json.dumps(record) for record in [
        {"type": "session_meta", "timestamp": "2026-12-09T03:00:00Z", "payload": {"id": native}},
        {"type": "response_item", "timestamp": "2026-12-09T03:00:01Z", "payload": {"type": "message", "role": "user", "content": "Fix parser"}},
    ]), encoding="utf-8")
    writer = sqlite3.connect(tmp_path / "state_4.sqlite")
    try:
        writer.execute("CREATE TABLE threads(id TEXT, rollout_path TEXT, title TEXT)")
        writer.execute("INSERT INTO threads VALUES(?,?,?)", (native, str(transcript), "Old title")); writer.commit()
        state = Cursors(adapter_at(CodexAdapter, "codex", tmp_path))
        assert state.collect()[0].title == "Old title"
        assert state.collect() == []
        before = (transcript.stat().st_mtime_ns, transcript.stat().st_size)
        writer.execute("UPDATE threads SET title='Renamed title'"); writer.commit()
        assert state.collect()[0].title == "Renamed title"
        assert before == (transcript.stat().st_mtime_ns, transcript.stat().st_size)
    finally:
        writer.close()


def create_orca(writer):
    writer.execute("CREATE TABLE agent_session_records(session_id TEXT, record_json TEXT)")
    writer.execute("CREATE TABLE journal_items(session_id TEXT,ordinal INT,sequence INT,hidden INT,kind TEXT,message_role TEXT,codex_thread_id TEXT,prompt TEXT,assistant_prose TEXT,payload_json TEXT,turn_completed_at INT,queue_failed_outcome TEXT)")
    writer.execute("INSERT INTO agent_session_records VALUES('orca-1',?)", (json.dumps({
        "createdAt": TS, "updatedAt": TS, "provider": "codex", "conversationName": "Worker repair"}),))


def insert_orca_message(writer, seq, role, body):
    writer.execute("INSERT INTO journal_items VALUES('orca-1',?, ?,0,'message',?,NULL,NULL,NULL,?, ?,NULL)",
        (seq, seq, role, json.dumps({"body": {"text": body}, "observedAt": TS}), TS))


def test_orca_journal_and_orchestration_changes_with_unchanged_record_times(tmp_path):
    writer = sqlite3.connect(tmp_path / "agent-session-domain.db")
    create_orca(writer)
    insert_orca_message(writer, 1, "user", "Fix worker")
    writer.commit()
    orchestration = sqlite3.connect(tmp_path / "orchestration.db")
    try:
        orchestration.execute("CREATE TABLE runs(id TEXT, objective TEXT, coordinator_orca_session_id TEXT)")
        orchestration.execute("CREATE TABLE tasks(id TEXT, run_id TEXT, task_title TEXT, display_name TEXT, status TEXT)")
        orchestration.execute("INSERT INTO runs VALUES('run','Repair','orca-1')")
        orchestration.execute("INSERT INTO tasks VALUES('task','run','Implement fix','','running')")
        orchestration.commit()
        state = Cursors(adapter_at(OrcaAdapter, "orca", tmp_path))
        first = state.collect()[0]
        assert len(first.messages) == 1
        assert first.meta["orchestration_tasks"][0]["status"] == "running"
        assert state.collect() == []
        insert_orca_message(writer, 2, "assistant", "Validated delivery"); writer.commit()
        assert state.collect()[0].messages[-1].content == "Validated delivery"
        orchestration.execute("UPDATE tasks SET status='done'"); orchestration.commit()
        assert state.collect()[0].meta["orchestration_tasks"][0]["status"] == "done"
    finally:
        writer.close(); orchestration.close()


def test_live_changes_after_an_orca_snapshot_are_read_on_the_next_sync(tmp_path):
    writer = sqlite3.connect(tmp_path / "agent-session-domain.db")
    create_orca(writer); insert_orca_message(writer, 1, "user", "Initial request"); writer.commit()
    state = Cursors(adapter_at(OrcaAdapter, "orca", tmp_path))
    iterator = state.adapter.collect(state.values.get, state.set)
    try:
        assert len(next(iterator).messages) == 1
        insert_orca_message(writer, 2, "assistant", "New delivery after snapshot"); writer.commit()
        assert list(iterator) == []
        assert len(state.collect()[0].messages) == 2
    finally:
        iterator.close(); writer.close()


def test_live_changes_after_an_opencode_snapshot_do_not_roll_back_read_evidence(tmp_path):
    writer = sqlite3.connect(tmp_path / "opencode.db")
    writer.execute("CREATE TABLE session(id TEXT, title TEXT, time_created INT, time_updated INT)")
    writer.execute("INSERT INTO session VALUES('native','Old title',?,?)", (TS, TS)); writer.commit()
    state = Cursors(adapter_at(OpenCodeAdapter, "opencode", tmp_path))
    iterator = state.adapter.collect(state.values.get, state.set)
    try:
        assert next(iterator).title == "Old title"
        writer.execute("UPDATE session SET title='New title'"); writer.commit()
        assert list(iterator) == []
        assert state.collect()[0].title == "New title"
    finally:
        iterator.close(); writer.close()


@pytest.mark.parametrize("header_id", ["native", "session-native"])
def test_bad_dsh_cache_recovers_full_v4_tail_and_message_updates(tmp_path, header_id):
    cache = tmp_path / "storages/session_projcache/sessions"; cache.mkdir(parents=True)
    (cache / "session-native.json").write_text("{invalid", encoding="utf-8")
    logs = tmp_path / "sessions/session-native"; logs.mkdir(parents=True)
    records = [
        {"type": "session", "version": 4, "id": header_id, "createdAt": TS, "cwd": "/work/demo"},
        {"type": "user/message", "seq": 1, "time": TS, "data": {"content": "Instructions", "source": {"kind": "agent-instructions"}}},
        {"type": "user/message", "seq": 2, "time": TS + 1, "data": {"content": "Fix ingestion", "source": {"kind": "user"}}},
        {"type": "assistant/message", "seq": 3, "time": TS + 2, "data": {"message": {"id": "reply", "role": "assistant", "content": "x" * 300000}}},
        {"type": "assistant/message", "seq": 4, "time": TS + 3, "data": {"message": {"id": "reply", "role": "assistant", "content": "Final delivery past the old prefix budget"}}},
        {"type": "session/title", "seq": 5, "time": TS + 4, "data": {"title": "Ingestion fixed"}},
    ]
    log = logs / "session.v4.jsonl.zstd"
    log.write_bytes(zstandard.ZstdCompressor().compress("\n".join(json.dumps(r) for r in records).encode()))
    state = Cursors(adapter_at(DshAdapter, "dsh", tmp_path))
    result = state.collect()[0]
    assert result.native_session_id == "native"
    assert result.title == "Ingestion fixed" and result.turn_count == 1
    assert len(result.messages) == 3 and result.messages[0].role == "system"
    assert result.messages[-1].content == "Final delivery past the old prefix budget"
    assert result.messages[-1].timestamp_ms == TS + 3
    assert result.meta["cache_error"] and state.collect() == []


def test_mismatched_dsh_header_is_not_an_alias_for_an_unrelated_session(tmp_path):
    logs = tmp_path / "sessions/session-native"; logs.mkdir(parents=True)
    (logs / "session.v4.jsonl.zstd").write_bytes(zstandard.ZstdCompressor().compress(json.dumps({
        "type": "session", "version": 4, "id": "session-unrelated", "createdAt": TS}).encode()))
    state = Cursors(adapter_at(DshAdapter, "dsh", tmp_path))
    with pytest.raises(SourceReadError, match="does not match"):
        state.collect()
    assert state.revisions == {}


def test_bad_dsh_cache_field_types_can_recover_from_a_valid_log(tmp_path):
    caches = tmp_path / "storages/session_projcache/sessions"; caches.mkdir(parents=True)
    (caches / "session-native.json").write_text(json.dumps({"record": {"identity": {}, "rows": {
        "tokenUsage": {"val": {"totals": {"input": {"invalid": 1}}}},
    }}}), encoding="utf-8")
    logs = tmp_path / "sessions/session-native"; logs.mkdir(parents=True)
    records = [{"type": "session", "version": 4, "id": "session-native", "createdAt": TS},
        {"type": "user/message", "seq": 1, "time": TS, "data": {"source": {"kind": "user"}, "content": "Valid evidence"}}]
    (logs / "session.v4.jsonl.zstd").write_bytes(zstandard.ZstdCompressor().compress("\n".join(json.dumps(r) for r in records).encode()))
    result = Cursors(adapter_at(DshAdapter, "dsh", tmp_path)).collect()[0]
    assert result.native_session_id == "native" and result.messages[0].content == "Valid evidence"
    assert result.meta["cache_error"]


def test_transcript_read_failure_never_acknowledges_a_cursor(tmp_path):
    sessions = tmp_path / "sessions"; sessions.mkdir()
    (sessions / "broken.jsonl").write_text('{"type":', encoding="utf-8")
    state = Cursors(adapter_at(CodexAdapter, "codex", tmp_path))
    with pytest.raises(SourceReadError, match="Invalid JSONL"):
        state.collect()
    assert state.values == state.revisions == {}


def test_explicit_blank_dsh_cache_is_valid_empty_but_corrupt_cache_is_retryable(tmp_path):
    caches = tmp_path / "storages/session_projcache/sessions"; caches.mkdir(parents=True)
    cache = caches / "session-blank.json"
    cache.write_text(json.dumps({"version": 5, "record": {"identity": {"createdAt": TS}, "rows": {
        "sessionStats": {"val": {"turns": 0, "steps": 0}},
        "sessionListMetadata": {"val": {"blank": True}},
    }}}), encoding="utf-8")
    state = Cursors(adapter_at(DshAdapter, "dsh", tmp_path))
    assert state.collect() == [] and "session:blank" in state.revisions
    before = dict(state.revisions)
    cache.write_text("{bad", encoding="utf-8")
    with pytest.raises(SourceReadError, match="No usable DSH evidence"):
        state.collect()
    assert state.revisions == before


def test_claude_tool_result_is_evidence_not_a_human_turn(tmp_path):
    projects = tmp_path / "projects"; projects.mkdir()
    records = [
        {"type": "user", "timestamp": TS, "message": {"content": "Fix build"}},
        {"type": "assistant", "timestamp": TS + 1, "message": {"content": [{"type": "tool_use", "id": "call", "name": "Bash", "input": {"command": "test"}}]}},
        {"type": "user", "timestamp": TS + 2, "message": {"content": [{"type": "tool_result", "tool_use_id": "call", "is_error": True, "content": [{"type": "text", "text": "Compiler failure"}]}]}},
    ]
    (projects / "native.jsonl").write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    result = Cursors(adapter_at(ClaudeAdapter, "claude", tmp_path)).collect()[0]
    assert result.turn_count == 1 and result.tool_call_count == 1
    assert result.messages[-1].role == "tool" and result.messages[-1].content == "Compiler failure"
    assert result.messages[-1].is_error and result.friction.tool_error_count == 1


@pytest.mark.parametrize("session_total, expected", [(0, 300), (1000, 1000)])
def test_opencode_sums_all_message_usage_or_uses_session_total_once(tmp_path, session_total, expected):
    writer = sqlite3.connect(tmp_path / "opencode.db")
    writer.execute("CREATE TABLE session(id TEXT, title TEXT, time_created INT, time_updated INT, tokens_input INT)")
    writer.execute("CREATE TABLE message(id TEXT, session_id TEXT, time_created INT, data TEXT)")
    writer.execute("INSERT INTO session VALUES('native','Work',?,?,?)", (TS, TS, session_total))
    for n, usage in enumerate((100, 200)):
        writer.execute("INSERT INTO message VALUES(?, 'native', ?, ?)", (str(n), TS + n,
            json.dumps({"role": "assistant", "tokens": {"input": usage}})))
    writer.commit(); writer.close()
    assert Cursors(adapter_at(OpenCodeAdapter, "opencode", tmp_path)).collect()[0].tokens_used == expected


def test_opencode_tool_and_assistant_completion_keep_their_own_activity_dates(tmp_path):
    from didwhat.service import DidWhatService
    from datetime import datetime

    first = int(datetime.fromisoformat("2026-12-08T10:00:00+00:00").timestamp() * 1000)
    second = first + 86400000
    writer = sqlite3.connect(tmp_path / "opencode.db")
    writer.execute("CREATE TABLE session(id TEXT,title TEXT,time_created INT,time_updated INT)")
    writer.execute("CREATE TABLE message(id TEXT,session_id TEXT,time_created INT,data TEXT)")
    writer.execute("CREATE TABLE part(id TEXT,message_id TEXT,session_id TEXT,time_created INT,data TEXT)")
    writer.execute("INSERT INTO session VALUES('native','Work',?,?)", (first, first))
    writer.execute("INSERT INTO message VALUES('message','native',?,?)", (first,
        json.dumps({"role": "assistant", "time": {"created": first, "completed": second + 2}})))
    for n, part in enumerate([
        {"type": "tool", "tool": "build", "state": {"status": "error", "error": "Failed build",
            "time": {"start": second, "end": second + 1}}},
        {"type": "text", "text": "Completed after midnight"},
    ]):
        writer.execute("INSERT INTO part VALUES(?, 'message','native',?,?)", (str(n), first, json.dumps(part)))
    writer.commit(); writer.close()
    value = Cursors(adapter_at(OpenCodeAdapter, "opencode", tmp_path)).collect()[0]
    assert value.messages[-1].timestamp_ms == second + 2
    assert value.messages[-1].meta["created_at_ms"] == first
    assert value.ended_at_ms == second + 2
    svc = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    svc.store.upsert_session(value, "p", "Project", None)
    assert svc.get_report_evidence(single_date="2026-12-08", timezone="UTC")["total_message_count"] == 0
    group = svc.get_report_evidence(single_date="2026-12-09", timezone="UTC")["projects"][0]
    assert group["tool_call_count"] == 1 and group["friction_events"] == 1
    assert group["dated_message_count"] == 3


def test_protobuf_nested_printable_tag_is_not_reported_as_text():
    nested = protobuf(6, "A" * 32)
    outer = bytes([10, len(nested)]) + nested
    assert extract_protobuf_strings(outer) == ["A" * 32]
    assert extract_protobuf_strings(b"\xff\xff") == []


def test_discovery_aligns_legacy_and_metadata_only_storage(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    roots = {key: tmp_path / key.replace(":", "-") for key in ("codex:default", "opencode", "zcode", "dsh", "pi", "agy", "claude", "orca")}
    (roots["codex:default"]).mkdir(); (roots["codex:default"] / "state_4.sqlite").touch()
    (roots["opencode"] / "storage").mkdir(parents=True)
    (roots["agy"] / "brain").mkdir(parents=True)
    roots["orca"].mkdir(); (roots["orca"] / "orchestration.db").touch()
    cfg = DidWhatConfig(source_overrides={key: str(root) for key, root in roots.items()})
    sources = {s.key: s for s in discover_sources(cfg, home=tmp_path)}
    assert sources["codex:default"].exists
    for key in ("opencode", "agy", "orca"):
        assert not sources[key].exists and sources[key].extra["unsupported_reason"]
