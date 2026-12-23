from __future__ import annotations

import json
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.config import DidWhatConfig
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.service import DidWhatService

TS = int(datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc).timestamp() * 1000)


def _setup(tmp_path: Path, monkeypatch) -> tuple[DidWhatService, Path]:
    home = tmp_path / "didwhat-home"
    home.mkdir()
    claude_dir = tmp_path / "claude-home"
    (claude_dir / "projects").mkdir(parents=True)
    kimi_dir = tmp_path / "kimi-home"
    kimi_dir.mkdir()
    config_text = (
        "[sources.overrides]\n"
        f"claude = {json.dumps(str(claude_dir))}\n"
        f"kimi = {json.dumps(str(kimi_dir))}\n"
    )
    (home / "config.toml").write_text(config_text, encoding="utf-8")
    monkeypatch.setenv("DIDWHAT_HOME", str(home))
    monkeypatch.delenv("DIDWHAT_DB", raising=False)
    cfg = DidWhatConfig.load()
    return DidWhatService(cfg), home


def _seed_session(
    service: DidWhatService,
    *,
    native: str = "native-1",
    title: str = "Alpha task",
    text: str = "first content",
) -> str:
    session = NormalizedSession(
        "claude",
        "default",
        native,
        TS,
        TS + 5,
        title=title,
        turn_count=1,
        messages=[
            NormalizedMessage(1, "user", "Question about uniqueterm", TS),
            NormalizedMessage(2, "assistant", text, TS + 1),
            NormalizedMessage(3, "tool", "ok", TS + 2, tool_name="shell", meta={"event": "tool_result"}),
        ],
        friction=FrictionSignals(),
    )
    return service.store.upsert_session(session, "project-key", "Alpha Project", None)[0]


def _rest_client(service: DidWhatService) -> TestClient:
    return TestClient(create_app(service), base_url="http://127.0.0.1:3890")


