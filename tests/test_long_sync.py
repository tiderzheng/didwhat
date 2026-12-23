from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import didwhat.sync as sync_module
from didwhat.adapters.base import BaseAdapter
from didwhat.config import DidWhatConfig
from didwhat.models import NormalizedMessage, NormalizedSession, SourceDescriptor
from didwhat.report_models import ReportError, normalize_request
from didwhat.report_repository import now_ms
from didwhat.service import DidWhatService
from report_fixtures import ms, seeded


def session(native):
    timestamp = ms("2026-12-08T10:00:00Z")
    return NormalizedSession("pi", "default", native, timestamp, timestamp + 1,
        title=native, messages=[NormalizedMessage(1, "assistant", native + " delivered", timestamp)])


def blocked_source(service, monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)

    class SlowAdapter(BaseAdapter):
        def collect(self, get_cursor, set_cursor, full_sync=False):
            entered.set()
            assert release.wait(5)
            yield session("long-sync")
            self.acknowledge(set_cursor, "item", 1, 1, 1, "revision")

    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync_module, "create_adapter", lambda descriptor: SlowAdapter(descriptor))
    monkeypatch.setattr("didwhat.report_recovery.discover_sources", lambda _: [desc])
    return entered, release


def test_sync_outlives_two_lease_windows_without_blocking_heartbeat_or_losing_ownership(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    service.reports.lease_ttl_ms = 600
    entered, release = blocked_source(service, monkeypatch, tmp_path)
    competitor = DidWhatService(service.config)
    competitor.reports.provider_factory = supplier.provider
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            first = pool.submit(service.generate_report, date="2026-12-08", timezone="UTC", sync_before=True, wait=True)
            assert entered.wait(3)
            active = service.reports._active
            time.sleep(1.35)
            job = service.get_report_job(active)
            assert job["state"] == "running" and job["progress"]["stage"] == "sync"
            assert job["progress"]["heartbeat_at_ms"] > job["created_at_ms"] + 600
            with competitor.store.connection() as conn:
                lease = conn.execute("SELECT * FROM report_runtime_leases").fetchone()
                assert lease["owner"] == service.reports.owner and lease["expires_at_ms"] > now_ms()
            second = pool.submit(competitor.generate_report, date="2026-12-09", timezone="UTC", wait=True)
            time.sleep(0.15)
            assert not second.done() and not supplier.calls
            release.set()
            assert "Day one" in first.result(timeout=5)["content_md"]
            assert "Day two" in second.result(timeout=5)["content_md"]
            completed = service.get_report_job(active)
            assert completed["progress"]["sync_checkpoint"] and completed["runtime"]["capabilities"]["independent_heartbeat"]
        finally:
            release.set(); service.reports.stop(); competitor.reports.stop()


@pytest.mark.parametrize("control,code,state", [("cancel", "cancelled", "cancelled"),
    ("ownership", "worker_lease_lost", "interrupted"), ("consent", "outbound_disabled", "failed")])
def test_cancel_loss_or_revocation_during_sync_prevents_source_item_and_model_writes(control, code, state, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    service.reports.lease_ttl_ms = 600
    entered, release = blocked_source(service, monkeypatch, tmp_path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            future = pool.submit(service.generate_report, date="2026-12-08", timezone="UTC", sync_before=True, wait=True)
            assert entered.wait(3)
            job_id = service.reports._active
            if control == "cancel":
                service.cancel_report_job(job_id)
            elif control == "consent":
                service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
            else:
                with service.store.batch() as conn:
                    conn.execute("UPDATE report_runtime_leases SET owner='rival'")
            release.set()
            with pytest.raises(ReportError) as failure:
                future.result(timeout=5)
            assert failure.value.code == code and service.get_report_job(job_id)["state"] == state
            assert not supplier.calls and not service.list_reports()["reports"]
            with service.store.connection() as conn:
                assert conn.execute("SELECT count(*) FROM session_provenance WHERE native_session_id='long-sync'").fetchone()[0] == 0
        finally:
            release.set(); service.reports.stop()


def test_heartbeat_waiting_for_writer_renews_from_current_time_and_keeps_checkpoints(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    repo, owner = service.reports.repo, service.reports.owner
    job = repo.enqueue("generate", normalize_request({"date": "2026-12-08"}), service.reports.settings())
    assert repo.acquire_lease(owner, 1200) and repo.claim(owner, job["job_id"])
    repo.progress(job["job_id"], owner, {"sync_checkpoint": {"completed_at_ms": 1}, "stage": "sync"}, 1200)
    ready, release = threading.Event(), threading.Event()

    def writer():
        with service.store.batch():
            ready.set(); assert release.wait(3)

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            held = pool.submit(writer); assert ready.wait(3)
            heartbeat = pool.submit(repo.heartbeat, job["job_id"], owner, 1200)
            time.sleep(0.2); assert not heartbeat.done()
            release.set(); held.result(timeout=3); heartbeat.result(timeout=3)
        finally:
            release.set()
    repo.progress(job["job_id"], owner, {"stage": "extract"}, 1200)
    assert repo.job(job["job_id"])["progress"]["sync_checkpoint"] == {"completed_at_ms": 1}
    with service.store.connection() as conn:
        assert conn.execute("SELECT expires_at_ms FROM report_runtime_leases").fetchone()[0] - now_ms() > 1000
    repo.release_lease(owner)


def prepared_retry(service, supplier, monkeypatch, tmp_path):
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)
    monkeypatch.setattr("didwhat.report_recovery.discover_sources", lambda _: [desc])
    calls = []

    def sync(**kwargs):
        calls.append(kwargs)
        service.store.upsert_source_status(desc, "ok")
        return {"ok": True, "sources": []}

    monkeypatch.setattr(service, "sync", sync)
    supplier.bad_citation = True
    with pytest.raises(ReportError):
        service.generate_report(date="2026-12-08", timezone="UTC", sync_before=True, wait=True)
    original = service.list_report_jobs()["jobs"][0]
    assert original["progress"]["sync_checkpoint"] and len(calls) == 1
    supplier.bad_citation = False
    return original, desc, calls


def test_explicit_retry_reuses_completed_sync_and_keeps_original_sync_intent(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    original, _, calls = prepared_retry(service, supplier, monkeypatch, tmp_path)
    report = service.retry_report_job(original["job_id"], wait=True)
    assert len(calls) == 1 and "Day one" in report["content_md"] and report["request"]["sync_before"]
    retried = service.list_report_jobs()["jobs"][0]
    assert retried["progress"]["sync_reused"] and retried["progress"]["retry_of"] == original["job_id"]
    assert original["recovery"]["resume_stage"] == "validate_sync"


@pytest.mark.parametrize("change", ["status", "cursor", "config"])
def test_changed_sync_checkpoint_is_rescanned_on_explicit_retry(change, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    original, desc, calls = prepared_retry(service, supplier, monkeypatch, tmp_path)
    if change == "status":
        service.store.upsert_source_status(desc, "error", "Source changed")
    elif change == "cursor":
        with service.store.batch():
            service.store.set_cursor("pi", "changed", 1, 1, 1)
            service.store.set_revision("pi", "changed", "new")
    else:
        desc.path = str(tmp_path / "moved")
    service.retry_report_job(original["job_id"], wait=True)
    assert len(calls) == 2 and not service.list_report_jobs()["jobs"][0]["progress"]["sync_reused"]


def test_legacy_job_without_checkpoint_preserves_its_original_sync_behavior(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(service, "sync", lambda **kwargs: calls.append(kwargs) or {"ok": True, "sources": []})
    job = service.reports.repo.enqueue("generate", normalize_request({"date": "2026-12-08", "timezone": "UTC", "sync_before": True}), service.reports.settings())
    with service.store.batch() as conn:
        conn.execute("UPDATE report_jobs SET state='interrupted',error_code='worker_lease_lost',error_message='Legacy interruption' WHERE job_id=?", (job["job_id"],))
    assert "Day one" in service.retry_report_job(job["job_id"], wait=True)["content_md"] and len(calls) == 1


def test_failed_item_rolls_back_its_messages_and_cursor_but_keeps_previous_item(tmp_path, monkeypatch):
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)

    class Items(BaseAdapter):
        def collect(self, get_cursor, set_cursor, full_sync=False):
            for key in ("first", "second"):
                if not self.unchanged(key, key, full_sync):
                    yield session(key)
                    self.acknowledge(set_cursor, key, 1, 1, 1, key)

    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync_module, "create_adapter", lambda d: Items(d))
    write_revision = service.store.set_revision

    def fail_second(source, item, revision):
        write_revision(source, item, revision)
        if item == "second":
            raise RuntimeError("Failure after data and cursor writes")

    monkeypatch.setattr(service.store, "set_revision", fail_second)
    result = service.sync()
    assert result["status"] == "partial" and result["total_upserted"] == 1
    assert result["sources"][0]["attempted_upserted"] == 2
    assert service.store.get_cursor("pi", "first") == (1, 1, 1) and service.store.get_revision("pi", "first") == "first"
    assert service.store.get_cursor("pi", "second") is None
    assert service.query_sessions()["total"] == 1
    assert "pi" in service.get_report_evidence(single_date="2026-12-08")["source_sync_errors"]
    monkeypatch.setattr(service.store, "set_revision", write_revision)
    repeated = service.sync()
    assert repeated["ok"] and repeated["total_upserted"] == 1 and repeated["sources"][0]["skipped_items"] == 1
    assert service.query_sessions()["total"] == 2


@pytest.mark.parametrize("raises", [False, True])
def test_adapter_iterator_contract_and_immediate_collection_errors_remain_usable(raises, tmp_path, monkeypatch):
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)

    class PlainIterator(BaseAdapter):
        def collect(self, get_cursor, set_cursor, full_sync=False):
            if raises:
                raise RuntimeError("Immediate read failure")
            return iter([session("plain-iterator")])

    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync_module, "create_adapter", lambda d: PlainIterator(d))
    result = service.sync()
    assert result["ok"] is not raises
    assert result["total_upserted"] == (0 if raises else 1)
    if raises:
        assert "Immediate read failure" in result["sources"][0]["error"]


def test_heartbeat_does_not_revive_expired_ownership(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    repo, owner = service.reports.repo, service.reports.owner
    job = repo.enqueue("generate", normalize_request({"date": "2026-12-08"}), service.reports.settings())
    assert repo.acquire_lease(owner, 10000) and repo.claim(owner, job["job_id"])
    with service.store.batch() as conn:
        conn.execute("UPDATE report_runtime_leases SET expires_at_ms=0")
    with pytest.raises(ReportError) as failure:
        repo.heartbeat(job["job_id"], owner, 10000)
    assert failure.value.code == "worker_lease_lost" and not supplier.calls
    with service.store.connection() as conn:
        assert conn.execute("SELECT expires_at_ms FROM report_runtime_leases").fetchone()[0] == 0
    repo.release_lease(owner)


def test_bulk_source_writes_renew_the_lease_inside_the_writer_transaction(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    clock = [100000]
    monkeypatch.setattr("didwhat.report_repository.now_ms", lambda: clock[0])
    service.reports.lease_ttl_ms = 150
    desc = SourceDescriptor("pi", "pi", "default", "Pi", str(tmp_path), True)
    class Bulk(BaseAdapter):
        def collect(self, get_cursor, set_cursor, full_sync=False):
            for index in range(4):
                yield session(f"bulk-{index}")
            self.acknowledge(set_cursor, "bulk", 1, 1, 1, "bulk-revision")
    monkeypatch.setattr(sync_module, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync_module, "create_adapter", lambda d: Bulk(d))
    monkeypatch.setattr("didwhat.report_recovery.discover_sources", lambda _: [desc])
    original = service.store.upsert_session
    def slow_write(value, *args, **kwargs):
        result = original(value, *args, **kwargs)
        clock[0] += 100
        return result
    monkeypatch.setattr(service.store, "upsert_session", slow_write)
    report = service.generate_report(date="2026-12-08", timezone="UTC", sync_before=True, wait=True)
    assert "Day one" in report["content_md"] and clock[0] == 100400
    job = service.list_report_jobs()["jobs"][0]
    assert job["state"] == "succeeded" and job["progress"]["heartbeat_at_ms"] == clock[0]
    assert service.store.get_revision("pi", "bulk") == "bulk-revision"
