from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from didwhat.api import create_app
from didwhat.mcp_server import DidWhatMCPServer
from report_fixtures import seeded


def test_rest_replays_same_submission_after_evidence_changes(tmp_path, monkeypatch):
    service, supplier, _, value = seeded(tmp_path, monkeypatch)
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        body, headers = {"date": "2026-12-08", "timezone": "UTC"}, {"Idempotency-Key": "lost-receipt"}
        first = client.post("/api/reports/generate", json=body, headers=headers)
        assert first.status_code == 202
        job_id = first.json()["job_id"]
        for _ in range(100):
            job = client.get("/api/report-jobs/" + job_id).json()
            if job["state"] in {"succeeded", "failed"}:
                break
            time.sleep(0.02)
        assert job["state"] == "succeeded", job
        calls = len(supplier.calls)
        value.messages[1].content = "Changed parser conclusion"
        service.store.upsert_session(value, "core", "Core", None)
        service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
        repeated = client.post("/api/reports/generate", json=body, headers=headers)
        assert repeated.status_code == 202 and repeated.json()["job_id"] == job_id
        assert repeated.json()["report_id"] == job["report_id"]
        assert len(supplier.calls) == calls
        assert client.get("/api/reports/" + job["report_id"]).json()["stale"]
        changed = client.post("/api/reports/generate", json=dict(body, style="exec"), headers=headers)
        assert changed.status_code == 409 and changed.json()["detail"]["code"] == "idempotency_conflict"


def test_native_mcp_wait_does_not_interrupt_the_shared_background_worker(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    server = DidWhatMCPServer(service)
    entered, release = threading.Event(), threading.Event()

    def on_request():
        if len(supplier.calls) == 1:
            entered.set()
            assert release.wait(5)

    supplier.on_request = on_request
    first = service.generate_report(date="2026-12-08", timezone="UTC")
    with ThreadPoolExecutor(max_workers=1) as executor:
        try:
            assert entered.wait(3)
            future = executor.submit(server._call_tool, "generate_report", {"date": "2026-12-09", "timezone": "UTC", "wait": True})
            release.set()
            report = future.result(timeout=5)
            assert "Day two" in report["content_md"]
            assert service.get_report_job(first["job_id"])["state"] == "succeeded"
        finally:
            release.set()
            service.reports.stop()

