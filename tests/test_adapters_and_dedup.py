from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import zstandard as zstd

from didwhat.adapters.agy import AgyAdapter, extract_protobuf_strings
from didwhat.adapters.claude import ClaudeAdapter
from didwhat.adapters.codex import CodexAdapter
from didwhat.adapters.dsh import DshAdapter
from didwhat.adapters.opencode import OpenCodeAdapter, ZCodeAdapter
from didwhat.adapters.orca import OrcaAdapter
from didwhat.adapters.pi import PiAdapter
from didwhat.models import SourceDescriptor
from didwhat.project_resolver import ProjectResolver
from didwhat.storage import DidWhatStore


def _noop_get(_: str):
    return None


def _noop_set(_k: str, _m: int, _s: int, _u: int) -> None:
    return None


def _encode_pb_string(field_num: int, text: str) -> bytes:
    raw = text.encode("utf-8")
    tag = (field_num << 3) | 2
    # simple varint for small lengths
    assert len(raw) < 128
    return bytes([tag, len(raw)]) + raw


def test_git_worktree_collapses_into_canonical_project(tmp_path: Path) -> None:
    # Create fake main repo + git worktree pointing via .git file & commondir
    main_repo = tmp_path / "alpha-platform"
    (main_repo / ".git" / "worktrees" / "wt-feat").mkdir(parents=True)
    (main_repo / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = git@github.com:acme/alpha-platform.git\n',
        encoding="utf-8",
    )
    (main_repo / ".git" / "worktrees" / "wt-feat" / "commondir").write_text("../..\n", encoding="utf-8")

    wt_dir = tmp_path / "orca-workspace" / "wt-feat"
    wt_dir.mkdir(parents=True)
    (wt_dir / ".git").write_text(
        f"gitdir: {main_repo / '.git' / 'worktrees' / 'wt-feat'}\n",
        encoding="utf-8",
    )

    resolver = ProjectResolver()
    pk1, pn1, _ = resolver.resolve(str(main_repo))
    pk2, pn2, _ = resolver.resolve(str(wt_dir))

    assert pn1 == "alpha-platform"
    assert pn2 == "alpha-platform"
    assert pk1 == pk2