def _run_cli(capsys, argv: list[str]) -> tuple[int, str, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _mcp_raw(server: DidWhatMCPServer, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    response = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert response is not None and "result" in response, response
    return response["result"]


def _mcp_call(server: DidWhatMCPServer, name: str, arguments: dict[str, Any] | None = None) -> Any:
    result = _mcp_raw(server, name, arguments)
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def _toggle(entry: str, service: DidWhatService, capsys, key: str, enabled: bool) -> dict[str, Any]:
    if entry == "service":
        return service.set_source_enabled(key, enabled)
    if entry == "rest":
        response = _rest_client(service).patch(f"/api/sources/{key}", json={"enabled": enabled})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True
        return body["source"]
    if entry == "cli":
        action = "enable" if enabled else "disable"
        code, out, err = _run_cli(capsys, ["sources", action, key, "--json"])
        assert code == 0, err
        body = json.loads(out)
        assert body["ok"] is True
        return body["source"]
    if entry == "mcp":
        body = _mcp_call(DidWhatMCPServer(service), "set_source_enabled", {"source_key": key, "enabled": enabled})
        assert body["ok"] is True
        return body["source"]
    raise AssertionError(entry)


def _export(entry: str, service: DidWhatService, capsys, options: dict[str, Any]) -> dict[str, Any]:
    if entry == "service":
        return service.export_archive(
            full=bool(options.get("full", False)),
            output_dir=options.get("output_dir"),
            source_keys=options.get("sources"),
            included_only=bool(options.get("included_only", True)),
        )
    if entry == "rest":
        payload = {
            "full": bool(options.get("full", False)),
            "output_dir": options.get("output_dir"),
            "sources": options.get("sources"),
            "included_only": bool(options.get("included_only", True)),
        }
        response = _rest_client(service).post("/api/archive/export", json=payload)
        assert response.status_code == 200, response.text
        return response.json()
    if entry == "cli":
        argv = ["export"]
        if options.get("full"):
            argv.append("--full")
        if options.get("output_dir"):
            argv.extend(["--out", str(options["output_dir"])])
        for source in options.get("sources") or []:
            argv.extend(["--source", source])
        if options.get("included_only") is False:
            argv.append("--all-sessions")
        argv.append("--json")
        code, out, err = _run_cli(capsys, argv)
        assert code == 0, err
        return json.loads(out)
    if entry == "mcp":
        arguments: dict[str, Any] = {"included_only": bool(options.get("included_only", True))}
        if options.get("full"):
            arguments["full"] = True
        if options.get("output_dir"):
            arguments["output_dir"] = str(options["output_dir"])
        if options.get("sources") is not None:
            arguments["sources"] = options["sources"]
        return _mcp_call(DidWhatMCPServer(service), "export_archive", arguments)
    raise AssertionError(entry)


def _archive_info(entry: str, service: DidWhatService, capsys, output_dir: str) -> dict[str, Any]:
    if entry == "service":
        return service.get_archive_info(output_dir=output_dir)
    if entry == "rest":
        response = _rest_client(service).get("/api/archive", params={"output_dir": output_dir})
        assert response.status_code == 200, response.text
        return response.json()
    if entry == "cli":
        code, out, err = _run_cli(capsys, ["archive", "--out", output_dir, "--json"])
        assert code == 0, err
        return json.loads(out)
    if entry == "mcp":
        return _mcp_call(DidWhatMCPServer(service), "get_archive_info", {"output_dir": output_dir})
    raise AssertionError(entry)


def _doctor(entry: str, service: DidWhatService, capsys, output_dir: str) -> dict[str, Any]:
    if entry == "service":
        return service.doctor_storage(output_dir=output_dir)
    if entry == "rest":
        response = _rest_client(service).get("/api/storage/doctor", params={"output_dir": output_dir})
        assert response.status_code == 200, response.text
        return response.json()
    if entry == "cli":
        code, out, err = _run_cli(capsys, ["doctor", "--out", output_dir, "--json"])
        assert code == 0, err
        return json.loads(out)
    if entry == "mcp":
        return _mcp_call(DidWhatMCPServer(service), "storage_doctor", {"output_dir": output_dir})
    raise AssertionError(entry)


def _compact(entry: str, service: DidWhatService, capsys, clean_temp: bool, vacuum: bool) -> dict[str, Any]:
    if entry == "service":
        return service.compact_storage(clean_temp=clean_temp, vacuum=vacuum)
    if entry == "rest":
        response = _rest_client(service).post(
            "/api/storage/compact", json={"clean_temp": clean_temp, "vacuum": vacuum}
        )
        assert response.status_code == 200, response.text
        return response.json()
    if entry == "cli":
        argv = ["compact", "--json"]
        if not clean_temp:
            argv.append("--no-clean-temp")
        if not vacuum:
            argv.append("--no-vacuum")
        code, out, err = _run_cli(capsys, argv)
        assert code == 0, err
        return json.loads(out)
    if entry == "mcp":
        return _mcp_call(
            DidWhatMCPServer(service),
            "compact_storage",
            {"clean_temp": clean_temp, "vacuum": vacuum},
        )
    raise AssertionError(entry)


def test_list_sources_exposes_adaptation_and_detected_unadapted(tmp_path, monkeypatch):
    service, _ = _setup(tmp_path, monkeypatch)
    rows = service.list_sources()
    assert all({"adapted", "status_hint", "detected_reason"} <= set(row) for row in rows)
    by_key = {row["source_key"]: row for row in rows}
    claude = by_key["claude"]
    assert claude["adapted"] is True
    assert claude["enabled"] is True
    assert claude["status_hint"] == ""
    assert claude["detected_reason"] == ""
    kimi = by_key["kimi"]
    assert kimi["adapted"] is False
    assert kimi["enabled"] is False
    assert kimi["status_hint"] == "detected_unadapted"
    assert kimi["last_status"] == "detected_unadapted"
    assert kimi["detected_reason"]


@pytest.mark.parametrize("entry", ["service", "rest", "cli", "mcp"])
def test_set_source_enabled_toggles_config_and_rejects_invalid(entry, tmp_path, monkeypatch, capsys):
    service, home = _setup(tmp_path, monkeypatch)

    disabled = _toggle(entry, service, capsys, "claude", False)
    assert disabled["source_key"] == "claude"
    assert disabled["enabled"] is False
    assert disabled["adapted"] is True
    disabled_toml = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert "claude" in disabled_toml["sources"]["disabled"]
    fresh_rows = {row["source_key"]: row for row in DidWhatService(DidWhatConfig.load()).list_sources()}
    assert fresh_rows["claude"]["enabled"] is False
    assert fresh_rows["claude"]["last_status"] == "disabled"

    enabled = _toggle(entry, service, capsys, "claude", True)
    assert enabled["enabled"] is True
    enabled_toml = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert "claude" not in enabled_toml["sources"].get("disabled", [])
    fresh_rows = {row["source_key"]: row for row in DidWhatService(DidWhatConfig.load()).list_sources()}
    assert fresh_rows["claude"]["enabled"] is True
    assert fresh_rows["claude"]["last_status"] != "disabled"

    with pytest.raises(ValueError, match="not adapted"):
        service.set_source_enabled("kimi", True)
    with pytest.raises(ValueError, match="Unknown source"):
        service.set_source_enabled("no-such-harness", True)

    client = _rest_client(service)
    assert client.patch("/api/sources/kimi", json={"enabled": True}).status_code == 400
    assert client.patch("/api/sources/no-such-harness", json={"enabled": True}).status_code == 400

    code, _out, err = _run_cli(capsys, ["sources", "disable", "kimi", "--json"])
    assert code == 2 and "Error:" in err
    code, _out, err = _run_cli(capsys, ["sources", "enable", "no-such-harness", "--json"])
    assert code == 2 and "Error:" in err

    mcp = DidWhatMCPServer(service)
    for key in ("kimi", "no-such-harness"):
        result = _mcp_raw(mcp, "set_source_enabled", {"source_key": key, "enabled": True})
        assert result.get("isError") is True


@pytest.mark.parametrize("entry", ["service", "rest", "cli", "mcp"])
def test_export_archive_full_incremental_update_and_info(entry, tmp_path, monkeypatch, capsys):
    service, _ = _setup(tmp_path, monkeypatch)
    uid = _seed_session(service)
    out = tmp_path / "archive-out"

    full = _export(entry, service, capsys, {"full": True, "output_dir": str(out)})
    assert full["mode"] == "full"
    assert full["archive_dir"] == str(out)
    assert full["index_path"] == str(out / "INDEX.md")
    assert full["sessions_total"] == 1
    assert full["sessions_written"] == 1
    assert (out / "INDEX.md").is_file()
    assert (out / "manifest.json").is_file()

    noop = _export(entry, service, capsys, {"output_dir": str(out)})
    assert noop["mode"] == "incremental"
    assert noop["sessions_written"] == 0
    assert noop["reports_written"] == 0
    assert noop["sessions_removed"] == 0
    assert noop["index_written"] is False

    _seed_session(service, text="updated content")
    delta = _export(entry, service, capsys, {"output_dir": str(out)})
    assert delta["sessions_total"] == 1
    assert delta["sessions_written"] == 1
    assert delta["sessions_skipped"] == 0

    info = _archive_info(entry, service, capsys, str(out))
    assert info["archive_dir"] == str(out)
    assert info["index_path"] == str(out / "INDEX.md")
    assert info["exists"] is True
    assert info["manifest_present"] is True
    assert info["session_count"] == 1
    assert uid in (out / "manifest.json").read_text(encoding="utf-8")


def test_cli_plain_sources_archive_export_and_sync_archive_hint(tmp_path, monkeypatch, capsys):
    service, home = _setup(tmp_path, monkeypatch)
    _seed_session(service)
    out = tmp_path / "cli-archive"

    code, out_text, err = _run_cli(capsys, ["sources"])
    assert code == 0, err
    assert "kimi" in out_text and "UNADAPTED" in out_text and "detected_unadapted" in out_text

    code, out_text, err = _run_cli(capsys, ["export", "--out", str(out)])
    assert code == 0, err
    assert str(out) in out_text
    assert str(out / "INDEX.md") in out_text

    code, out_text, err = _run_cli(capsys, ["archive", "--out", str(out)])
    assert code == 0, err
    assert str(out) in out_text
    assert str(out / "INDEX.md") in out_text

    class FakeService:
        def sync(self, source_keys=None, full_sync=False, progress=None):
            return {
                "ok": True,
                "status": "ok",
                "full_sync": False,
                "total_scanned": 0,
                "total_upserted": 0,
                "total_merged": 0,
                "sources": [],
            }

        def get_archive_info(self, output_dir=None):
            return {
                "archive_dir": str(home / "archive"),
                "index_path": str(home / "archive" / "INDEX.md"),
            }

    monkeypatch.setattr(cli, "DidWhatService", lambda _cfg: FakeService())
    code, out_text, err = _run_cli(capsys, ["sync"])
    assert code == 0, err
    assert str(home / "archive") in out_text
    assert "didwhat export" in out_text

    (home / "archive").mkdir()
    (home / "archive" / "INDEX.md").write_text("# DidWhat Archive\n", encoding="utf-8")
    code, out_text, err = _run_cli(capsys, ["sync"])
    assert code == 0, err
    assert str(home / "archive") in out_text
    assert "INDEX.md present" in out_text


@pytest.mark.parametrize("entry", ["service", "rest", "cli", "mcp"])
def test_storage_doctor_is_readonly_and_compact_works(entry, tmp_path, monkeypatch, capsys):
    service, home = _setup(tmp_path, monkeypatch)
    _seed_session(service)
    db_path = home / "didwhat.db"
    wal_path = Path(str(db_path) + "-wal")

    def snapshot() -> tuple[int, int]:
        return (
            db_path.stat().st_size if db_path.is_file() else 0,
            wal_path.stat().st_size if wal_path.is_file() else 0,
        )

    archive_dir = tmp_path / "doctor-archive"
    before_state = snapshot()
    report = _doctor(entry, service, capsys, str(archive_dir))
    assert snapshot() == before_state
    expected_keys = {
        "db_path",
        "db_bytes",
        "wal_bytes",
        "page_size",
        "page_count",
        "freelist_count",
        "freelist_bytes",
        "schema_version",
        "table_counts",
        "largest_messages_bytes",
        "backup_files",
        "stale_snapshots",
        "archive",
        "recommendations",
    }
    assert expected_keys <= set(report)
    assert report["schema_version"] == 7
    assert report["db_path"] == str(db_path)
    assert report["archive"]["dir"] == str(archive_dir)
    assert report["table_counts"]["sessions"] == 1
    assert report["table_counts"]["source_messages"] >= 3
    assert report["table_counts"]["sessions_fts_map"] == 1
    assert isinstance(report["recommendations"], list) and report["recommendations"]

    compacted = _compact(entry, service, capsys, clean_temp=False, vacuum=True)
    assert compacted["vacuumed"] is True
    assert compacted["wal_checkpointed"] is True
    assert compacted["cleaned_snapshots"] == 0
    assert compacted["before_bytes"] >= 0
    assert compacted["after_bytes"] >= 0
    assert compacted["reclaimed_bytes"] >= 0


def test_get_session_detail_reads_source_messages_on_schema_v7(tmp_path, monkeypatch):
    service, _ = _setup(tmp_path, monkeypatch)
    uid = _seed_session(service, text="v7 transcript answer")
    with service.store.connection() as conn:
        version = int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
        view_kind = conn.execute(
            "SELECT type FROM sqlite_master WHERE name='session_messages'"
        ).fetchone()[0]
        transcript_id = conn.execute(
            "SELECT transcript_source_id FROM sessions WHERE uid=?", (uid,)
        ).fetchone()[0]
    assert version == 7
    assert view_kind == "view"
    assert transcript_id

    detail = service.get_session_detail(uid, max_messages=100, max_chars=10000)
    assert detail is not None
    assert detail["uid"] == uid
    assert detail["transcript_source_id"] == transcript_id
    assert detail["stored_message_count"] == 3
    assert [m["content"] for m in detail["messages"]] == [
        "Question about uniqueterm",
        "v7 transcript answer",
        "ok",
    ]

    selected = service.get_session_detail(uid, source_id=transcript_id)
    assert selected is not None
    assert selected["stored_message_count"] == 3
    assert selected["messages"][1]["content"] == "v7 transcript answer"

    found = service.query_sessions(search="uniqueterm")
    assert found["total"] == 1
    assert found["sessions"][0]["uid"] == uid


def test_archive_regular_file_is_rejected_by_rest_and_cli(tmp_path, monkeypatch, capsys):
    service, _ = _setup(tmp_path, monkeypatch)
    _seed_session(service)
    not_a_dir = tmp_path / "archive-is-file"
    not_a_dir.write_text("not a directory", encoding="utf-8")

    assert service.get_archive_info(output_dir=not_a_dir)["exists"] is False
    with pytest.raises(ValueError, match="Archive path is not a directory"):
        service.export_archive(output_dir=not_a_dir)

    client = _rest_client(service)
    response = client.get("/api/archive", params={"output_dir": str(not_a_dir)})
    assert response.status_code == 400
    assert "not a directory" in response.json()["detail"]
    response = client.post("/api/archive/export", json={"output_dir": str(not_a_dir)})
    assert response.status_code == 400
    assert "not a directory" in response.json()["detail"]
    response = client.get("/api/storage/doctor", params={"output_dir": str(not_a_dir)})
    assert response.status_code == 400
    assert "not a directory" in response.json()["detail"]

    for argv in (
        ["archive", "--out", str(not_a_dir), "--json"],
        ["export", "--out", str(not_a_dir), "--json"],
        ["doctor", "--out", str(not_a_dir), "--json"],
    ):
        code, _out, err = _run_cli(capsys, argv)
        assert code == 2
        assert "Error:" in err
        assert "not a directory" in err
    assert not_a_dir.read_text(encoding="utf-8") == "not a directory"


def test_cli_compact_maps_value_error_to_exit_code_2(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch)

    class FakeService:
        def __init__(self, _cfg):
            pass

        def compact_storage(self, clean_temp=True, vacuum=True):
            raise ValueError("compact failed")

    monkeypatch.setattr(cli, "DidWhatService", FakeService)
    code, _out, err = _run_cli(capsys, ["compact", "--json"])
    assert code == 2
    assert "compact failed" in err
