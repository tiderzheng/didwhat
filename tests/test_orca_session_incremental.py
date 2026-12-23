from __future__ import annotations

import json
import sqlite3

from didwhat.adapters.orca import OrcaAdapter
from test_incremental_adapters import Cursors, TS, adapter_at, create_orca, insert_orca_message


def test_one_session_change_skips_other_sessions_and_detects_same_timestamp_edits_and_hiding(tmp_path):
    writer = sqlite3.connect(tmp_path / "agent-session-domain.db")
    create_orca(writer); insert_orca_message(writer, 1, "assistant", "First session delivery")
    writer.execute("INSERT INTO agent_session_records VALUES('orca-2',?)", (json.dumps({
        "createdAt": TS, "updatedAt": TS, "provider": "codex", "conversationName": "Unchanged session"}),))
    writer.execute("INSERT INTO journal_items VALUES('orca-2',1,1,0,'message','assistant',NULL,NULL,NULL,?, ?,NULL)",
        (json.dumps({"body": {"text": "Unchanged delivery"}, "observedAt": TS}), TS))
    writer.commit()
    state = Cursors(adapter_at(OrcaAdapter, "orca", tmp_path))
    try:
        assert len(state.collect()) == 2
        insert_orca_message(writer, 2, "assistant", "New conclusion"); writer.commit()
        changed = state.collect()
        assert len(changed) == 1 and changed[0].native_session_id == "orca-1" and changed[0].messages[-1].content == "New conclusion"
        assert state.adapter.skipped_items == 1
        writer.execute("UPDATE journal_items SET payload_json=? WHERE session_id='orca-1' AND ordinal=2",
            (json.dumps({"body": {"text": "Same-time revision"}, "observedAt": TS}),)); writer.commit()
        assert state.collect()[0].messages[-1].content == "Same-time revision"
        writer.execute("UPDATE journal_items SET payload_json=? WHERE session_id='orca-1' AND ordinal=2",
            (sqlite3.Binary(json.dumps({"body": {"text": "Binary JSON payload"}, "observedAt": TS}).encode()),)); writer.commit()
        assert state.collect()[0].messages[-1].content == "Binary JSON payload"
        writer.execute("UPDATE journal_items SET hidden=1 WHERE session_id='orca-1' AND ordinal=1"); writer.commit()
        assert [m.content for m in state.collect()[0].messages] == ["Binary JSON payload"]
        assert len(list(state.adapter.collect(state.values.get, state.set, full_sync=True))) == 2
    finally:
        writer.close()


def test_orchestration_only_change_reindexes_its_coordinator_not_other_sessions(tmp_path):
    writer = sqlite3.connect(tmp_path / "agent-session-domain.db")
    create_orca(writer); insert_orca_message(writer, 1, "assistant", "Delivery")
    writer.execute("INSERT INTO agent_session_records VALUES('orca-2',?)", (json.dumps({"createdAt": TS,
        "updatedAt": TS, "provider": "pi", "conversationName": "Other session"}),)); writer.commit()
    orch = sqlite3.connect(tmp_path / "orchestration.db")
    orch.execute("CREATE TABLE runs(id TEXT,objective TEXT,coordinator_orca_session_id TEXT)")
    orch.execute("CREATE TABLE tasks(id TEXT,run_id TEXT,task_title TEXT,display_name TEXT,status TEXT)")
    orch.execute("INSERT INTO runs VALUES('run','Work','orca-2')")
    orch.execute("INSERT INTO tasks VALUES('task','run','Review','','running')"); orch.commit()
    state = Cursors(adapter_at(OrcaAdapter, "orca", tmp_path))
    try:
        assert len(state.collect()) == 2
        orch.execute("UPDATE tasks SET status='done'"); orch.commit()
        changed = state.collect()
        assert len(changed) == 1 and changed[0].native_session_id == "orca-2"
        assert changed[0].meta["orchestration_tasks"][0]["status"] == "done"
    finally:
        writer.close(); orch.close()