def test_codex_jsonl_and_zst_and_orca_dedup(tmp_path: Path) -> None:
    codex_root = tmp_path / "codex_home"
    sess_dir = codex_root / "sessions" / "2026" / "12" / "09"
    sess_dir.mkdir(parents=True)

    tid1 = "11111111-2222-3333-4444-555555555555"
    tid2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    now_iso = "2026-12-09T03:00:00.000Z"

    records1 = [
        {"timestamp": now_iso, "type": "session_meta", "payload": {"id": tid1, "cwd": str(tmp_path / "proj-a")}},
        {
            "timestamp": now_iso,
            "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Fix retry loop in worker"}]},
        },
        {
            "timestamp": now_iso,
            "type": "response_item",
            "payload": {"type": "function_call_output", "output": "exit code: 1\nError: connection reset"},
        },
    ]
    (sess_dir / f"rollout-2026-12-09T03-00-00-{tid1}.jsonl").write_text(
        "\n".join(json.dumps(r) for r in records1), encoding="utf-8"
    )

    # Second Codex session compressed with zstd
    records2 = [
        {"timestamp": now_iso, "type": "session_meta", "payload": {"id": tid2, "cwd": str(tmp_path / "proj-a")}},
        {
            "timestamp": now_iso,
            "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Add schema migration test"}]},
        },
    ]
    zst_path = sess_dir / f"rollout-2026-12-09T03-10-00-{tid2}.jsonl.zst"
    zst_path.write_bytes(zstd.ZstdCompressor().compress("\n".join(json.dumps(r) for r in records2).encode("utf-8")))

    # Create Pi session that is also referenced by Orca via nativeId path
    pi_root = tmp_path / "pi_home"
    pi_sess_dir = pi_root / "sessions" / "--proj-a--"
    pi_sess_dir.mkdir(parents=True)
    pi_uuid = "99999999-8888-7777-6666-555555555555"
    pi_file = pi_sess_dir / f"2026-12-09T04-00-00-000Z_{pi_uuid}.jsonl"
    pi_records = [
        {"type": "session", "id": pi_uuid, "timestamp": "2026-12-09T04:00:00.000Z", "cwd": str(tmp_path / "proj-a")},
        {"type": "message", "timestamp": "2026-12-09T04:01:00.000Z", "message": {"role": "user", "content": "Investigate memory leak"}},
        {"type": "message", "timestamp": "2026-12-09T04:02:00.000Z", "message": {"role": "assistant", "content": "Found leak in cache"}},
    ]
    pi_file.write_text("\n".join(json.dumps(r) for r in pi_records), encoding="utf-8")

    # Create Orca DB linking to BOTH tid1 (codex) and pi_file (pi)
    orca_root = tmp_path / "orca_home"
    orca_root.mkdir()
    orca_db = orca_root / "agent-session-domain.db"
    con = sqlite3.connect(orca_db)
    con.execute("CREATE TABLE agent_session_records (session_id TEXT PRIMARY KEY, record_json TEXT)")
    con.execute(
        "CREATE TABLE journal_items (session_id TEXT, ordinal INT, sequence INT, hidden INT, kind TEXT, "
        "message_role TEXT, codex_thread_id TEXT, prompt TEXT, assistant_prose TEXT, payload_json TEXT, "
        "turn_completed_at INT, queue_failed_outcome TEXT)"
    )
    now_ms = int(time.time() * 1000)
    con.execute(
        "INSERT INTO agent_session_records VALUES (?, ?)",
        (
            "orca-s1",
            json.dumps(
                {
                    "sessionId": "orca-s1",
                    "provider": "codex",
                    "conversationName": "Fix worker retry",
                    "createdAt": now_ms,
                    "updatedAt": now_ms,
                    "location": {"workspaceId": f"repo-uuid::{tmp_path / 'proj-a'}", "workspaceKind": "git-worktree"},
                    "providerHandleChain": [{"handle": {"provider": "codex", "threadId": tid1}}],
                }
            ),
        ),
    )
    con.execute(
        "INSERT INTO agent_session_records VALUES (?, ?)",
        (
            "orca-s2",
            json.dumps(
                {
                    "sessionId": "orca-s2",
                    "provider": "pi",
                    "conversationName": "Memory leak investigation",
                    "createdAt": now_ms,
                    "updatedAt": now_ms,
                    "location": {"workspaceId": f"repo-uuid::{tmp_path / 'proj-a'}", "workspaceKind": "git-worktree"},
                    "providerHandleChain": [{"handle": {"agent": "pi", "nativeId": str(pi_file)}}],
                }
            ),
        ),
    )
    con.commit()
    con.close()

    # Ingest all into DidWhatStore and assert exact cross-source dedup
    store = DidWhatStore(tmp_path / "didwhat.db")
    resolver = ProjectResolver()

    codex_desc = SourceDescriptor("codex:default", "codex", "default", "Codex", str(codex_root), True)
    codex_sessions = list(CodexAdapter(codex_desc).collect(_noop_get, _noop_set, full_sync=True))
    assert len(codex_sessions) == 2
    assert any(s.friction.tool_error_count == 1 for s in codex_sessions)

    for s in codex_sessions:
        pk, pn, repo = resolver.resolve(s.cwd, s.git_repo, s.title, s.first_user_prompt)
        store.upsert_session(s, pk, pn, repo)

    pi_desc = SourceDescriptor("pi", "pi", "default", "Pi", str(pi_root), True)
    pi_sessions = list(PiAdapter(pi_desc).collect(_noop_get, _noop_set, full_sync=True))
    assert len(pi_sessions) == 1
    for s in pi_sessions:
        pk, pn, repo = resolver.resolve(s.cwd, s.git_repo, s.title, s.first_user_prompt)
        store.upsert_session(s, pk, pn, repo)

    orca_desc = SourceDescriptor("orca", "orca", "default", "Orca", str(orca_root), True)
    orca_sessions = list(OrcaAdapter(orca_desc).collect(_noop_get, _noop_set, full_sync=True))
    assert len(orca_sessions) == 2

    merged_cnt = 0
    for s in orca_sessions:
        pk, pn, repo = resolver.resolve(s.cwd, s.git_repo, s.title, s.first_user_prompt)
        _, was_merged = store.upsert_session(s, pk, pn, repo)
        if was_merged:
            merged_cnt += 1

    # Both Orca sessions should merge into existing Codex & Pi sessions (total stays 3, not 5!)
    assert merged_cnt == 2
    with store.connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    assert total == 3


