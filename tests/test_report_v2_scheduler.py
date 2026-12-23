from __future__ import annotations

import json
import threading

import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_background import enqueue_preprocessing, schedule_preprocessing
from didwhat.report_models import ReportError, normalize_request, normalize_settings
from report_fixtures import ms, put
from report_v2_fixtures import CompleteSupplier, ReadObserver, configured, dataset


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "synthetic-test-only")


WEEK = {"date_from": "2026-12-01", "date_to": "2026-12-07", "timezone": "UTC"}


def test_a05_background_and_fallback_are_off_by_default(tmp_path, monkeypatch):
    service, supplier, _ = dataset(tmp_path)
    settings = normalize_settings({})
    assert not any(settings["preprocessing"][n] for n in ("after_sync", "idle", "daily_summary", "weekly_summary", "history_backfill"))
    monkeypatch.setattr("didwhat.service.run_sync", lambda *args, **kwargs: [])
    service.reports.start()
    try:
        service.sync()
        assert schedule_preprocessing(service.reports, after_sync=True) is None
        assert not supplier.calls and not service.list_report_jobs()["jobs"]
    finally:
        service.reports.stop()


def test_a05_changing_background_budget_does_not_restart_a_cancelled_task(tmp_path, monkeypatch):
    from types import SimpleNamespace
    service, supplier, values = dataset(tmp_path, projects=1, days=1)
    pid = service.get_session_detail(values[0][0])["project_id"]
    service.configure_reports(dict(service.reports.settings(), preprocessing={"idle": True, "project_ids": [pid], "timezone": "UTC"}))
    monkeypatch.setattr(service.reports, "_thread", SimpleNamespace(is_alive=lambda: True))
    first = schedule_preprocessing(service.reports)
    service.cancel_report_job(first["job_id"])
    service.configure_reports(dict(service.reports.settings(), preprocessing=dict(service.reports.settings()["preprocessing"], daily_max_calls=200, concurrency=2)))
    service.reports._preprocess_next_at = 0
    repeated = schedule_preprocessing(service.reports)
    assert repeated["job_id"] == first["job_id"] and repeated["state"] == "cancelled"
    assert len(service.list_report_jobs()["jobs"]) == 1 and not supplier.calls


def test_a05_disabling_backfill_with_idle_still_enabled_revokes_its_dates(tmp_path, monkeypatch):
    service, supplier, values = dataset(tmp_path, projects=1, days=1)
    pid = service.get_session_detail(values[0][0])["project_id"]
    service.configure_reports(dict(service.reports.settings(), preprocessing={"history_backfill": True, "project_ids": [pid],
        "timezone": "UTC", "date_from": WEEK["date_from"], "date_to": WEEK["date_to"]}))
    monkeypatch.setattr(service.reports, "start", lambda: None)
    job = enqueue_preprocessing(service.reports, dict(WEEK, project_ids=[pid]), background=True)
    service.configure_reports(dict(service.reports.settings(), preprocessing=dict(service.reports.settings()["preprocessing"], history_backfill=False, idle=True)))
    assert service.reports._run_next(job["job_id"])
    assert service.get_report_job(job["job_id"])["error"]["code"] == "preprocessing_scope_changed"
    assert not supplier.calls


def test_a08_background_budget_lowered_after_reservation_is_rechecked_before_send(tmp_path, monkeypatch):
    from didwhat.report_models import local_now
    from didwhat.report_v2 import V2Pipeline
    service, supplier = configured(tmp_path, concurrency=2)
    day = local_now("UTC").date().isoformat()
    ids = []
    for p in range(2):
        uid, _ = put(service, f"budget-{p}", [NormalizedMessage(1, "assistant", "Verified", ms(day + "T10:00:00Z"))], f"P{p}", f"budget-p{p}")
        ids.append(service.get_session_detail(uid)["project_id"])
    service.configure_reports(dict(service.reports.settings(), preprocessing={"idle": True, "project_ids": ids, "timezone": "UTC", "daily_max_calls": 4, "concurrency": 2}))
    barrier = threading.Barrier(2)
    sent = V2Pipeline.sent_call
    def lower(self, number):
        barrier.wait(timeout=10)
        service.configure_reports(dict(service.reports.settings(), preprocessing=dict(service.reports.settings()["preprocessing"], daily_max_calls=1)))
        return sent(self, number)
    monkeypatch.setattr(V2Pipeline, "sent_call", lower)
    with pytest.raises(ReportError) as failed:
        enqueue_preprocessing(service.reports, {"date": day, "timezone": "UTC", "project_ids": ids}, background=True, wait=True)
    assert failed.value.code == "call_budget" and len(supplier.calls) <= 1
    status = service.get_report_preprocessing()
    assert status["daily_calls"] == len(supplier.calls) and status["daily_reserved"] == 0


