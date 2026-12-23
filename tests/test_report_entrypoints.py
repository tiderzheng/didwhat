from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.mcp_server import DidWhatMCPServer
from report_fixtures import seeded


def test_native_cli_and_mcp_generate_query_and_confirm(tmp_path, monkeypatch, capsys):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
    assert cli.main(["--db", str(service.config.db_path), "report", "--date", "2026-12-08", "--timezone", "UTC", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "Day one" in report["content_md"]
    server = DidWhatMCPServer(service)
    response = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "save_snapshot", "arguments": {"report_id": report["report_id"], "expected_revision": report["revision"]}}})
    assert not response["result"]["isError"]
    assert server._call_tool("list_snapshots", {"date_from": "2026-12-08", "date_to": "2026-12-08"})["snapshots"]
    weekly = server._call_tool("generate_report", {"date_from": "2026-12-08", "date_to": "2026-12-09", "timezone": "UTC", "wait": True})
    assert weekly["generation"]["snapshot_hits"] == 1
    assert cli.main(["report", "--date", "2026-02-31", "--json"]) == 1
    error = json.loads(capsys.readouterr().out)
    assert not error["ok"] and error["error"]["code"] == "invalid_period"


def test_rest_async_generation_edits_snapshot_and_failure_boundaries(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        assert client.get("/api/report-settings").json()["ready"]
        assert client.post("/api/reports/generate", json={"date": "2026-12-08", "unknown": True}).status_code == 422
        created = client.post("/api/reports/generate", json={"date": "2026-12-08", "timezone": "UTC"}, headers={"Idempotency-Key": "one-daily-job"})
        assert created.status_code == 202
        job_id = created.json()["job_id"]
        repeated = client.post("/api/reports/generate", json={"date": "2026-12-08", "timezone": "UTC"}, headers={"Idempotency-Key": "one-daily-job"})
        assert repeated.json()["job_id"] == job_id
        for _ in range(100):
            job = client.get("/api/report-jobs/" + job_id).json()
            if job["state"] in ("succeeded", "failed"):
                break
            time.sleep(0.02)
        assert job["state"] == "succeeded", job
        report = client.get("/api/reports/" + job["report_id"]).json()
        project_id = report["projects"][0]["project_id"]
        edited = client.patch("/api/reports/" + report["report_id"], json={"expected_revision": report["revision"], "project_contents": {project_id: "已核对：完成接口修复。"}})
        assert edited.status_code == 200 and "已核对" in edited.json()["content_md"]
        assert client.patch("/api/reports/" + report["report_id"], json={"expected_revision": report["revision"], "project_contents": {project_id: "stale"}}).status_code == 409
        saved = client.post("/api/reports/" + report["report_id"] + "/snapshots", json={"expected_revision": edited.json()["revision"]})
        assert saved.status_code == 200 and saved.json()["snapshots"][0]["state"] == "confirmed"
        assert client.get("/api/snapshots", params={"date_from": "2026-12-08"}).json()["snapshots"]
        assert client.put("/api/report-settings", json={"settings": {"api_key": "secret-value"}}).status_code == 400
        assert client.post("/api/report-settings/test", json={"slot": "writing"}).json()["ok"]
        supplier.bad_citation = True
        service.configure_reports(dict(service.reports.settings(), extraction_model="fresh-extractor"))
        failed = client.post("/api/reports/generate", json={"date": "2026-12-08", "timezone": "UTC"}).json()
        for _ in range(100):
            status = client.get("/api/report-jobs/" + failed["job_id"]).json()
            if status["state"] == "failed":
                break
            time.sleep(0.02)
        assert status["state"] == "failed" and status["error"]["code"] == "invalid_citation"


def test_native_mcp_exposes_explicit_job_retry_with_cached_extraction(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    service.configure_reports(dict(service.reports.settings(), max_calls=1))
    server = DidWhatMCPServer(service)
    failed = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "generate_report", "arguments": {"date": "2026-12-08", "timezone": "UTC", "wait": True}}})
    assert failed["result"]["isError"]
    job_id = service.list_report_jobs()["jobs"][0]["job_id"]
    service.configure_reports(dict(service.reports.settings(), max_calls=80))
    retried = server._call_tool("retry_report_job", {"job_id": job_id, "wait": True})
    assert retried["generation"]["cache_hits"] == 1 and retried["generation"]["calls"] == 1


def test_cli_configuration_file_errors_are_machine_readable_without_content_echo(tmp_path, monkeypatch, capsys):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
    malformed = tmp_path / "malformed.json"
    malformed.write_text('{"api_key": "fixture-secret-content"', encoding="utf-8")
    for path in (tmp_path / "missing.json", malformed):
        assert cli.main(["report-config", "--file", str(path), "--json"]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["error"]["code"] == "invalid_settings_file"
        assert "fixture-secret-content" not in json.dumps(result)