def test_opencode_zcode_dsh_claude_agy_adapters(tmp_path: Path) -> None:
    now_ms = 1765248000000

    # 1. OpenCode & zCode SQLite
    oc_root = tmp_path / "opencode"
    oc_root.mkdir()
    con = sqlite3.connect(oc_root / "opencode.db")
    con.execute("CREATE TABLE project (id TEXT, worktree TEXT)")
    con.execute(
        "CREATE TABLE session (id TEXT, project_id TEXT, directory TEXT, title TEXT, "
        "summary_files INT, summary_additions INT, summary_deletions INT, time_created INT, time_updated INT)"
    )
    con.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INT, data TEXT)")
    con.execute("CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INT, data TEXT)")
    con.execute("INSERT INTO session VALUES ('ses_1', 'p1', '/work/demo', 'Build API', 3, 50, 10, ?, ?)", (now_ms, now_ms))
    con.execute("INSERT INTO message VALUES ('m1', 'ses_1', ?, ?)", (now_ms, json.dumps({"role": "user", "modelID": "gpt-5"})))
    con.execute("INSERT INTO part VALUES ('pt1', 'm1', 'ses_1', ?, ?)", (now_ms, json.dumps({"type": "text", "text": "Implement REST endpoints"})))
    con.commit()
    con.close()

    oc_sessions = list(
        OpenCodeAdapter(SourceDescriptor("opencode", "opencode", "default", "OpenCode", str(oc_root), True)).collect(
            _noop_get, _noop_set, full_sync=True
        )
    )
    assert len(oc_sessions) == 1
    assert oc_sessions[0].friction.files_changed == 3

    # 2. zCode with tool_usage friction
    zc_root = tmp_path / "zcode"
    (zc_root / "cli" / "db").mkdir(parents=True)
    con = sqlite3.connect(zc_root / "cli" / "db" / "db.sqlite")
    con.execute("CREATE TABLE session (id TEXT, directory TEXT, title TEXT, time_created INT, time_updated INT)")
    con.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INT, data TEXT)")
    con.execute("CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INT, data TEXT)")
    con.execute("CREATE TABLE tool_usage (session_id TEXT, tool_name TEXT, status TEXT, exit_code INT, retry_count INT, error_message TEXT)")
    con.execute("INSERT INTO session VALUES ('zs_1', '/work/demo', 'Fix build', ?, ?)", (now_ms, now_ms))
    con.execute("INSERT INTO tool_usage VALUES ('zs_1', 'bash', 'error', 1, 2, 'missing libssl')")
    con.commit()
    con.close()

    zc_sessions = list(
        ZCodeAdapter(SourceDescriptor("zcode", "zcode", "default", "zCode", str(zc_root), True)).collect(
            _noop_get, _noop_set, full_sync=True
        )
    )
    assert len(zc_sessions) == 1
    assert zc_sessions[0].friction.tool_error_count == 1
    assert zc_sessions[0].friction.retry_count == 2

    # 3. DSH projcache
    dsh_root = tmp_path / "dsh"
    cache_dir = dsh_root / "storages" / "session_projcache" / "sessions"
    cache_dir.mkdir(parents=True)
    (cache_dir / "session-dsh-1.json").write_text(
        json.dumps(
            {
                "version": 1,
                "record": {
                    "identity": {"createdAt": now_ms, "cwd": "/work/dsh-proj"},
                    "rows": {
                        "title": {"val": "Tune SQL index"},
                        "workingDirectory": {"val": "/work/dsh-proj"},
                        "sessionStats": {"val": {"turns": 2, "steps": 5, "lastTurn": now_ms}},
                        "turnOutline": {"val": {"turns": [{"turn": 1, "prompt": "Analyze slow query", "response": "Added composite index"}]}},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    dsh_sessions = list(
        DshAdapter(SourceDescriptor("dsh", "dsh", "default", "DSH", str(dsh_root), True)).collect(
            _noop_get, _noop_set, full_sync=True
        )
    )
    assert len(dsh_sessions) == 1
    assert dsh_sessions[0].title == "Tune SQL index"

    # 4. Claude Code JSONL
    cc_root = tmp_path / "claude"
    (cc_root / "projects" / "demo").mkdir(parents=True)
    (cc_root / "projects" / "demo" / "cc-1.jsonl").write_text(
        json.dumps(
            {
                "type": "user",
                "sessionId": "cc-1",
                "cwd": "/work/demo",
                "timestamp": "2026-12-09T05:00:00Z",
                "message": {"role": "user", "content": "Refactor auth middleware"},
            }
        ),
        encoding="utf-8",
    )
    cc_sessions = list(
        ClaudeAdapter(SourceDescriptor("claude", "claude", "default", "Claude", str(cc_root), True)).collect(
            _noop_get, _noop_set, full_sync=True
        )
    )
    assert len(cc_sessions) == 1
    assert "Refactor auth middleware" in cc_sessions[0].title

    # 5. Antigravity CLI (agy) protobuf wire decoding
    agy_root = tmp_path / "agy"
    (agy_root / "conversations").mkdir(parents=True)
    adb = agy_root / "conversations" / "agy-uuid-1.db"
    con = sqlite3.connect(adb)
    con.execute(
        "CREATE TABLE steps (idx INT, step_type INT, status INT, error_details BLOB, step_payload BLOB, metadata BLOB)"
    )
    pb_user = _encode_pb_string(1, "Optimize crawl scheduler in /work/crawler")
    pb_err = _encode_pb_string(1, "Timeout waiting for proxy pool")
    con.execute("INSERT INTO steps VALUES (0, 14, 3, ?, ?, NULL)", (pb_err, pb_user))
    con.commit()
    con.close()

    decoded = extract_protobuf_strings(pb_user)
    assert any("Optimize crawl scheduler" in s for s in decoded)
    agy_sessions = list(
        AgyAdapter(SourceDescriptor("agy", "agy", "default", "agy", str(agy_root), True)).collect(
            _noop_get, _noop_set, full_sync=True
        )
    )
    assert len(agy_sessions) == 1
    assert agy_sessions[0].friction.tool_error_count == 1
