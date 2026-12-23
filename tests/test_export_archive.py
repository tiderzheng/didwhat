from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from didwhat.config import DidWhatConfig
from didwhat.export_archive import (
    ARCHIVE_FORMAT_VERSION,
    export_archive,
    get_archive_dir,
    get_archive_info,
)
from didwhat.models import NormalizedMessage, NormalizedSession, SourceDescriptor
from didwhat.storage import DidWhatStore

BASE_MS = int(datetime.fromisoformat("2026-12-08T12:00:00+00:00").timestamp() * 1000)


def make_env(tmp_path: Path) -> tuple[DidWhatStore, DidWhatConfig]:
    db_path = tmp_path / "db.sqlite"
    store = DidWhatStore(db_path)
    config = DidWhatConfig(data_dir=tmp_path, db_path=db_path)
    return store, config


def add_source(store: DidWhatStore, key: str, tool: str, instance: str, path: str,
               display: str | None = None) -> None:
    descriptor = SourceDescriptor(
        key=key,
        tool=tool,
        instance_name=instance,
        display_name=display or key,
        path=path,
        exists=True,
    )
    store.upsert_source_status(descriptor, "ok")


def add_session(
    store: DidWhatStore,
    native: str,
    *,
    project_name: str = "Alpha",
    project_key: str | None = None,
    source_tool: str = "codex",
    instance_name: str = "default",
    messages: list[NormalizedMessage] | None = None,
    title: str | None = None,
    cwd: str = "/workspace/alpha",
    git_repo: str | None = "https://example.invalid/alpha.git",
    git_branch: str | None = "main",
    started_ms: int = BASE_MS,
    ended_ms: int = BASE_MS + 30_000,
    raw_ref: str | None = None,
) -> str:
    if messages is None:
        messages = [
            NormalizedMessage(1, "user", f"Please fix {native}", started_ms),
            NormalizedMessage(2, "assistant", f"Completed {native}", started_ms + 1000),
        ]
    session = NormalizedSession(
        source_tool=source_tool,
        instance_name=instance_name,
        native_session_id=native,
        started_at_ms=started_ms,
        ended_at_ms=ended_ms,
        cwd=cwd,
        git_repo=git_repo,
        git_branch=git_branch,
        title=title or f"Session {native}",
        first_user_prompt=messages[0].content if messages else "",
        raw_ref=raw_ref or f"/raw/{source_tool}/{native}.jsonl",
        messages=messages,
    )
    uid, _ = store.upsert_session(
        session,
        project_key or f"proj:{project_name.casefold()}",
        project_name,
        git_repo,
    )
    return uid


def add_report(
    store: DidWhatStore,
    report_id: str,
    markdown: str,
    *,
    report_type: str = "daily",
    date_from: str = "2026-12-08",
    date_to: str | None = None,
    timezone: str = "UTC",
    revision: int = 1,
    use_content_md: bool = False,
    title: str | None = None,
) -> None:
    payload = {"title": title or f"Report {report_id}"}
    if use_content_md:
        payload["content_md"] = markdown
    else:
        payload["markdown"] = markdown
    with store.batch() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO reports VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report_id,
                report_type,
                date_from,
                date_to or date_from,
                timezone,
                json.dumps(payload, ensure_ascii=False),
                revision,
                BASE_MS,
                BASE_MS,
            ),
        )


def read_manifest(archive_dir: Path) -> dict:
    return json.loads((archive_dir / "manifest.json").read_text(encoding="utf-8"))


def markdown_tree(archive_dir: Path) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for path in sorted(archive_dir.rglob("*.md")):
        rel = path.relative_to(archive_dir).as_posix()
        if rel == "INDEX.md" or rel.startswith("sessions/") or rel.startswith("reports/"):
            result[rel] = path.read_bytes()
    return result


