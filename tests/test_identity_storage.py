from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from didwhat.adapters.orca import _extract_native_ids_from_handle
from didwhat.config import DidWhatConfig
from didwhat.models import NormalizedMessage, NormalizedSession, ProjectRule
from didwhat.project_resolver import ProjectResolver, normalize_path_str
from didwhat.schema import SCHEMA_SQL, SCHEMA_VERSION
from didwhat.service import DidWhatService
from didwhat.storage import DidWhatStore, make_session_uid


def session(tool="codex", native="native-1", instance="default", text="Detailed delivery evidence"):
    return NormalizedSession(tool, instance, native, 1796778000000, 1796778060000,
        title="Original title", first_user_prompt="Implement the feature", raw_ref=f"/{tool}/{native}.jsonl",
        messages=[NormalizedMessage(1, "user", "Implement the feature", 1796778000000),
                  NormalizedMessage(2, "assistant", text, 1796778060000)], turn_count=1)


def test_filename_identity_never_uses_workspace_uuid():
    workspace = "11111111-1111-1111-1111-111111111111"
    native = "22222222-2222-2222-2222-222222222222"
    ids = _extract_native_ids_from_handle({"nativeId": f"D:/{workspace}/2026-12-09_{native}.jsonl"}, "pi")
    assert f"pi:{native}" in ids
    assert all(workspace not in identity for identity in ids)


def test_source_and_instance_scoping_and_codex_global_uuid(tmp_path: Path):
    store = DidWhatStore(tmp_path / "index.db")
    uuid = "11111111-2222-3333-4444-555555555555"
    for value in [session("pi", uuid), session("claude", uuid), session("codex", "same-long-native-session-value", "a"),
                  session("codex", "same-long-native-session-value", "b"), session("codex", uuid, "a"), session("codex", uuid, "b")]:
        store.upsert_session(value, "p", "Project", None)
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 5


def test_alias_bridge_reconciles_all_rows_and_preserves_exclusion(tmp_path: Path):
    store = DidWhatStore(tmp_path / "index.db")
    a, b = session(native="a"), session(native="b")
    first, _ = store.upsert_session(a, "p", "Project", None)
    second, _ = store.upsert_session(b, "p", "Project", None)
    store.set_session_included(second, False)
    bridge = session("orca", "bridge", text="Short")
    bridge.linked_ids = ["codex:a", "codex:b"]
    canonical, merged = store.upsert_session(bridge, "p", "Project", None)
    assert merged
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
        assert conn.execute("SELECT included_in_report FROM sessions").fetchone()[0] == 0
        assert {r[0] for r in conn.execute("SELECT session_uid FROM session_aliases")} == {canonical}
        assert conn.execute("SELECT count(*) FROM session_provenance").fetchone()[0] == 3
    retired = first if canonical != first else second
    assert store.set_session_included(retired, True)


def test_conflicting_manual_projects_stop_merge_atomically(tmp_path: Path):
    store = DidWhatStore(tmp_path / "index.db")
    a, _ = store.upsert_session(session(native="a"), "a", "A", None)
    b, _ = store.upsert_session(session(native="b"), "b", "B", None)
    store.set_session_project_override(a, "Manual A")
    store.set_session_project_override(b, "Manual B")
    bridge = session("orca", "bridge")
    bridge.linked_ids = ["codex:a", "codex:b"]
    with pytest.raises(ValueError, match="conflicting"):
        store.upsert_session(bridge, "a", "A", None)
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM session_provenance").fetchone()[0] == 2


def test_authoritative_title_and_identity_update_without_losing_rich_transcript(tmp_path: Path):
    svc = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    bridge = session("orca", "orca-id", text="OK")
    bridge.linked_ids = ["codex:native-1"]
    uid, _ = svc.store.upsert_session(bridge, "p", "Project", None)
    native = session(text="Delivered parser, tests, and validated deployment " * 30)
    assert svc.store.upsert_session(native, "p", "Project", None)[0] == uid
    svc.store.upsert_session(bridge, "p", "Project", None)
    native.title = "Renamed native title"
    svc.store.upsert_session(native, "p", "Project", None)
    detail = svc.get_session_detail(uid)
    assert detail["title"] == "Renamed native title"
    assert (detail["primary_source_tool"], detail["native_session_id"], detail["raw_ref"]) == ("codex", "native-1", "/codex/native-1.jsonl")
    assert "validated deployment" in detail["messages"][1]["content"]
    assert len(detail["provenance"]) == 2