def test_a01_explicit_preparation_does_not_publish_or_confirm(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=2)
    prepared = service.preprocess_report(**WEEK, wait=True)
    assert prepared["preprocessed"] and prepared["report_id"] is None
    assert sum("evidence" in c for c in supplier.calls) == 14 and not any("facts" in c for c in supplier.calls)
    assert not service.list_reports()["reports"] and not service.list_snapshots()["snapshots"]
    before = len(supplier.calls)
    observer = ReadObserver(service.store).install()
    report = service.generate_report(**WEEK, wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0 and sum("facts" in c for c in supplier.calls[before:]) == 2
    assert observer.stats["body_rows"] == 0 and report["generation"]["period_summary_hits"] == 4


def test_a08_concurrent_validation_retries_do_not_exceed_budget(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=8, days=1, max_calls=5, concurrency=3)
    import httpx
    requests = []
    lock = threading.Lock()
    def bad(request):
        with lock:
            requests.append(request.read())
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"facts":'}}]})
    supplier.transport = httpx.MockTransport(bad)
    with pytest.raises(ReportError):
        service.generate_report(**WEEK, wait=True)
    assert len(requests) <= 5
    with service.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM report_call_reservations WHERE state IN ('sent','finished','uncertain')").fetchone()[0] == len(requests)


def test_a05_permission_withdrawal_and_empty_selection_send_nothing(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=2, days=1)
    for function in (service.generate_report, service.preflight_report, service.preprocess_report):
        with pytest.raises(ReportError):
            function(**WEEK, project_ids=[])
    assert not supplier.calls
    def close():
        service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
    supplier.on_request = close
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "outbound_disabled" and len(supplier.calls) == 1


def test_a08_pause_cancel_and_new_destination_need_explicit_continue(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=2, days=1)
    called = []
    def pause_once():
        if not called:
            called.append(service.pause_report_job(service.reports._active))
    supplier.on_request = pause_once
    with pytest.raises(ReportError) as failure:
        service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "paused" and service.get_report_job(failure.value.job_id)["state"] == "interrupted"
    supplier.on_request = None
    before = len(supplier.calls)
    service.configure_reports(dict(service.reports.settings(), base_url="https://new-destination.invalid/v1"))
    preview = service.preview_report_resume(failure.value.job_id)
    assert preview["destination_confirmation_required"]
    with pytest.raises(ReportError) as denied:
        service.retry_report_job(failure.value.job_id, wait=True)
    assert denied.value.code == "destination_confirmation_required" and len(supplier.calls) == before
    service.retry_report_job(failure.value.job_id, approve_destination_change=True, wait=True)


def test_a08_background_yields_same_job_without_resetting_budget(tmp_path):
    from datetime import datetime
    service, supplier = configured(tmp_path)
    from didwhat.report_models import local_now
    day = local_now("UTC").date().isoformat()
    uid, _ = put(service, "one", [NormalizedMessage(1, "assistant", "One verified", ms(day + "T10:00:00Z"))])
    put(service, "two", [NormalizedMessage(1, "assistant", "Two verified", ms(day + "T11:00:00Z"))])
    pid = service.get_session_detail(uid)["project_id"]
    service.configure_reports(dict(service.reports.settings(), preprocessing={"idle": True, "project_ids": [pid], "timezone": "UTC", "daily_max_calls": 2}))
    raw = {"date": day, "timezone": "UTC", "project_ids": [pid]}
    request = normalize_request(raw)
    background = service.reports.repo.enqueue("preprocess", dict(request, _background=True), service.reports.settings())
    foreground = []
    def queue_foreground_once():
        if not foreground:
            foreground.append(service.reports.repo.enqueue("generate", request, service.reports.settings()))
    supplier.on_request = queue_foreground_once
    assert service.reports._run_next(background["job_id"])
    assert service.get_report_job(background["job_id"])["state"] == "queued"
    assert service.get_report_job(background["job_id"])["progress"]["calls"] == 1
    supplier.on_request = None
    assert service.reports._run_next()
    assert service.get_report_job(foreground[0]["job_id"])["state"] == "succeeded"
    assert service.reports._run_next(background["job_id"])
    assert service.get_report_job(background["job_id"])["state"] == "succeeded"
    with service.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM report_call_reservations WHERE job_id=?", (background["job_id"],)).fetchone()[0] == 1


def test_a04_model_style_name_order_and_inclusion_invalidation(tmp_path):
    service, supplier, values = dataset(tmp_path, projects=2, days=1)
    first = service.generate_report(**WEEK, wait=True)
    ids = [p["project_id"] for p in first["projects"]]
    before = len(supplier.calls)
    ordered = service.generate_report(**WEEK, project_order=list(reversed(ids)), wait=True)
    assert [p["project_id"] for p in ordered["projects"]] == list(reversed(ids)) and len(supplier.calls) == before
    service.rename_project("P0", "Renamed", next(p["project_id"] for p in first["projects"] if p["project_name"] == "P0"))
    renamed = service.generate_report(**WEEK, wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0 and sum("facts" in c for c in supplier.calls[before:]) == 1
    before = len(supplier.calls)
    service.configure_reports(dict(service.reports.settings(), writing_model="write-new", max_calls=80, concurrency=2))
    service.generate_report(**WEEK, style="tech", wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0 and sum("facts" in c for c in supplier.calls[before:]) == 2
    before = len(supplier.calls)
    service.configure_reports(dict(service.reports.settings(), extraction_model="extract-new"))
    service.generate_report(**WEEK, style="tech", wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 2
    before = len(supplier.calls)
    service.set_session_included(values[0][0], False)
    excluded = service.generate_report(**WEEK, style="tech", wait=True)
    assert [p["project_name"] for p in excluded["projects"]] == ["P1"] and len(supplier.calls) == before


def test_a04_structured_fact_versions_and_reverse_dependencies(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    report = service.generate_report(**WEEK, wait=True)
    with service.store.connection() as conn:
        key = conn.execute("SELECT cache_key FROM report_materials WHERE kind='facts'").fetchone()[0]
    facts = service.get_report_facts(report["projects"][0]["project_id"], key)
    assert facts["total"] == 1 and facts["facts"][0]["references"][0]["content_version"]
    dependents = service.get_report_dependents(key)["dependents"]
    assert any(k.startswith("period:") for k in dependents) and any(k.startswith("draft:") for k in dependents)


def test_a04_scope_is_rechecked_before_reusing_retained_facts(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    service.generate_report(**WEEK, wait=True)
    before = len(supplier.calls)
    narrowed = service.generate_report(**WEEK, source="codex:default", search="verified", wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0
    assert sum("facts" in c for c in supplier.calls[before:]) == 1
    assert all(r["source_id"].startswith('["codex","default",') for p in narrowed["projects"] for i in p["items"] for r in i["references"])


def test_a04_changed_selected_context_invalidates_facts_and_draft_but_not_confirmed_evidence(tmp_path):
    service, supplier, values = dataset(tmp_path, projects=1, days=1)
    first = service.generate_report(**WEEK, wait=True)
    daily = service.generate_report(date="2026-12-04", timezone="UTC", wait=True)
    snapshot = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    uid, value = values[0]
    before = len(supplier.calls)
    value.title = "UPDATED_SELECTED_CONTEXT"
    service.store.upsert_session(value, "v2-p0", "P0", None)
    assert service.get_report(first["report_id"])["stale"]
    assert not service.get_snapshot(snapshot["snapshot_id"])["stale"]
    # Human-confirmed evidence remains authoritative and needs no re-extraction.
    service.generate_report(**WEEK, wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0
    with service.store.batch() as conn:
        conn.execute("DELETE FROM report_snapshots")
    before = len(supplier.calls)
    service.generate_report(**WEEK, wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 1
    assert "UPDATED_SELECTED_CONTEXT" in json.dumps(supplier.calls[before:])


def test_a10_preprocessing_queue_is_filtered_before_pagination(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    request = normalize_request(WEEK)
    prepared = service.reports.repo.enqueue("preprocess", request, service.reports.settings())
    for _ in range(105):
        service.reports.repo.enqueue("generate", request, service.reports.settings())
    status = service.get_report_preprocessing()
    assert status["total"] == 1 and status["jobs"][0]["job_id"] == prepared["job_id"]
    assert status["jobs"][0]["selection"]["date_from"] == WEEK["date_from"]
    assert not supplier.calls


def test_a08_rate_limit_reduces_shared_dispatch_without_exceeding_budget(tmp_path, monkeypatch):
    import httpx
    service, supplier, _ = dataset(tmp_path, projects=4, days=1, concurrency=3, max_calls=9)
    original = supplier.handle
    attempts = []
    lock = threading.Lock()
    def handle(request):
        with lock:
            attempts.append(json.loads(request.read()))
            first = len(attempts) == 1
        if first:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "Synthetic rate limit"}})
        return original(request)
    supplier.transport = httpx.MockTransport(handle)
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)
    report = service.generate_report(**WEEK, wait=True)
    assert report["generation"]["provider_retries"] == 1
    assert report["generation"]["rate_limit_concurrency_reductions"] == 1
    assert len(attempts) == report["generation"]["calls"] == 9 and len(report["projects"]) == 4


def test_a08_writer_fragments_retain_every_field_and_unicode_tail():
    from didwhat.report_fact_packets import writer_fragments
    from didwhat.report_prompts import WRITER_SCHEMA
    fact = {"fact_id": "F1", "status": "blocked", "title": "Long fact", "modules": [],
        "work": "工作🧪" * 900, "result": "结果" * 800 + "RESULT_TAIL", "difficulty": "难点" * 700 + "BLOCKED_TAIL"}
    request = normalize_request(WEEK)
    fragments = list(writer_fragments([fact], {"project_name": "P0"}, request, 3500, WRITER_SCHEMA))
    labels = {"work": "工作片段：", "result": "结果片段：", "difficulty": "难点片段："}
    for field, label in labels.items():
        selected = sorted((f for f in fragments if f["fragment_field"] == field), key=lambda f: f["fragment_offset"])
        assert "".join(f["work"].removeprefix(label) for f in selected) == fact[field]
    assert all(f["status"] == "blocked" and f["original_fact_id"] == "F1" for f in fragments)
