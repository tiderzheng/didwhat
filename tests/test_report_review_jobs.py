from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from didwhat.report_models import ReportError, normalize_request
from didwhat.service import DidWhatService
from report_fixtures import seeded


@pytest.mark.parametrize("mode", ["background", "synchronous", "schedule"])
def test_wait_and_background_share_one_execution_path(tmp_path, monkeypatch, mode):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    entered, release, second_started, overlap = (threading.Event() for _ in range(4))

    def on_request():
        if len(supplier.calls) == 1:
            entered.set()
            assert release.wait(5), "Test did not release the first supplier request"
        elif not release.is_set():
            overlap.set()

    def second_request():
        second_started.set()
        return service.generate_report(date="2026-12-09", timezone="UTC", wait=True)

    supplier.on_request = on_request
    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            first_future = None
            if mode == "synchronous":
                first_future = executor.submit(service.generate_report, date="2026-12-08", timezone="UTC", wait=True)
            elif mode == "schedule":
                now = datetime.fromisoformat("2026-12-08T19:00:00+00:00")
                monkeypatch.setattr("didwhat.report_manager.local_now", lambda timezone: now)
                monkeypatch.setattr(service, "sync", lambda **kwargs: {"ok": True, "sources": []})
                service.configure_reports(dict(service.reports.settings(), schedule={"enabled": True,
                    "time": "18:30", "timezone": "UTC", "style": "balanced"}))
                service.reports.schedule_once(now)
                service.reports.start()
            else:
                service.generate_report(date="2026-12-08", timezone="UTC")
            assert entered.wait(3)
            first_job = service.list_report_jobs()["jobs"][0]
            second_future = executor.submit(second_request)
            assert second_started.wait(3)
            assert not overlap.wait(0.15)
            assert service.reports._active == first_job["job_id"]
            release.set()
            second = second_future.result(timeout=5)
            if first_future:
                assert "Day one" in first_future.result(timeout=5)["content_md"]
            else:
                assert "Day one" in service.get_report(service.get_report_job(first_job["job_id"])["report_id"])["content_md"]
            assert "Day two" in second["content_md"]
            assert {job["state"] for job in service.list_report_jobs()["jobs"]} == {"succeeded"}
            assert not overlap.is_set()
        finally:
            release.set()
            service.reports.stop()


def test_same_client_request_replays_after_evidence_and_supplier_changes(tmp_path, monkeypatch):
    service, supplier, _, value = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", work_key="daily-request", wait=True)
    original = service.list_report_jobs()["jobs"][0]
    calls = len(supplier.calls)
    value.messages[1].content = "Updated parser delivery"
    service.store.upsert_session(value, "core", "Core", None)
    service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
    replay = service.generate_report(date="2026-12-08", timezone="UTC", work_key="daily-request")
    assert replay["job_id"] == original["job_id"] and replay["report_id"] == report["report_id"]
    assert service.get_report(report["report_id"])["stale"]
    assert len(supplier.calls) == calls and len(service.list_report_jobs()["jobs"]) == 1
    assert not service.reports._thread
    internal = service.reports.repo.job(original["job_id"], internal=True)
    assert internal["request"]["expected_input_revision"]
    assert "_client_request" not in internal["request"] and "_client_request" not in report["request"]
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-09", timezone="UTC", work_key="daily-request")
    assert failure.value.code == "idempotency_conflict"


def test_replay_preserves_explicit_revision_as_part_of_client_identity(tmp_path, monkeypatch):
    service, _, _, value = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(service.reports, "start", lambda: None)
    revision = service.get_report_evidence(single_date="2026-12-08", timezone="UTC")["input_revision"]
    raw = {"date": "2026-12-08", "timezone": "UTC", "expected_input_revision": revision}
    first = service.generate_report(**raw, work_key="explicit-selection")
    value.messages[1].content = "Changed selection"
    service.store.upsert_session(value, "core", "Core", None)
    assert service.generate_report(**raw, work_key="explicit-selection")["job_id"] == first["job_id"]
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-08", timezone="UTC", work_key="explicit-selection")
    assert failure.value.code == "idempotency_conflict"


def test_legacy_job_replay_does_not_require_its_auto_captured_revision(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(service.reports, "start", lambda: None)
    request = normalize_request({"date": "2026-12-08", "timezone": "UTC"})
    request["expected_input_revision"] = service.get_report_evidence(single_date="2026-12-08", timezone="UTC")["input_revision"]
    first = service.reports.repo.enqueue("generate", request, service.reports.settings(), "legacy-key")
    with service.store.batch() as conn:
        conn.execute("UPDATE report_jobs SET request_json=? WHERE job_id=?", (json.dumps(request), first["job_id"]))
    service.set_session_included(uid, False)
    replay = service.generate_report(date="2026-12-08", timezone="UTC", work_key="legacy-key")
    assert replay["job_id"] == first["job_id"] and not supplier.calls
    with service.store.connection() as conn:
        assert json.loads(conn.execute("SELECT request_json FROM report_jobs WHERE job_id=?", (first["job_id"],)).fetchone()[0]) == request
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"


def test_atomic_enqueue_compares_client_identity_not_captured_revisions(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    client = normalize_request({"date": "2026-12-08", "timezone": "UTC"})
    revision = service.get_report_evidence(single_date="2026-12-08", timezone="UTC")["input_revision"]
    first = service.reports.repo.enqueue("generate", dict(client, expected_input_revision=revision), service.reports.settings(),
        "racing-requests", client_request=client)
    second = service.reports.repo.enqueue("generate", dict(client, expected_input_revision=[]), service.reports.settings(),
        "racing-requests", client_request=client)
    assert second["job_id"] == first["job_id"]


def test_standalone_wait_replay_recovers_an_expired_worker_without_retrying_model(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    request = normalize_request({"date": "2026-12-08", "timezone": "UTC"})
    first = service.reports.repo.enqueue("generate", request, service.reports.settings(), "interrupted-receipt")
    assert service.reports.repo.acquire_lease("dead-worker", 10000)
    assert service.reports.repo.claim("dead-worker", first["job_id"])
    with service.store.batch() as conn:
        conn.execute("UPDATE report_runtime_leases SET expires_at_ms=0")
    restarted = DidWhatService(service.config)
    restarted.reports.provider_factory = supplier.provider
    with pytest.raises(ReportError) as failure:
        restarted.generate_report(date="2026-12-08", timezone="UTC", work_key="interrupted-receipt", wait=True)
    assert failure.value.code == "interrupted"
    assert restarted.get_report_job(first["job_id"])["state"] == "interrupted" and not supplier.calls