def file_state(directory: Path) -> dict[str, tuple[int, int]]:
    state: dict[str, tuple[int, int]] = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            stat = path.stat()
            state[path.relative_to(directory).as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return state


def test_full_export_creates_index_manifest_sessions_and_reports(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    add_source(store, "codex:default", "codex", "default", "/home/tester/.codex", "Codex (Default)")
    add_source(store, "pi", "pi", "default", "/home/tester/.pi", "Pi")
    uid_a = add_session(store, "codex-native", project_name="Alpha", source_tool="codex")
    uid_b = add_session(
        store,
        "pi-native",
        project_name="Beta",
        source_tool="pi",
        messages=[
            NormalizedMessage(1, "user", "Investigate beta", BASE_MS),
            NormalizedMessage(2, "assistant", "Beta fixed", BASE_MS + 500),
            NormalizedMessage(3, "event", "beta event payload", BASE_MS + 700),
        ],
    )
    add_report(store, "report-0001-full", "# Daily\n\nSaved markdown body.\n")
    add_report(
        store,
        "report-0002-full",
        "# Weekly\n\nSaved content_md body.\n",
        report_type="weekly",
        date_from="2026-12-07",
        date_to="2026-12-13",
        use_content_md=True,
    )

    result = export_archive(store, config, full=True)
    archive_dir = get_archive_dir(config)

    assert result["mode"] == "full"
    assert result["archive_dir"] == str(archive_dir)
    assert result["index_path"] == str(archive_dir / "INDEX.md")
    assert result["manifest_path"] == str(archive_dir / "manifest.json")
    assert result["sessions_total"] == 2
    assert result["sessions_written"] == 2
    assert result["sessions_skipped"] == 0
    assert result["sessions_removed"] == 0
    assert result["reports_total"] == 2
    assert result["reports_written"] == 2
    assert result["reports_skipped"] == 0
    assert result["reports_removed"] == 0
    assert result["index_written"] is True
    assert result["total_bytes"] > 0
    assert result["duration_ms"] >= 0

    assert (archive_dir / "INDEX.md").is_file()
    assert (archive_dir / "manifest.json").is_file()
    manifest = read_manifest(archive_dir)
    assert manifest["format_version"] == ARCHIVE_FORMAT_VERSION == 1
    assert isinstance(manifest["last_export_at_ms"], int)
    assert manifest["sources_included"] == ["codex:default", "pi"]
    assert manifest["sources_excluded"] == []
    assert manifest["selection_signature"] == {
        "source_keys": None,
        "included_only": True,
        "max_tool_output_chars": 2000,
    }
    assert set(manifest["sessions"]) == {uid_a, uid_b}
    assert len(manifest["reports"]) == 2

    for uid, entry in manifest["sessions"].items():
        assert set(entry) == {
            "export_key", "content_hash", "rel_path",
            "project_id", "project_name", "primary_date", "sources",
        }
        path = archive_dir / entry["rel_path"]
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["content_hash"]
        text = path.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert f"uid: {uid}" in text
        assert "project:" in text
        assert "project_id:" in text
        assert "sources:" in text
        assert "dates:" in text
        assert "model:" in text
        assert "cwd:" in text
        assert "git_repo:" in text
        assert "git_branch:" in text
        assert "raw_ref:" in text
        assert f"restore_cmd: didwhat show {uid}" in text

    alpha_text = (archive_dir / manifest["sessions"][uid_a]["rel_path"]).read_text(encoding="utf-8")
    assert "Please fix codex-native" in alpha_text
    assert "Completed codex-native" in alpha_text
    assert "# Session codex-native" in alpha_text

    beta_text = (archive_dir / manifest["sessions"][uid_b]["rel_path"]).read_text(encoding="utf-8")
    assert "Beta fixed" in beta_text
    assert "beta event payload" in beta_text

    for report_id, entry in manifest["reports"].items():
        assert set(entry) == {"export_key", "content_hash", "rel_path", "revision"}
        path = archive_dir / entry["rel_path"]
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["content_hash"]
        text = path.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert f"report_id: {report_id}" in text
        assert "revision:" in text
    daily_path = archive_dir / manifest["reports"]["report-0001-full"]["rel_path"]
    weekly_path = archive_dir / manifest["reports"]["report-0002-full"]["rel_path"]
    assert "Saved markdown body." in daily_path.read_text(encoding="utf-8")
    assert "Saved content_md body." in weekly_path.read_text(encoding="utf-8")
    assert "2026-12-07_2026-12-13_weekly_report-0.md" in weekly_path.as_posix()

    index_text = (archive_dir / "INDEX.md").read_text(encoding="utf-8")
    assert "# DidWhat Archive" in index_text
    assert "Format version: 1" in index_text
    assert "## Projects" in index_text
    assert "## Dates" in index_text
    assert "## Reports" in index_text
    assert "Included Harnesses" in index_text
    assert "Excluded Harnesses" in index_text
    assert "/home/tester/.codex" in index_text
    assert "/home/tester/.pi" in index_text
    assert f"]({manifest['sessions'][uid_a]['rel_path']})" in index_text
    assert f"]({manifest['reports']['report-0001-full']['rel_path']})" in index_text
    all_rel_paths = [
        entry["rel_path"]
        for section in ("sessions", "reports")
        for entry in manifest[section].values()
    ]
    assert all("\\" not in rel_path for rel_path in all_rel_paths)


def test_repeated_incremental_export_writes_zero_files(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    add_source(store, "codex:default", "codex", "default", "/src/codex")
    uid = add_session(store, "stable-session")
    add_report(store, "stable-report", "# Stable\n\nBody.\n")

    first = export_archive(store, config)
    assert first["mode"] == "incremental"
    assert first["sessions_written"] == 1
    assert first["reports_written"] == 1
    assert first["index_written"] is True
    archive_dir = get_archive_dir(config)
    before = file_state(archive_dir)

    second = export_archive(store, config)
    assert second["sessions_total"] == 1
    assert second["sessions_written"] == 0
    assert second["sessions_skipped"] == 1
    assert second["sessions_removed"] == 0
    assert second["reports_total"] == 1
    assert second["reports_written"] == 0
    assert second["reports_skipped"] == 1
    assert second["reports_removed"] == 0
    assert second["index_written"] is False
    assert file_state(archive_dir) == before
    assert uid in read_manifest(archive_dir)["sessions"]


def test_updating_one_session_writes_only_that_session_and_index(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    uid_a = add_session(store, "session-a", title="Title A")
    uid_b = add_session(store, "session-b", title="Title B")
    add_report(store, "report-a", "# Report\n\nOriginal.\n")
    export_archive(store, config)
    archive_dir = get_archive_dir(config)
    manifest_before = read_manifest(archive_dir)
    path_a = archive_dir / manifest_before["sessions"][uid_a]["rel_path"]
    path_b = archive_dir / manifest_before["sessions"][uid_b]["rel_path"]
    index_path = archive_dir / "INDEX.md"
    before_a = path_a.read_bytes()
    before_b = path_b.read_bytes()
    before_b_stat = path_b.stat()
    before_report = (archive_dir / manifest_before["reports"]["report-a"]["rel_path"]).read_bytes()

    add_session(
        store,
        "session-a",
        title="Title A Updated",
        messages=[
            NormalizedMessage(1, "user", "Please fix session-a", BASE_MS),
            NormalizedMessage(2, "assistant", "Updated answer for session-a", BASE_MS + 2000),
        ],
    )
    result = export_archive(store, config)
    manifest_after = read_manifest(archive_dir)

    assert result["sessions_total"] == 2
    assert result["sessions_written"] == 1
    assert result["sessions_skipped"] == 1
    assert result["sessions_removed"] == 0
    assert result["reports_written"] == 0
    assert result["reports_skipped"] == 1
    assert result["index_written"] is True
    assert path_a.read_bytes() != before_a
    assert path_a.read_bytes() == (archive_dir / manifest_after["sessions"][uid_a]["rel_path"]).read_bytes()
    assert "Updated answer for session-a" in path_a.read_text(encoding="utf-8")
    assert path_b.read_bytes() == before_b
    assert path_b.stat().st_mtime_ns == before_b_stat.st_mtime_ns
    assert (archive_dir / manifest_after["reports"]["report-a"]["rel_path"]).read_bytes() == before_report
    assert "Title A Updated" in index_path.read_text(encoding="utf-8")


def test_project_rename_and_primary_date_change_move_files_without_orphans(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    uid = add_session(store, "movable", project_name="Old Project")
    export_archive(store, config)
    archive_dir = get_archive_dir(config)
    old_path = archive_dir / read_manifest(archive_dir)["sessions"][uid]["rel_path"]
    old_dir = old_path.parent
    assert old_path.is_file()
    assert "Old-Project" in old_path.as_posix()

    assert store.rename_project("Old Project", "New Project") == 1
    renamed = export_archive(store, config)
    assert renamed["sessions_written"] == 1
    assert renamed["sessions_removed"] >= 1
    assert renamed["index_written"] is True
    manifest_after_rename = read_manifest(archive_dir)
    new_path = archive_dir / manifest_after_rename["sessions"][uid]["rel_path"]
    assert new_path.is_file()
    assert "New-Project" in new_path.as_posix()
    assert not old_path.exists()
    assert not old_dir.exists()
    assert "Old-Project" not in markdown_tree(archive_dir).keys().__str__()
    index_text = (archive_dir / "INDEX.md").read_text(encoding="utf-8")
    assert "New Project" in index_text
    assert "Old Project" not in index_text

    with store.batch() as conn:
        conn.execute("UPDATE sessions SET primary_date=? WHERE uid=?", ("2030-05-06", uid))
        conn.execute("INSERT OR IGNORE INTO session_dates VALUES (?, ?)", (uid, "2030-05-06"))
    moved_date = export_archive(store, config)
    assert moved_date["sessions_written"] == 1
    assert moved_date["sessions_removed"] >= 1
    manifest_after_date = read_manifest(archive_dir)
    dated_path = archive_dir / manifest_after_date["sessions"][uid]["rel_path"]
    assert dated_path.is_file()
    assert dated_path.name.startswith("2030-05-06_")
    assert not new_path.exists()
    tree = markdown_tree(archive_dir)
    session_files = [rel for rel in tree if rel.startswith("sessions/")]
    assert len(session_files) == 1
    assert tree[session_files[0]] == dated_path.read_bytes()
    assert "2030-05-06" in (archive_dir / "INDEX.md").read_text(encoding="utf-8")


def test_source_filter_and_included_only_remove_docs_from_archive(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    add_source(store, "codex:default", "codex", "default", "/src/codex")
    add_source(store, "pi", "pi", "default", "/src/pi")
    codex_uid = add_session(store, "codex-session", source_tool="codex", project_name="Alpha")
    pi_uid = add_session(store, "pi-session", source_tool="pi", project_name="Beta")
    excluded_uid = add_session(store, "excluded-session", source_tool="codex", project_name="Gamma")
    assert store.set_session_included(excluded_uid, False)
    archive_dir = get_archive_dir(config)

    only_codex = export_archive(store, config, source_keys=["codex"], included_only=True)
    assert only_codex["sessions_total"] == 1
    manifest = read_manifest(archive_dir)
    assert set(manifest["sessions"]) == {codex_uid}
    assert "codex:default" in manifest["sources_included"]
    assert "pi" in manifest["sources_excluded"]
    assert manifest["selection_signature"] == {
        "source_keys": ["codex"],
        "included_only": True,
        "max_tool_output_chars": 2000,
    }
    assert not any(pi_uid in key for key in manifest["sessions"])
    assert not any(excluded_uid in key for key in manifest["sessions"])

    everything = export_archive(store, config, included_only=False)
    assert everything["sessions_total"] == 3
    assert everything["sessions_written"] == 2
    assert everything["sessions_skipped"] == 1
    manifest_all = read_manifest(archive_dir)
    assert set(manifest_all["sessions"]) == {codex_uid, pi_uid, excluded_uid}
    assert manifest_all["sources_excluded"] == []
    assert manifest_all["selection_signature"]["source_keys"] is None
    assert manifest_all["selection_signature"]["included_only"] is False
    pi_path = archive_dir / manifest_all["sessions"][pi_uid]["rel_path"]
    excluded_path = archive_dir / manifest_all["sessions"][excluded_uid]["rel_path"]
    assert pi_path.is_file() and excluded_path.is_file()

    included_only = export_archive(store, config, included_only=True)
    assert included_only["sessions_total"] == 2
    assert included_only["sessions_removed"] == 1
    assert included_only["sessions_written"] == 0
    assert included_only["sessions_skipped"] == 2
    assert included_only["index_written"] is True
    manifest_final = read_manifest(archive_dir)
    assert set(manifest_final["sessions"]) == {codex_uid, pi_uid}
    assert not excluded_path.exists()
    assert manifest_final["selection_signature"]["included_only"] is True
    assert pi_path.is_file()

    only_pi = export_archive(store, config, source_keys=["pi"], included_only=True)
    assert only_pi["sessions_total"] == 1
    assert only_pi["sessions_removed"] == 1
    assert only_pi["sessions_written"] == 0
    assert only_pi["sessions_skipped"] == 1
    assert only_pi["index_written"] is True
    manifest_pi = read_manifest(archive_dir)
    assert set(manifest_pi["sessions"]) == {pi_uid}
    assert "pi" in manifest_pi["sources_included"]
    assert "codex:default" in manifest_pi["sources_excluded"]
    assert pi_path.is_file()
    assert not excluded_path.exists()
    assert not (archive_dir / manifest_all["sessions"][codex_uid]["rel_path"]).exists()
    index_text = (archive_dir / "INDEX.md").read_text(encoding="utf-8")
    assert "Gamma" not in index_text
    assert "Alpha" not in index_text
    assert "Beta" in index_text


def test_init_plus_incremental_mutations_is_byte_identical_to_fresh_full_export(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    add_source(store, "codex:default", "codex", "default", "/src/codex")
    add_source(store, "pi", "pi", "default", "/src/pi")
    first_uid = add_session(store, "first", project_name="Alpha", title="First session")
    second_uid = add_session(store, "second", project_name="Beta", source_tool="pi", title="Second session")
    temp_uid = add_session(store, "temporary", project_name="Temp", title="Temp session")
    add_report(store, "report-1", "# Daily\n\nInitial body.\n", title="Daily One")

    incremental_dir = tmp_path / "incremental"
    full_dir = tmp_path / "full"
    export_archive(store, config, output_dir=incremental_dir)

    add_session(
        store,
        "first",
        project_name="Alpha",
        title="First session updated",
        messages=[
            NormalizedMessage(1, "user", "Updated request", BASE_MS + 1000),
            NormalizedMessage(2, "assistant", "Updated answer", BASE_MS + 2000),
        ],
    )
    add_session(store, "third", project_name="Beta", source_tool="pi", title="Third session")
    assert store.rename_project("Alpha", "Alpha Renamed") == 1
    with store.batch() as conn:
        conn.execute("UPDATE sessions SET primary_date=? WHERE uid=?", ("2030-01-02", second_uid))
        conn.execute("INSERT OR IGNORE INTO session_dates VALUES (?, ?)", (second_uid, "2030-01-02"))
        conn.execute("DELETE FROM sessions WHERE uid=?", (temp_uid,))
    add_report(store, "report-2", "# Weekly\n\nSecond body.\n", report_type="weekly",
               date_from="2026-12-07", date_to="2026-12-13", title="Weekly Two")
    with store.batch() as conn:
        payload = json.dumps({"title": "Daily One", "markdown": "# Daily\n\nRevised body.\n"})
        conn.execute(
            "UPDATE reports SET payload_json=?, revision=revision+1, updated_at_ms=? WHERE report_id=?",
            (payload, BASE_MS + 1000, "report-1"),
        )

    mid = export_archive(store, config, output_dir=incremental_dir, source_keys=["codex"])
    assert mid["sessions_total"] >= 1
    final_incremental = export_archive(store, config, output_dir=incremental_dir)
    final_full = export_archive(store, config, output_dir=full_dir, full=True)

    assert final_incremental["sessions_total"] == 3
    assert final_incremental["reports_total"] == 2
    assert final_full["mode"] == "full"
    assert final_incremental["archive_dir"] != final_full["archive_dir"]

    incremental_tree = markdown_tree(incremental_dir)
    full_tree = markdown_tree(full_dir)
    assert set(incremental_tree) == set(full_tree)
    assert "INDEX.md" in incremental_tree
    assert any(rel.startswith("sessions/") for rel in full_tree)
    assert any(rel.startswith("reports/") for rel in full_tree)
    for rel in sorted(full_tree):
        assert incremental_tree[rel] == full_tree[rel], f"Markdown differs at {rel}"

    inc_manifest = read_manifest(incremental_dir)
    full_manifest = read_manifest(full_dir)
    for key in ("format_version", "selection_signature", "sources_included",
                "sources_excluded", "sessions", "reports"):
        assert inc_manifest[key] == full_manifest[key]
    assert first_uid in inc_manifest["sessions"]
    assert second_uid in inc_manifest["sessions"]


def test_huge_tool_result_is_folded_with_pointer_to_show(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    huge_output = "Z" * 100_000
    uid = add_session(
        store,
        "huge-tool",
        project_name="Tools",
        messages=[
            NormalizedMessage(1, "user", "Run the huge command", BASE_MS),
            NormalizedMessage(2, "tool", huge_output, BASE_MS + 100, tool_name="shell",
                              meta={"event": "tool_result"}),
            NormalizedMessage(3, "assistant", "Command finished", BASE_MS + 200),
        ],
    )
    result = export_archive(store, config, max_tool_output_chars=2000)
    archive_dir = get_archive_dir(config)
    manifest = read_manifest(archive_dir)
    path = archive_dir / manifest["sessions"][uid]["rel_path"]
    text = path.read_text(encoding="utf-8")

    assert result["sessions_written"] == 1
    assert "Z" * 2001 not in text
    assert "Z" * 2000 in text
    assert "100000" in text
    assert f"didwhat show {uid}" in text
    assert "truncated" in text.lower()
    assert "### Tool: shell · status: ok" in text
    assert path.stat().st_size < 20_000
    start = text.index("```text\n") + len("```text\n")
    end = text.index("\n```", start)
    assert len(text[start:end]) <= 2000
    assert len(text[start:end]) == 2000

    smaller = export_archive(store, config, max_tool_output_chars=500)
    assert smaller["sessions_written"] == 1
    updated_text = path.read_text(encoding="utf-8")
    assert "Z" * 501 not in updated_text
    assert "Z" * 500 in updated_text
    assert "100000" in updated_text
    assert f"didwhat show {uid}" in updated_text


def test_windows_reserved_and_illegal_project_names_sanitize_cleanly(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    reserved_names = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    nasty = "a<b>c:d/e\\f|g?h*i.. "
    uids = {
        "CON": add_session(store, "reserved-con", project_name="CON"),
        "NUL": add_session(store, "reserved-nul", project_name="NUL"),
        "COM1": add_session(store, "reserved-com1", project_name="COM1"),
        "LPT9": add_session(store, "reserved-lpt9", project_name="LPT9"),
        "nasty": add_session(store, "nasty-chars", project_name=nasty),
        "lower": add_session(store, "reserved-lower", project_name="con",
                             project_key="proj:lower-con"),
    }
    export_archive(store, config, full=True)
    archive_dir = get_archive_dir(config)
    manifest = read_manifest(archive_dir)
    paths = {key: manifest["sessions"][uid]["rel_path"] for key, uid in uids.items()}
    assert len(set(paths.values())) == len(paths)

    forbidden = set('<>:"\\|?*')
    for rel_path in paths.values():
        parts = rel_path.split("/")
        assert parts[0] == "sessions"
        for part in parts:
            assert part and part not in {".", ".."}
            assert not any(char in forbidden or ord(char) < 32 for char in part)
            assert part == part.rstrip(" .")
            stem = part.split(".", 1)[0]
            assert stem.upper() not in reserved_names
        assert rel_path.endswith(".md")

    assert paths["CON"].split("/")[1].startswith("_CON-")
    assert paths["NUL"].split("/")[1].startswith("_NUL-")
    assert paths["COM1"].split("/")[1].startswith("_COM1-")
    assert paths["LPT9"].split("/")[1].startswith("_LPT9-")
    assert paths["lower"].split("/")[1].startswith("_con-")
    assert paths["nasty"].split("/")[1].startswith("a-b-c-d-e-f-g-h-i-")
    for rel_path in paths.values():
        assert (archive_dir / rel_path).is_file()


def test_explicit_empty_source_keys_raises_value_error(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    with pytest.raises(ValueError, match="must not be empty"):
        export_archive(store, config, source_keys=[])
    with pytest.raises(ValueError, match="must not be empty"):
        export_archive(store, config, source_keys=["", "   ", "\t\n"])
    assert not get_archive_dir(config).exists()


def test_get_archive_info_is_read_only_and_reports_state(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    archive_dir = tmp_path / "archive"
    assert ARCHIVE_FORMAT_VERSION == 1
    assert get_archive_dir(config) == archive_dir
    assert get_archive_dir(config, "") == archive_dir
    assert get_archive_dir(config, "   ") == archive_dir
    custom = tmp_path / "custom-archive"
    config.archive_dir = custom
    assert get_archive_dir(config) == custom
    assert get_archive_dir(config, tmp_path / "explicit") == tmp_path / "explicit"
    assert get_archive_dir(config, "") == custom
    del config.archive_dir
    assert get_archive_dir(config) == archive_dir

    before = get_archive_info(config)
    assert set(before) == {
        "archive_dir", "exists", "manifest_present", "last_export_at_ms",
        "session_count", "report_count", "total_bytes", "index_path",
        "manifest_path", "sources_included", "sources_excluded",
    }
    assert before == {
        "archive_dir": str(archive_dir),
        "exists": False,
        "manifest_present": False,
        "last_export_at_ms": None,
        "session_count": 0,
        "report_count": 0,
        "total_bytes": 0,
        "index_path": str(archive_dir / "INDEX.md"),
        "manifest_path": str(archive_dir / "manifest.json"),
        "sources_included": [],
        "sources_excluded": [],
    }
    assert not archive_dir.exists()

    add_source(store, "codex:default", "codex", "default", "/src/codex")
    add_session(store, "info-session")
    add_report(store, "info-report", "# Info\n\nBody.\n")
    exported = export_archive(store, config)

    after = get_archive_info(config)
    manifest = read_manifest(archive_dir)
    assert after["archive_dir"] == str(archive_dir)
    assert after["exists"] is True
    assert after["manifest_present"] is True
    assert after["last_export_at_ms"] == manifest["last_export_at_ms"] == exported_last(archive_dir)
    assert after["session_count"] == 1 == len(manifest["sessions"])
    assert after["report_count"] == 1 == len(manifest["reports"])
    expected_bytes = sum(
        path.stat().st_size for path in archive_dir.rglob("*") if path.is_file()
    )
    assert after["total_bytes"] == expected_bytes > 0
    assert after["index_path"] == str(archive_dir / "INDEX.md")
    assert after["manifest_path"] == str(archive_dir / "manifest.json")
    assert Path(after["index_path"]).is_file()
    assert Path(after["manifest_path"]).is_file()
    assert after["sources_included"] == manifest["sources_included"] == ["codex:default"]
    assert after["sources_excluded"] == manifest["sources_excluded"] == []

    state_before = file_state(archive_dir)
    again = get_archive_info(config)
    assert again == after
    assert file_state(archive_dir) == state_before

    (archive_dir / "manifest.json").write_text("{corrupt", encoding="utf-8")
    corrupt_state = file_state(archive_dir)
    corrupt = get_archive_info(config)
    assert corrupt["exists"] is True
    assert corrupt["manifest_present"] is False
    assert corrupt["last_export_at_ms"] is None
    assert corrupt["session_count"] == 0
    assert corrupt["report_count"] == 0
    assert corrupt["total_bytes"] == sum(
        path.stat().st_size for path in archive_dir.rglob("*") if path.is_file()
    )
    assert corrupt["sources_included"] == []
    assert corrupt["sources_excluded"] == []
    assert file_state(archive_dir) == corrupt_state


def exported_last(archive_dir: Path) -> int:
    return read_manifest(archive_dir)["last_export_at_ms"]


def test_schema_v7_transcript_source_id_column_is_preferred(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    uid = add_session(
        store,
        "v7-session",
        project_name="V7",
        messages=[
            NormalizedMessage(1, "user", "Meta transcript message", BASE_MS),
            NormalizedMessage(2, "assistant", "Meta transcript answer", BASE_MS + 10),
        ],
    )
    with store.batch() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "transcript_source_id" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN transcript_source_id TEXT")
        source_id = json.dumps(["codex", "default", "v7-alt"], separators=(",", ":"))
        conn.execute(
            "INSERT INTO session_provenance VALUES (?, ?, ?, ?, ?, ?)",
            (source_id, uid, "codex", "default", "v7-alt",
             json.dumps({"source_tool": "codex", "instance_name": "default",
                         "native_session_id": "v7-alt"})),
        )
        conn.executemany(
            "INSERT INTO source_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (source_id, 1, "user", "V7 COLUMN MESSAGE", BASE_MS, None, 0, "{}"),
                (source_id, 2, "assistant", "V7 COLUMN ANSWER", BASE_MS + 10, None, 0, "{}"),
            ],
        )
        conn.execute("UPDATE sessions SET transcript_source_id=? WHERE uid=?", (source_id, uid))
    add_report(store, "v7-report", "# V7 Report\n\ncontent_md fallback body.\n", use_content_md=True)

    result = export_archive(store, config)
    assert result["sessions_written"] == 1
    archive_dir = get_archive_dir(config)
    manifest = read_manifest(archive_dir)
    session_text = (archive_dir / manifest["sessions"][uid]["rel_path"]).read_text(encoding="utf-8")
    assert "V7 COLUMN MESSAGE" in session_text
    assert "V7 COLUMN ANSWER" in session_text
    assert "Meta transcript message" not in session_text
    report_text = (archive_dir / manifest["reports"]["v7-report"]["rel_path"]).read_text(encoding="utf-8")
    assert "content_md fallback body." in report_text

    with store.batch() as conn:
        conn.execute("UPDATE sessions SET transcript_source_id=NULL WHERE uid=?", (uid,))
    fallback = export_archive(store, config)
    assert fallback["sessions_written"] == 1
    fallback_text = (archive_dir / manifest["sessions"][uid]["rel_path"]).read_text(encoding="utf-8")
    assert "Meta transcript message" in fallback_text
    assert "V7 COLUMN MESSAGE" not in fallback_text


def test_full_export_removes_orphan_markdown_and_prunes_empty_dirs(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    add_session(store, "kept-session")
    add_report(store, "kept-report", "# Kept\n\nBody.\n")
    export_archive(store, config)
    archive_dir = get_archive_dir(config)
    session_orphan = archive_dir / "sessions" / "ghost-dir" / "orphan.md"
    report_orphan = archive_dir / "reports" / "ghost-dir" / "orphan.md"
    kept_note = archive_dir / "sessions" / "ghost-dir" / "keep.txt"
    session_orphan.parent.mkdir(parents=True, exist_ok=True)
    session_orphan.write_bytes(b"---\r\nuid: ghost-session\r\n---\r\n\r\n# Ghost\r\n")
    report_orphan.parent.mkdir(parents=True, exist_ok=True)
    report_orphan.write_bytes(b"---\nreport_id: ghost-report\n---\n\n# Ghost\n")
    kept_note.write_text("orphan", encoding="utf-8")

    result = export_archive(store, config, full=True)
    assert result["mode"] == "full"
    assert result["sessions_written"] == 1
    assert result["reports_written"] == 1
    assert result["sessions_removed"] == 1
    assert result["reports_removed"] == 1
    assert not session_orphan.exists()
    assert not report_orphan.exists()
    assert kept_note.is_file()
    assert session_orphan.parent.exists()
    assert not report_orphan.parent.exists()
    manifest = read_manifest(archive_dir)
    assert all((archive_dir / entry["rel_path"]).is_file() for entry in manifest["sessions"].values())
    assert all((archive_dir / entry["rel_path"]).is_file() for entry in manifest["reports"].values())


def test_archive_output_path_must_be_directory(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    add_session(store, "path-check")
    not_a_dir = tmp_path / "archive-file"
    not_a_dir.write_text("not a directory", encoding="utf-8")

    info = get_archive_info(config, output_dir=not_a_dir)
    assert info["exists"] is False
    assert info["manifest_present"] is False
    assert info["total_bytes"] == 0

    with pytest.raises(ValueError, match="Archive path is not a directory"):
        export_archive(store, config, output_dir=not_a_dir)
    assert not_a_dir.read_text(encoding="utf-8") == "not a directory"

    for name in ("sessions", "reports"):
        archive_dir = tmp_path / f"archive-{name}-file"
        archive_dir.mkdir()
        (archive_dir / name).write_text("not a directory", encoding="utf-8")
        with pytest.raises(ValueError, match=f"Archive {name} path is not a directory"):
            export_archive(store, config, output_dir=archive_dir)


@pytest.mark.parametrize("manifest_state", ["missing", "invalid"])
def test_full_export_preserves_user_markdown_without_valid_manifest(
    tmp_path: Path, manifest_state: str,
) -> None:
    store, config = make_env(tmp_path)
    add_session(store, "session-for-manifest")
    add_report(store, "report-for-manifest", "# Report\n\nBody.\n")
    archive_dir = get_archive_dir(config)
    session_note = archive_dir / "sessions" / "user" / "notes.md"
    report_note = archive_dir / "reports" / "user" / "notes.md"
    session_like = archive_dir / "sessions" / "user" / "didwhat-looking.md"
    for path in (session_note, report_note, session_like):
        path.parent.mkdir(parents=True, exist_ok=True)
    session_note.write_text("# My session notes\n", encoding="utf-8")
    report_note.write_text("# My report notes\n", encoding="utf-8")
    session_like.write_text("---\nuid: unmanifested\n---\n\nBody\n", encoding="utf-8")
    if manifest_state == "invalid":
        (archive_dir / "manifest.json").write_text("{broken", encoding="utf-8")

    export_archive(store, config, full=True)

    assert session_note.read_text(encoding="utf-8") == "# My session notes\n"
    assert report_note.read_text(encoding="utf-8") == "# My report notes\n"
    assert session_like.read_text(encoding="utf-8") == "---\nuid: unmanifested\n---\n\nBody\n"
    assert (archive_dir / "manifest.json").is_file()


def test_full_export_preserves_user_markdown_when_manifest_is_valid(tmp_path: Path) -> None:
    store, config = make_env(tmp_path)
    add_session(store, "kept-session")
    add_report(store, "kept-report", "# Kept\n\nBody.\n")
    export_archive(store, config)
    archive_dir = get_archive_dir(config)
    user_session_note = archive_dir / "sessions" / "user" / "notes.md"
    user_report_note = archive_dir / "reports" / "user" / "notes.md"
    user_session_note.parent.mkdir(parents=True, exist_ok=True)
    user_report_note.parent.mkdir(parents=True, exist_ok=True)
    user_session_note.write_text("# User session file\n", encoding="utf-8")
    user_report_note.write_bytes(b"# User report file\r\n")

    result = export_archive(store, config, full=True)

    assert result["sessions_removed"] == 0
    assert result["reports_removed"] == 0
    assert user_session_note.read_text(encoding="utf-8") == "# User session file\n"
    assert user_report_note.read_bytes() == b"# User report file\r\n"


def test_failed_unlink_of_stale_file_raises_and_preserves_manifest_entry(
    tmp_path: Path, monkeypatch,
) -> None:
    store, config = make_env(tmp_path)
    uid = add_session(store, "stale-session")
    export_archive(store, config)
    archive_dir = get_archive_dir(config)
    manifest_before = read_manifest(archive_dir)
    target = archive_dir / manifest_before["sessions"][uid]["rel_path"]
    assert target.is_file()

    with store.batch() as conn:
        conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))

    original_unlink = Path.unlink

    def failing_unlink(self: Path, *args, **kwargs):
        if self.resolve() == target.resolve():
            raise PermissionError("denied")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    with pytest.raises(OSError, match="Failed to remove stale archive file"):
        export_archive(store, config)

    assert target.is_file()
    manifest_after = read_manifest(archive_dir)
    assert uid in manifest_after["sessions"]