def test_distinct_repo_identity_persistent_rename_and_atomic_fts(tmp_path: Path):
    svc = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    resolver = ProjectResolver()
    ids = []
    for index, repo in enumerate(["https://github.com/org-a/api.git", "git@github.com:org-b/api.git"]):
        value = session(native=str(index)); value.git_repo = repo
        key, name, origin = resolver.resolve(None, repo)
        ids.append(svc.store.upsert_session(value, key, name, origin)[0])
    groups = svc.list_projects()["projects"]
    assert len(groups) == 2
    with pytest.raises(ValueError, match="ambiguous"):
        svc.query_sessions(project="api")
    chosen = next(p for p in groups if p["sessions"][0]["uid"] == ids[0])
    svc.rename_project("api", "API Work", chosen["project_id"])
    value = session(native="new"); value.git_repo = "git@github.com:org-a/api.git"
    key, name, origin = resolver.resolve(None, value.git_repo)
    svc.store.upsert_session(value, key, name, origin)
    assert svc.query_sessions(project="API Work")["total"] == 2
    assert svc.query_sessions(search="API Work")["total"] == 2
    svc.set_session_project(ids[1], "Unique Manual Name")
    assert svc.query_sessions(search="Unique Manual Name")["total"] == 1
    svc.set_session_project(ids[1], "   ")
    assert svc.query_sessions(search="Unique Manual Name")["total"] == 0


def test_root_mappings_unc_and_fresh_git_detection(tmp_path: Path):
    for root, path in [("/", "/workspace/demo"), ("D:/", "D:/workspace/demo")]:
        resolver = ProjectResolver([ProjectRule(1, root, "path_prefix", "Mapped")])
        assert resolver.resolve(path)[1] == "Mapped"
    assert normalize_path_str(r"\\?\UNC\server\share\repo") == "//server/share/repo"
    repo = tmp_path / "repo"; repo.mkdir()
    assert ProjectResolver().resolve(str(repo))[0].startswith("path:")
    (repo / ".git").mkdir()
    (repo / ".git/config").write_text('[remote "origin"]\nurl = git@github.com:acme/repo.git\n', encoding="utf-8")
    assert ProjectResolver().resolve(str(repo))[0] == "git:github.com/acme/repo"


def test_v1_migration_preserves_review_state_and_requires_reindex(tmp_path: Path):
    db = tmp_path / "legacy.db"
    uid = make_session_uid("codex", "legacy")
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO meta VALUES ('schema_version','1')")
    values = dict(uid=uid, primary_source_tool="codex", primary_instance="default", native_session_id="legacy",
        sources_json='["codex"]', started_at_ms=1, ended_at_ms=2, primary_date="2026-12-09",
        project_key="old", project_name="Manual", project_override="Manual", title="Old", first_user_prompt="Request",
        summary="", friction_json="{}", meta_json="{}", included_in_report=0, synced_at_ms=1, message_count=501)
    conn.execute(f"INSERT INTO sessions({','.join(values)}) VALUES ({','.join('?' for _ in values)})", list(values.values()))
    conn.execute("INSERT INTO sync_cursors VALUES ('codex:default','item',1,1,1)")
    conn.execute("INSERT INTO daily_snapshots VALUES ('2026-12-09','Manual','daily','saved content','[]',1)")
    conn.commit(); conn.close()
    store = DidWhatStore(db)
    assert db.with_name(db.name + ".pre-v2.bak").is_file()
    with store.connection() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE uid=?", (uid,)).fetchone()
        assert row["included_in_report"] == 0 and row["project_override"] == "Manual"
        assert json.loads(row["meta_json"])["legacy_reindex_required"]
        assert conn.execute("SELECT count(*) FROM sync_cursors").fetchone()[0] == 0
        assert conn.execute("SELECT content_md FROM daily_snapshots").fetchone()[0] == "saved content"
    DidWhatStore(db)
    with store.connection() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(SCHEMA_VERSION)


