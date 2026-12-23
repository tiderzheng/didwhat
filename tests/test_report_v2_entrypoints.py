from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from didwhat.api import create_app
from didwhat.cli import build_parser
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.report_cli import run_report_command
from report_fixtures import seeded
from report_v2_fixtures import ReadObserver


def test_a01_rest_metadata_preview_never_reads_source_text(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    observer = ReadObserver(service.store).install()
    selection = {"date_from": "2026-12-01", "date_to": "2026-12-31", "timezone": "UTC"}
    try:
        with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
            response = client.get("/api/report-evidence", params=dict(selection, metadata_only=True))
            assert response.status_code == 200
            preview = response.json()
            assert preview["total_message_count"] == 3 and preview["input_revision"]
            assert sum(project["dated_message_count"] for project in preview["projects"]) == 3
            assert preview["undated_message_count"] == 0
            assert all(not project["evidence"] for project in preview["projects"])
            assert observer.stats["body_rows"] == observer.stats["source_body_stat_queries"] == 0
            full = client.get("/api/report-evidence", params=selection)
            assert full.status_code == 200 and any(project["evidence"] for project in full.json()["projects"])
            assert observer.stats["body_rows"] > 0 and not supplier.calls
    finally:
        service.store.connect = observer.original


def test_a10_mcp_preflight_and_preparation_accept_the_complete_shared_selection(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    pid = service.get_session_detail(uid)["project_id"]
    raw = {"date_from": "2026-12-01", "date_to": "2026-12-31", "timezone": "UTC", "report_type": "monthly",
        "project_ids": [pid], "project_order": [pid], "notes": [{"project_id": pid, "text": "Offline reviewed plan"}], "style": "tech"}
    mcp = DidWhatMCPServer(service)
    preview = mcp._call_tool("preflight_report", raw)
    raw["expected_input_revision"] = preview["input_revision"]
    preview = mcp._call_tool("preflight_report", raw)
    assert not supplier.calls
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        response = client.post("/api/reports/preflight", json=raw)
        assert response.status_code == 200 and response.json()["selection"] == preview["selection"]
    prepared = mcp._call_tool("preprocess_report", dict(raw, wait=True))
    assert prepared["preprocessed"] and not service.list_reports()["reports"]
    report = mcp._call_tool("generate_report", dict(raw, wait=True))
    assert "Offline reviewed plan" in report["content_md"] and report["request"] == preview["selection"]


def test_a10_long_period_scope_and_replay_are_consistent_in_cli_mcp_rest(tmp_path, monkeypatch, capsys):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    raw = {"date_from": "2026-12-01", "date_to": "2026-12-31", "timezone": "UTC", "report_type": "monthly", "source": "codex:default"}
    mcp = DidWhatMCPServer(service)
    preview = mcp._call_tool("preflight_report", raw)
    assert preview["active_project_days"] == 2 and not supplier.calls
    first = mcp._call_tool("generate_report", dict(raw, wait=True))
    calls = len(supplier.calls)
    args = build_parser().parse_args(["report", "--from", raw["date_from"], "--to", raw["date_to"], "--timezone", "UTC", "--type", "monthly", "--source", "codex:default", "--json"])
    assert run_report_command(args, service) == 0
    cli = json.loads(capsys.readouterr().out)
    assert cli["content_md"] == first["content_md"] and len(supplier.calls) == calls
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        preflight = client.post("/api/reports/preflight", json=raw).json()
        assert preflight["selection"] == preview["selection"]
        response = client.post("/api/reports/generate", json=raw, headers={"Idempotency-Key": "monthly-consistent"})
        assert response.status_code == 202
        job = response.json()
        service.reports.wait(job["job_id"])
        read = client.get("/api/report-jobs/" + job["job_id"]).json()
        assert read["state"] == "succeeded"
        rest = client.get("/api/reports/" + read["report_id"]).json()
        assert rest["content_md"] == first["content_md"] and rest["projects"][0]["items"] == first["projects"][0]["items"]
        replay = client.post("/api/reports/generate", json=raw, headers={"Idempotency-Key": "monthly-consistent"}).json()
        assert replay["job_id"] == job["job_id"] and len(supplier.calls) == calls
        diagnostic = client.get("/api/report-jobs/" + job["job_id"] + "/diagnostics").json()
        assert "Day one" not in json.dumps(diagnostic) and "test-only-token" not in json.dumps(diagnostic)


def test_a10_partial_read_resume_and_empty_arrays_across_entries(tmp_path, monkeypatch, capsys):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    service.configure_reports(dict(service.reports.settings(), max_calls=1))
    from didwhat.report_models import ReportError
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    job_id = failure.value.job_id
    mcp = DidWhatMCPServer(service)
    assert mcp._call_tool("get_report_job_steps", {"job_id": job_id})["total"] >= 2
    partial = mcp._call_tool("export_partial_report", {"job_id": job_id})
    args = build_parser().parse_args(["report-job", job_id, "--partial", "--json"])
    assert run_report_command(args, service) == 0
    assert json.loads(capsys.readouterr().out)["content_md"] == partial["content_md"]
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        assert client.get(f"/api/report-jobs/{job_id}/partial").json()["content_md"] == partial["content_md"]
        calls = len(supplier.calls)
        rejected = client.post(f"/api/report-jobs/{job_id}/retry", json={"project_ids": []})
        assert rejected.status_code == 400 and len(supplier.calls) == calls
        service.configure_reports(dict(service.reports.settings(), max_calls=10))
        resumed = client.post(f"/api/report-jobs/{job_id}/retry").json()
        report = service.reports.wait(resumed["job_id"])
        assert report["generation"]["calls"] == 1 and report["generation"]["cache_hits"] == 1
