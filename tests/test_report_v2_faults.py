from __future__ import annotations

import json

import pytest

from didwhat.report_models import ReportError
from report_v2_fixtures import dataset


WEEK = {"date_from": "2026-12-01", "date_to": "2026-12-07", "timezone": "UTC"}


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "synthetic-test-only")


def test_a06_snapshot_race_marks_only_affected_project_and_resumes_locally(tmp_path):
    service, supplier, values = dataset(tmp_path, projects=2, days=1)
    pid = service.get_session_detail(values[0][0])["project_id"]
    daily = service.generate_report(date="2026-12-04", timezone="UTC", project_ids=[pid], wait=True)
    edited = service.update_report(daily["report_id"], daily["revision"], {pid: "NEW_CONFIRMED_MANUAL_PLAN"})
    saved = []
    def confirm_once():
        data = supplier.calls[-1]
        if "facts" in data and data["project_name"] == "P0" and not saved:
            saved.append(service.save_snapshot(edited["report_id"], edited["revision"]))
    supplier.on_request = confirm_once
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "stale_snapshot" and saved
    job = service.get_report_job(failure.value.job_id)
    assert job["project_summary"]["written"] == 1 and job["project_summary"]["stale"] == 1
    partial = service.export_partial_report(job["job_id"])
    assert [p["project_id"] for p in partial["missing_projects"]] == [pid]
    supplier.on_request = None
    before = len(supplier.calls)
    report = service.retry_report_job(job["job_id"], wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0 and sum("facts" in c for c in supplier.calls[before:]) == 1
    assert "NEW_CONFIRMED_MANUAL_PLAN" in report["content_md"] and not report["stale"]


def test_a08_old_worker_cannot_commit_after_lease_takeover(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    replaced = []
    def take_over():
        if "facts" in supplier.calls[-1] and not replaced:
            with service.store.batch() as conn:
                conn.execute("UPDATE report_runtime_leases SET expires_at_ms=0")
            replaced.append(service.reports.repo.acquire_lease("new-worker", 120000))
    supplier.on_request = take_over
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "worker_lease_lost" and replaced == [True]
    assert not service.list_reports()["reports"] and len(supplier.calls) == 2
    with service.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM report_project_results WHERE state='written'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM report_call_reservations WHERE state='uncertain'").fetchone()[0] == 1
    preview = service.preview_report_resume(failure.value.job_id)
    assert preview["history_calls"] == 2 and preview["uncertain_calls"] == 1


def test_a08_permission_revoked_after_reservation_before_send_costs_zero_requests(tmp_path, monkeypatch):
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    from didwhat.report_v2_repository import ReportV2Repository
    reserve = ReportV2Repository.reserve_call
    def revoke(self, *args):
        reserve(self, *args)
        service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
    monkeypatch.setattr(ReportV2Repository, "reserve_call", revoke)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "outbound_disabled" and not supplier.calls
    job = service.get_report_job(failure.value.job_id)
    assert job["progress"]["calls"] == 0 and job["progress"]["calls_reserved"] == 1


def test_a08_writer_context_split_checkpoints_skip_the_failed_wide_call_on_resume(tmp_path):
    import httpx
    service, supplier, _ = dataset(tmp_path, projects=1, days=3, max_calls=5)
    original = supplier.handle
    wide = []
    def limited(request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if "facts" in data and len(data["facts"]) > 2:
            supplier.calls.append(data); wide.append(data)
            return httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
        return original(request)
    supplier.transport = httpx.MockTransport(limited)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "call_budget" and len(wide) == 1
    assert not service.list_reports()["reports"]
    before = len(supplier.calls)
    service.configure_reports(dict(service.reports.settings(), max_calls=10))
    report = service.retry_report_job(failure.value.job_id, wait=True)
    assert len(wide) == 1 and sum("evidence" in c for c in supplier.calls[before:]) == 0
    assert sum("facts" in c for c in supplier.calls[before:]) == 1
    assert len({r["seq"] for p in report["projects"] for i in p["items"] for r in i["references"]}) == 3


def test_m0_storage_commit_failure_reuses_all_valid_project_drafts(tmp_path, monkeypatch):
    import sqlite3
    service, supplier, _ = dataset(tmp_path, projects=2, days=1)
    original = service.reports.repo.complete
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("Synthetic commit failure")
    monkeypatch.setattr(service.reports.repo, "complete", unavailable)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    job = service.get_report_job(failure.value.job_id)
    assert job["error"]["code"] == "generation_error" and job["progress"]["stage"] == "save"
    assert job["project_summary"]["written"] == 2 and not service.list_reports()["reports"]
    monkeypatch.setattr(service.reports.repo, "complete", original)
    before = len(supplier.calls)
    report = service.retry_report_job(job["job_id"], wait=True)
    assert len(supplier.calls) == before and len(report["projects"]) == 2
    assert len(service.list_reports()["reports"]) == 1


def test_m0_database_evidence_failure_is_distinct_from_a_model_failure(tmp_path, monkeypatch):
    import sqlite3
    from didwhat import report_v2
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    original = report_v2.capture_input
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("Synthetic evidence read failure")
    monkeypatch.setattr(report_v2, "capture_input", unavailable)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    job = service.get_report_job(failure.value.job_id)
    assert job["error"]["code"] == "generation_error" and not supplier.calls
    assert not service.get_report_diagnostics(job["job_id"])["call_receipts"]
    monkeypatch.setattr(report_v2, "capture_input", original)
    assert service.retry_report_job(job["job_id"], wait=True)["generation"]["calls"] == 2