def legacy_row(db, uid, source, native, instance="default", raw_ref=None):
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO meta VALUES ('schema_version','1')")
    data = dict(uid=uid, primary_source_tool=source, primary_instance=instance, native_session_id=native,
        sources_json='["codex","orca"]', started_at_ms=1, ended_at_ms=2, primary_date="2026-12-09",
        project_key="old", project_name="Project", title="Old", first_user_prompt="Request",
        summary="", friction_json="{}", meta_json="{}", included_in_report=0, synced_at_ms=1, raw_ref=raw_ref)
    conn.execute(f"INSERT INTO sessions({','.join(data)}) VALUES({','.join('?' for _ in data)})", list(data.values()))
    conn.commit(); conn.close()


def test_migrated_orca_first_uid_joins_an_already_reindexed_native_row(tmp_path):
    db = tmp_path / "legacy.db"
    old_uid = make_session_uid("orca", "orca-id")
    legacy_row(db, old_uid, "codex", "orca-id", raw_ref="source.db:agent_session_records:orca-id")
    store = DidWhatStore(db)
    native_uid, _ = store.upsert_session(session(), "p", "Project", None)
    assert native_uid != old_uid
    bridge = session("orca", "orca-id"); bridge.linked_ids = ["codex:native-1"]
    canonical, merged = store.upsert_session(bridge, "p", "Project", None)
    assert canonical == old_uid and merged
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
        assert conn.execute("SELECT included_in_report FROM sessions").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM session_provenance WHERE source_id LIKE 'legacy:%'").fetchone()[0] == 0
    assert store.set_session_included(native_uid, True)


def test_v1_ordinary_ids_do_not_gain_cross_instance_identity(tmp_path):
    db = tmp_path / "legacy.db"
    old_uid = make_session_uid("codex", "ordinary-native-id")
    legacy_row(db, old_uid, "codex", "ordinary-native-id", instance="a")
    store = DidWhatStore(db)
    other_uid, merged = store.upsert_session(session(native="ordinary-native-id", instance="b"), "p", "Project", None)
    assert not merged and other_uid != old_uid
    with store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2


def test_equivalent_dsh_header_id_preserves_old_uid_without_double_counting_evidence(tmp_path):
    db = tmp_path / "legacy.db"
    old_uid = make_session_uid("dsh", "native")
    legacy_row(db, old_uid, "dsh", "native")
    svc = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=db))
    duplicate = session("dsh", "session-native")
    other_uid, _ = svc.store.upsert_session(duplicate, "p", "Project", None)
    current = session("dsh", "native")
    current.meta["equivalent_native_ids"] = ["session-native"]
    current.linked_ids = ["dsh:session-native"]
    canonical, _ = svc.store.upsert_session(current, "p", "Project", None)
    assert canonical == old_uid
    detail = svc.get_session_detail(canonical)
    assert detail["native_session_id"] == "native" and not detail["included_in_report"]
    assert len(detail["provenance"]) == 1
    assert detail["meta"]["legacy_reindex_required"] is False
    assert svc.get_session_detail(other_uid)["uid"] == old_uid


def test_unchanged_rules_and_one_override_do_not_reindex_unrelated_evidence(tmp_path):
    svc = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    resolver = ProjectResolver()
    uids = []
    for native in ("one", "two"):
        value = session(native=native); value.cwd = str(tmp_path / "project")
        key, name, repo = resolver.resolve(value.cwd, title=value.title, first_user_prompt=value.first_user_prompt)
        uids.append(svc.store.upsert_session(value, key, name, repo)[0])
    before = {uid: svc.get_session_detail(uid)["evidence_revision"] for uid in uids}
    assert svc.upsert_project_rule("NeverMatchingKeyword", "keyword", "Other")["recomputed_sessions"] == 0
    assert {uid: svc.get_session_detail(uid)["evidence_revision"] for uid in uids} == before
    svc.set_session_project(uids[0], "Manual")
    svc.set_session_project(uids[0], " ")
    assert svc.get_session_detail(uids[0])["project_override"] is None
    assert svc.get_session_detail(uids[1])["evidence_revision"] == before[uids[1]]
