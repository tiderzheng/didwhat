from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from report_fixtures import Supplier, ms
from report_v2_fixtures import CompleteSupplier, ReadObserver, dataset


WEEK = {"date_from": "2026-12-01", "date_to": "2026-12-07", "timezone": "UTC"}


@pytest.fixture(autouse=True)
def isolated_key(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "synthetic-test-only")


def test_a01_hot_restart_style_and_single_day_increment(tmp_path):
    service, supplier, values = dataset(tmp_path)
    first = service.generate_report(**WEEK, wait=True)
    assert len(first["projects"]) == 4
    assert sum("evidence" in c for c in supplier.calls) == 28
    assert sum("facts" in c for c in supplier.calls) == 4
    service.reports.stop()
    service = DidWhatService(service.config)
    service.reports.provider_factory = supplier.provider
    before = len(supplier.calls)
    observer = ReadObserver(service.store).install()
    second = service.generate_report(**WEEK, wait=True)
    service.store.connect = observer.original
    assert len(supplier.calls) == before and observer.stats["body_rows"] == 0
    assert second["report_id"] != first["report_id"] and second["generation"]["writing_cache_hits"] == 4
    service.generate_report(**WEEK, style="tech", wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0
    assert sum("facts" in c for c in supplier.calls[before:]) == 4
    before = len(supplier.calls)
    uid, value = values[0]
    value.messages.append(NormalizedMessage(8, "assistant", "P0 Friday NEW_ONLY", ms("2026-12-05T11:00:00Z")))
    service.store.upsert_session(value, "v2-p0", "P0", None)
    changed = service.generate_report(**WEEK, wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 1
    assert sum("facts" in c for c in supplier.calls[before:]) == 1
    assert "NEW_ONLY" in changed["content_md"] and len(changed["projects"]) == 4


def test_a04_new_active_day_only_extracts_its_new_material_after_restart(tmp_path):
    service, supplier, values = dataset(tmp_path, projects=8, days=1)
    original = service.generate_report(**WEEK, wait=True)
    service.reports.stop()
    service = DidWhatService(service.config)
    service.reports.provider_factory = supplier.provider
    _, value = values[0]
    value.messages.append(NormalizedMessage(2, "assistant", "P0 NEW_ACTIVE_DAY verified", ms("2026-12-05T10:00:00Z")))
    service.store.upsert_session(value, "v2-p0", "P0", None)
    before = len(supplier.calls)
    preview = service.preflight_report(**WEEK)
    assert preview["active_project_days"] == 9 and len(supplier.calls) == before
    observer = ReadObserver(service.store).install()
    try:
        current = service.generate_report(**WEEK, wait=True)
    finally:
        service.store.connect = observer.original
    delta = supplier.calls[before:]
    assert sum("evidence" in c for c in delta) == 1 and sum("facts" in c for c in delta) == 1
    assert [e["content"] for c in delta for e in c.get("evidence", [])] == ["P0 NEW_ACTIVE_DAY verified"]
    assert observer.stats["body_rows"] == 1 and current["generation"]["writing_cache_hits"] == 7
    assert len(current["projects"]) == 8 and "NEW_ACTIVE_DAY" in current["content_md"]
    assert service.get_report(original["report_id"])["stale"] and not current["stale"]


def test_a02_eight_projects_seven_readable_then_only_one_written(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=8, days=1, supplier=Supplier(), max_calls=15)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "call_budget"
    job = service.get_report_job(failure.value.job_id)
    assert job["state"] == "failed" and job["report_id"] is None and job["partial_available"]
    partial = service.export_partial_report(job["job_id"])
    assert "已成稿 7 / 8" in partial["content_md"] and len(partial["missing_projects"]) == 1
    assert not partial["can_confirm"] and not service.list_reports()["reports"]
    before = len(supplier.calls)
    service.reports.stop()
    service = DidWhatService(service.config)
    service.reports.provider_factory = supplier.provider
    service.configure_reports(dict(service.reports.settings(), max_calls=20))
    preview = service.preview_report_resume(job["job_id"])
    assert preview["history_calls"] == 15 and sum(p["can_reuse_completed"] for p in preview["projects"]) == 7
    report = service.retry_report_job(job["job_id"], wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0
    assert sum("facts" in c for c in supplier.calls[before:]) == 1
    assert len({p["project_id"] for p in report["projects"]}) == 8
    assert len(service.list_reports()["reports"]) == 1
    again = service.retry_report_job(job["job_id"], wait=True)
    assert again["report_id"] == report["report_id"] and len(service.list_reports()["reports"]) == 1
    assert len(supplier.calls) - before == 1
    assert not service.preview_report_resume(job["job_id"])["can_resume"]


def test_a02_replayed_retry_returns_the_existing_queued_continuation(tmp_path, monkeypatch):
    service, supplier, _ = dataset(tmp_path, projects=2, days=1, max_calls=2)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    service.configure_reports(dict(service.reports.settings(), max_calls=10))
    monkeypatch.setattr(service.reports, "start", lambda: None)
    first = service.retry_report_job(failure.value.job_id)
    second = service.retry_report_job(failure.value.job_id)
    assert second["job_id"] == first["job_id"] and len(service.list_report_jobs()["jobs"]) == 2
    assert service.reports.wait(first["job_id"])["report_type"] == "weekly"
    assert len(service.list_reports()["reports"]) == 1


def test_a03_project_failure_keeps_others_and_local_retry(tmp_path):
    supplier = CompleteSupplier()
    supplier.fail_projects = {"P2"}
    service, _, _ = dataset(tmp_path, projects=4, days=1, supplier=supplier, concurrency=2)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    job = service.get_report_job(failure.value.job_id)
    assert job["partial_available"] and job["project_summary"]["written"] == 3
    partial = service.export_partial_report(job["job_id"])
    assert [p["project_name"] for p in partial["missing_projects"]] == ["P2"]
    before = len(supplier.calls)
    supplier.fail_projects.clear()
    pid = partial["missing_projects"][0]["project_id"]
    report = service.retry_report_job(job["job_id"], project_ids=[pid], wait=True)
    assert len(report["projects"]) == 4
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0
    assert [c["project_name"] for c in supplier.calls[before:]] == ["P2"]


def test_a01_r12_body_rows_are_linear_and_hot_read_zero(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=8, days=1)
    observer = ReadObserver(service.store).install()
    service.generate_report(**WEEK, wait=True)
    assert observer.stats["source_body_stat_queries"] == 0
    assert observer.stats["body_rows"] == 8
    before = dict(observer.stats)
    calls = len(supplier.calls)
    service.generate_report(**WEEK, wait=True)
    assert observer.stats["body_rows"] == before["body_rows"] and len(supplier.calls) == calls


def test_a10_complete_outcomes_are_not_limited_to_the_first_project_page(tmp_path):
    from didwhat.report_models import normalize_request
    from didwhat.report_v2_repository import ReportV2Repository
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    job = service.reports.repo.enqueue("generate", normalize_request(WEEK), service.reports.settings())
    with service.store.batch() as conn:
        conn.executemany("INSERT INTO report_project_results VALUES (?,?,?,'material_gap','',NULL,NULL,NULL,0)",
            [(job["job_id"], f"{i:032x}", f"Synthetic P{i}") for i in range(105)])
    repo = ReportV2Repository(service.reports.repo)
    assert len(repo.project_page(job["job_id"])["projects"]) == 100
    outcomes = repo.project_outcomes(job["job_id"])
    assert len(outcomes) == 105 and all(p["state"] == "material_gap" for p in outcomes)
    assert not supplier.calls


@pytest.mark.parametrize("mode", ["budget", "hard_exit"])
def test_a02_real_process_restart_only_finishes_missing_project(tmp_path, mode):
    worker = Path(__file__).with_name("report_v2_process.py")
    def run(action):
        return subprocess.run([sys.executable, str(worker), action, str(tmp_path), mode], capture_output=True, text=True, encoding="utf-8", timeout=40)
    first = run("seed")
    if mode == "budget":
        assert first.returncode == 0, first.stderr
        result = json.loads(first.stdout)
        assert result["written"] == 7 and result["extract_calls"] == 8 and result["write_calls"] == 7
    else:
        assert first.returncode == 73, first.stderr
    second = run("resume")
    assert second.returncode == 0, second.stderr
    result = json.loads(second.stdout)
    assert result["extract_calls"] == 0 and result["write_calls"] == 1
    assert result["projects"] == 8 and result["reports"] == 1
    third = run("repeat")
    assert third.returncode == 0, third.stderr
    repeated = json.loads(third.stdout)
    assert repeated["extract_calls"] == repeated["write_calls"] == 0
    assert repeated["projects"] == 8 and repeated["reports"] == 2  # An independent new request, not another report in the failed chain.
