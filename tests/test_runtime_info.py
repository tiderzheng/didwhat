from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.runtime import BUILD_ID
from report_fixtures import seeded


def test_native_runtime_and_health_identify_build_index_and_capabilities_without_model_calls(tmp_path, monkeypatch, capsys):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "DidWhatService", lambda _: pytest.fail("runtime must not open the index"))
    assert cli.main(["--db", str(service.config.db_path), "runtime", "--json"]) == 0
    value = json.loads(capsys.readouterr().out)
    assert value["db_path"] == str(service.config.db_path) and value["build_id"] == BUILD_ID
    assert value["capabilities"]["evidence_policy"] == "dated_only" and value["capabilities"]["resumable_sync"]
    assert value["capabilities"]["sync_commit_scope"] == "source_item"
    assert value["capabilities"]["provider_retry"] == "exponential_backoff_2"
    assert value["capabilities"]["validation_recovery"] == "packet_once"
    assert value["capabilities"]["json_extraction"] == "fenced_and_last_object"
    assert value["capabilities"]["schema_normalization"] == "lossless_defaults"
    assert value["capabilities"]["adaptive_packet_split"] is True
    assert value["capabilities"]["extraction_concurrency"] is True
    assert value["capabilities"]["evidence_packets"] == "full_budget"
    assert value["capabilities"]["source_failure_policy"] == "committed_evidence"
    assert value["capabilities"]["json_recovery"] == "packet_once"
    assert value["capabilities"]["proxy_environment"] == "client_local_ipv6"
    assert DidWhatMCPServer(service)._call_tool("get_runtime_info", {}) == value
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        health = client.get("/api/health").json()
        assert health["status"] == "ok" and health["build_id"] == value["build_id"]
    assert not supplier.calls and "test-only-token" not in json.dumps(value)


@pytest.mark.parametrize("json_output", [True, False])
def test_runtime_does_not_create_or_open_an_index(tmp_path, monkeypatch, capsys, json_output):
    db_path = tmp_path / "uncreated" / "didwhat.db"
    data_dir = tmp_path / "settings"
    monkeypatch.setenv("DIDWHAT_HOME", str(data_dir))
    monkeypatch.setattr(cli, "DidWhatService", lambda _: pytest.fail("runtime must not open the index"))
    args = ["--db", str(db_path), "runtime"] + (["--json"] if json_output else [])
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    if json_output:
        assert json.loads(output)["db_path"] == str(db_path)
    else:
        assert f"Index: {db_path}" in output
    assert not db_path.parent.exists() and not data_dir.exists()


def test_health_reports_actual_schema_engine_and_background_state(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        health = client.get("/api/health").json()
        assert health["schema_version"] == 7 and health["engine_v2"] is True
        assert health["background_tasks"]["report_worker_running"] is True
        assert health["background_tasks"]["active_report_job"] is None
        assert not health["background_tasks"]["schedule_enabled"]
        assert not health["background_tasks"]["preprocessing_enabled"]
        service.configure_reports(dict(service.reports.settings(), engine_v2=False))
        disabled = client.get("/api/health").json()
        assert disabled["engine_v2"] is False and disabled["schema_version"] == 7
        assert disabled["capabilities"]["report_engine"] == 2
    assert not supplier.calls
