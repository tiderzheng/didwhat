from __future__ import annotations

import time
from datetime import datetime

import pytest

from didwhat.config import DidWhatConfig
from didwhat.report_models import ReportError, normalize_request
from didwhat.service import DidWhatService
from report_fixtures import seeded


def test_call_budget_preserves_cache_for_explicit_retry(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    service.configure_reports(dict(service.reports.settings(), max_calls=1))
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert failure.value.code == "call_budget" and len(supplier.calls) == 1
    assert not service.list_reports()["reports"]
    job = service.list_report_jobs()["jobs"][0]
    service.configure_reports(dict(service.reports.settings(), max_calls=80))
    report = service.retry_report_job(job["job_id"], wait=True)
    assert report["generation"]["cache_hits"] == 1 and report["generation"]["calls"] == 1


def test_queued_selection_change_stops_before_transmission(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    request = normalize_request({"date": "2026-12-08", "timezone": "UTC"})
    request["expected_input_revision"] = service.get_report_evidence(single_date="2026-12-08", timezone="UTC")["input_revision"]
    job = service.reports.repo.enqueue("generate", request, service.reports.settings())
    service.set_session_included(uid, False)
    with pytest.raises(ReportError) as failure:
        service.reports.wait(job["job_id"])
    assert failure.value.code == "stale_input" and not supplier.calls


def test_cli_wait_does_not_take_an_unrelated_queued_job(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    queued = service.reports.repo.enqueue("generate", normalize_request({"date": "2026-12-09", "timezone": "UTC"}), service.reports.settings())
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert "Day one" in report["content_md"]
    assert service.get_report_job(queued["job_id"])["state"] == "queued"


def test_expired_worker_is_interrupted_without_automatic_model_retry(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    queued = service.reports.repo.enqueue("generate", normalize_request({"date": "2026-12-08", "timezone": "UTC"}), service.reports.settings())
    assert service.reports.repo.acquire_lease("old-worker", 10000)
    assert service.reports.repo.claim("old-worker")["job_id"] == queued["job_id"]
    assert not service.reports.repo.acquire_lease("other-worker", 10000)
    with service.store.batch() as conn:
        conn.execute("UPDATE report_runtime_leases SET expires_at_ms=0")
    restarted = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    restarted.reports.provider_factory = supplier.provider
    restarted.reports.start()
    try:
        for _ in range(100):
            if restarted.get_report_job(queued["job_id"])["state"] == "interrupted":
                break
            time.sleep(0.02)
        assert restarted.get_report_job(queued["job_id"])["state"] == "interrupted"
        assert not supplier.calls
    finally:
        restarted.reports.stop()
    report = restarted.retry_report_job(queued["job_id"], wait=True)
    assert report["projects"]


def test_cancellation_and_revoked_consent_prevent_report_commit(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    supplier.on_request = lambda: service.cancel_report_job(service.reports._active)
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert failure.value.code == "cancelled" and not service.list_reports()["reports"]
    assert service.list_report_jobs()["jobs"][0]["state"] == "cancelled"
    supplier.on_request = None
    request = normalize_request({"date": "2026-12-08", "timezone": "UTC"})
    job = service.reports.repo.enqueue("generate", request, service.reports.settings())
    service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
    before = len(supplier.calls)
    with pytest.raises(ReportError) as failure:
        service.reports.wait(job["job_id"])
    assert failure.value.code == "outbound_disabled" and len(supplier.calls) == before


def test_daily_schedule_is_idempotent_and_never_confirms_a_snapshot(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "sync", lambda **kwargs: {"ok": True, "sources": []})
    settings = dict(service.reports.settings(), schedule={"enabled": True, "time": "18:30", "timezone": "UTC", "style": "balanced"})
    service.configure_reports(settings)
    assert not service.reports.schedule_once(datetime.fromisoformat("2026-12-09T18:00:00+00:00"))["due"]
    result = service.reports.schedule_once(datetime.fromisoformat("2026-12-09T19:00:00+00:00"))
    assert result["due"]
    report = service.reports.wait(result["job"]["job_id"])
    assert report["date_from"] == "2026-12-09" and "Day two" in report["content_md"]
    service.configure_reports(dict(settings, schedule=dict(settings["schedule"], style="exec")))
    again = service.reports.schedule_once(datetime.fromisoformat("2026-12-09T23:00:00+00:00"))
    assert not again["due"] and again["job"]["job_id"] == result["job"]["job_id"]
    assert not service.list_snapshots()["snapshots"]


def test_v2_migration_preserves_index_and_marks_legacy_snapshots_unconfirmed(tmp_path, monkeypatch):
    service, _, uid, _ = seeded(tmp_path, monkeypatch)
    service.set_session_included(uid, False)
    with service.store.batch() as conn:
        for table in ("report_model_usage", "source_model_usage", "report_extraction_cache", "reports", "report_snapshots", "report_jobs", "report_runtime_leases"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
        conn.execute("INSERT INTO daily_snapshots VALUES('2026-12-08','Core','daily','Preserved legacy text','[]',1)")
    migrated = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    with migrated.store.connection() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "7"
        assert conn.execute("SELECT included_in_report FROM sessions WHERE uid=?", (uid,)).fetchone()[0] == 0
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT content_md FROM daily_snapshots").fetchone()[0] == "Preserved legacy text"
    snapshot = migrated.list_snapshots()["snapshots"][0]
    assert snapshot["state"] == "legacy" and snapshot["stale"]
    assert migrated.get_snapshot(snapshot["snapshot_id"])["content_md"] == "Preserved legacy text"
