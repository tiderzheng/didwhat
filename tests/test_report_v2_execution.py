"""R07: old false tool flags cannot bypass V2 facts/draft/snapshot validation."""
from __future__ import annotations

import json

import pytest

from didwhat import report_freshness, report_versions, reporting
from didwhat.models import NormalizedMessage, NormalizedSession
from didwhat.report_freshness import legacy_semantic_manifest
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from didwhat.session_store import source_identity
from report_fixtures import Supplier, ms
from report_v2_fixtures import ReadObserver, configured


DAY = "2026-12-04"
TS = ms(DAY + "T10:00:00Z")
WEEK = {"date_from": "2026-12-01", "date_to": "2026-12-07", "timezone": "UTC"}


@pytest.fixture(autouse=True)
def isolated_key(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "synthetic-test-only")


def legacy_tool(service, native, output, *, metadata=None, instance="default", extra=()):
    messages = [NormalizedMessage(1, "user", "Run tests", TS),
        NormalizedMessage(2, "tool", output, TS + 1, tool_name="exec_command",
            meta={"event": "tool_result"}), *extra]
    value = NormalizedSession("codex", instance, native, min(m.timestamp_ms for m in messages),
        max(m.timestamp_ms for m in messages), title=native, messages=messages)
    uid, _ = service.store.upsert_session(value, native, native, None)
    sid = source_identity("codex", instance, native)
    # Reproduce old persisted data AFTER current ingestion's correct normalization.
    with service.store.batch() as conn:
        conn.execute("UPDATE source_messages SET is_error=0,meta_json=? WHERE source_id=? AND role='tool'",
            (json.dumps(metadata or {}), sid))
    return uid, sid, service.get_session_detail(uid)["project_id"]


@pytest.mark.parametrize("output,metadata,failed", [
    ("Process exited with code 1\n3 tests failed", {}, True),
    ("Process exited with code 127\nOutput:\nnot found", {}, True),
    ("Exit code: -9\nOutput:\nkilled", {}, True),
    ("Process exited with code 0\nOutput:\nError: example\nProcess exited with code 1", {}, False),
    ("Process exited with code 1\nOutput:\nError: example", {"exit_code": 0}, False),
    ("Tests passed", {"exitCode": "127"}, True),
    ("Process exited with code 0\nOutput:\nexample", {"isError": True}, True),
    (json.dumps({"output": "x" * 6000, "exit_code": 1}), {}, True),
])
def test_a05_legacy_tool_envelopes_are_checked_before_fact_reuse(tmp_path, output, metadata, failed):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier)
    _, sid, pid = legacy_tool(service, "selected", output, metadata=metadata)
    request = {"date": DAY, "timezone": "UTC", "project_ids": [pid], "wait": True}
    if failed:
        with pytest.raises(ReportError, match="No dated reportable facts") as error:
            service.generate_report(**request)
        assert error.value.code == "no_reportable_evidence"
        assert not service.list_reports()["reports"] and not any("facts" in c for c in supplier.calls)
    else:
        report = service.generate_report(**request)
        assert report["projects"][0]["items"][0]["status"] == "completed" and not report["stale"]
        # A verified healthy legacy tool is not reread on the persistent hot path.
        observer = ReadObserver(service.store).install()
        before = len(supplier.calls)
        try:
            service.generate_report(**request)
        finally:
            service.store.connect = observer.original
        assert observer.stats["body_rows"] == 0 and len(supplier.calls) == before
    sent = [e for c in supplier.calls for e in c.get("evidence", []) if e["role"] == "tool"]
    assert sent and all(e["is_error"] is failed and e["can_support_completion"] is not failed for e in sent)
    with service.store.connection() as conn:
        assert bool(conn.execute("SELECT is_error FROM source_messages WHERE source_id=? AND seq=2", (sid,)).fetchone()[0]) is failed


@pytest.mark.parametrize("artifact", ["draft", "snapshot-v2", "snapshot-v1"])
def test_a06_bad_old_draft_and_machine_snapshot_are_invalidated_before_reuse(tmp_path, monkeypatch, artifact):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier)
    _, sid, pid = legacy_tool(service, "old-completion", "Process exited with code 1\n3 tests failed")
    snapshot = None
    # Seed the actual bad artifacts with the old trust-the-flag behavior, not by
    # changing cache keys or weakening any candidate in the repaired execution.
    with monkeypatch.context() as old:
        old.setattr(report_versions, "normalized_execution", lambda conn, row: (False, row["content_version"]))
        old.setattr(reporting, "normalized_execution", lambda conn, row: (False, None))
        old.setattr(report_freshness, "normalized_execution", lambda conn, row: (False, None))
        if artifact != "draft":
            daily = service.generate_report(date=DAY, timezone="UTC", project_ids=[pid], wait=True)
            snapshot = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
            if artifact == "snapshot-v1":
                snapshot["input_manifest"] = legacy_semantic_manifest(service, daily["request"], True)
                with service.store.batch() as conn:
                    conn.execute("UPDATE report_snapshots SET payload_json=? WHERE snapshot_id=?",
                        (json.dumps(snapshot), snapshot["snapshot_id"]))
        bad = service.generate_report(**WEEK, project_ids=[pid], wait=True)
    assert bad["projects"][0]["items"][0]["status"] == "completed"
    bad["generation"].pop("execution_revision", None)
    with service.store.batch() as conn:
        conn.execute("UPDATE reports SET payload_json=? WHERE report_id=?", (json.dumps(bad), bad["report_id"]))
    service.reports.stop()
    service = DidWhatService(service.config)
    service.reports.provider_factory = supplier.provider
    before = len(supplier.calls)
    with pytest.raises(ReportError) as error:
        service.generate_report(**WEEK, project_ids=[pid], wait=True)
    assert error.value.code == "no_reportable_evidence"
    delta = supplier.calls[before:]
    assert sum("evidence" in c for c in delta) == 1 and not any("facts" in c for c in delta)
    assert all(e["is_error"] for c in delta for e in c.get("evidence", []) if e["role"] == "tool")
    saved = service.get_report(bad["report_id"])
    assert saved["stale"] and saved["revision"] == bad["revision"] and saved["content_md"] == bad["content_md"]
    if snapshot:
        assert service.get_snapshot(snapshot["snapshot_id"])["stale"]
    with service.store.connection() as conn:
        assert conn.execute("SELECT is_error FROM source_messages WHERE source_id=? AND seq=2", (sid,)).fetchone()[0] == 1


def test_a05_legacy_repair_is_limited_to_selected_sources_sessions_and_dates(tmp_path):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier)
    _, selected, pid = legacy_tool(service, "selected", "Process exited with code 1\nSELECTED_FAILURE", extra=[
        NormalizedMessage(3, "tool", "Process exited with code 1\nOUT_OF_RANGE", ms("2026-11-30T10:00:00Z"))])
    _, other, _ = legacy_tool(service, "other", "Process exited with code 1\nUNSELECTED_PROJECT")
    _, home, _ = legacy_tool(service, "home", "Process exited with code 1\nUNSELECTED_INSTANCE", instance="home")
    excluded_uid, excluded, _ = legacy_tool(service, "excluded", "Process exited with code 1\nEXCLUDED_SESSION")
    service.set_session_included(excluded_uid, False)
    with pytest.raises(ReportError) as error:
        service.generate_report(date=DAY, timezone="UTC", source="codex:default", project_ids=[pid], wait=True)
    assert error.value.code == "no_reportable_evidence"
    with service.store.connection() as conn:
        flags = {(r["source_id"], r["seq"]): r["is_error"] for r in conn.execute("SELECT source_id,seq,is_error FROM source_messages WHERE role='tool'")}
    assert flags == {(selected, 2): 1, (selected, 3): 0, (other, 2): 0, (home, 2): 0, (excluded, 2): 0}
    actual = json.dumps(supplier.calls)
    assert all(text not in actual for text in ("OUT_OF_RANGE", "UNSELECTED_PROJECT", "UNSELECTED_INSTANCE", "EXCLUDED_SESSION"))


def test_a05_every_long_failed_tool_fragment_keeps_the_full_envelope_flag(tmp_path):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier)
    output = "Process exited with code 1\nOutput:\n" + "untrusted success example " * 400
    _, _, pid = legacy_tool(service, "long-tool", output)
    offset = char_offset = 0
    fragments = []
    while True:
        page = service.get_report_evidence(single_date=DAY, timezone="UTC", project_id=pid,
            max_chars=500, offset=offset, char_offset=char_offset)
        fragments.extend(e for p in page["projects"] for e in p["evidence"] if e["role"] == "tool")
        if not page["has_more"]:
            break
        offset, char_offset = page["next_offset"], page["next_char_offset"]
    assert len(fragments) > 10 and all(e["is_error"] for e in fragments)
    assert "".join(e["content"] for e in fragments) == output
    service.configure_reports(dict(service.reports.settings(), input_chars=4000))
    with pytest.raises(ReportError) as error:
        service.generate_report(date=DAY, timezone="UTC", project_ids=[pid], wait=True)
    assert error.value.code == "no_reportable_evidence"
    sent = [e for c in supplier.calls for e in c.get("evidence", []) if e["role"] == "tool"]
    assert len(sent) > 1 and all(e["is_error"] and not e["can_support_completion"] for e in sent)


def test_a01_current_ingestion_precaches_healthy_tool_checks_across_restart(tmp_path):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier)
    value = NormalizedSession("codex", "default", "healthy", TS, TS, messages=[
        NormalizedMessage(1, "tool", "Process exited with code 0\nOutput:\nTests passed", TS)])
    service.store.upsert_session(value, "healthy", "Healthy", None)
    service.reports.stop()
    service = DidWhatService(service.config)
    service.reports.provider_factory = supplier.provider
    observer = ReadObserver(service.store).install()
    try:
        service.generate_report(date=DAY, timezone="UTC", wait=True)
    finally:
        service.store.connect = observer.original
    assert observer.stats["body_rows"] == 1  # Only the extraction page, no status reparse.


def test_a04_native_metadata_change_invalidates_a_healthy_check_with_the_same_content_version(tmp_path):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier)
    _, sid, pid = legacy_tool(service, "native-status", "Tests passed", metadata={"exit_code": 0})
    first = service.generate_report(date=DAY, timezone="UTC", project_ids=[pid], wait=True)
    with service.store.batch() as conn:
        old_version = conn.execute("SELECT content_version FROM report_message_versions WHERE source_id=? AND seq=2", (sid,)).fetchone()[0]
        conn.execute("UPDATE source_messages SET meta_json=? WHERE source_id=? AND seq=2", (json.dumps({"exit_code": 1}), sid))
    before = len(supplier.calls)
    with pytest.raises(ReportError) as error:
        service.generate_report(date=DAY, timezone="UTC", project_ids=[pid], wait=True)
    assert error.value.code == "no_reportable_evidence"
    assert sum("evidence" in c for c in supplier.calls[before:]) == 1 and not any("facts" in c for c in supplier.calls[before:])
    assert service.get_report(first["report_id"])["stale"]
    with service.store.connection() as conn:
        assert conn.execute("SELECT content_version FROM report_message_versions WHERE source_id=? AND seq=2", (sid,)).fetchone()[0] != old_version


def test_a06_continuation_cannot_restore_a_bad_old_project_checkpoint(tmp_path, monkeypatch):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier, max_calls=3)
    _, _, pid = legacy_tool(service, "A-bad-first", "Process exited with code 1\n3 tests failed")
    value = NormalizedSession("codex", "default", "valid-next", TS - 1, TS - 1, title="Valid", messages=[
        NormalizedMessage(1, "assistant", "VALID_DELIVERY", TS - 1)])
    service.store.upsert_session(value, "valid", "Valid", None)
    with monkeypatch.context() as old:
        old.setattr(report_versions, "normalized_execution", lambda conn, row: (False, row["content_version"]))
        old.setattr(reporting, "normalized_execution", lambda conn, row: (False, None))
        with pytest.raises(ReportError) as failure:
            service.generate_report(**WEEK, wait=True)
    assert failure.value.code == "call_budget"
    partial = service.export_partial_report(failure.value.job_id)
    assert "3 tests failed" in partial["content_md"] and not service.list_reports()["reports"]
    service.reports.stop()
    service = DidWhatService(service.config)
    service.reports.provider_factory = supplier.provider
    service.configure_reports(dict(service.reports.settings(), max_calls=10))
    preview = service.preview_report_resume(failure.value.job_id)
    assert not next(p for p in preview["projects"] if p["project_id"] == pid)["can_reuse_completed"]
    before = len(supplier.calls)
    report = service.retry_report_job(failure.value.job_id, wait=True)
    assert "VALID_DELIVERY" in report["content_md"] and "3 tests failed" not in report["content_md"] and not report["stale"]
    assert len(service.list_reports()["reports"]) == 1
    assert sum("evidence" in c for c in supplier.calls[before:]) == 1 and sum("facts" in c for c in supplier.calls[before:]) == 1
    assert next(p for p in report["project_outcomes"] if p["project_id"] == pid)["state"] == "no_facts"


@pytest.mark.parametrize("manifest_version", [1, 2])
def test_a06_old_bad_report_cannot_be_confirmed_or_rewritten_before_generation(tmp_path, monkeypatch, manifest_version):
    supplier = Supplier()
    service, _ = configured(tmp_path, supplier=supplier)
    _, _, pid = legacy_tool(service, "old-daily", "Process exited with code 1\n3 tests failed")
    with monkeypatch.context() as old:
        old.setattr(report_versions, "normalized_execution", lambda conn, row: (False, row["content_version"]))
        old.setattr(reporting, "normalized_execution", lambda conn, row: (False, None))
        old.setattr(report_freshness, "normalized_execution", lambda conn, row: (False, None))
        bad = service.generate_report(date=DAY, timezone="UTC", project_ids=[pid], wait=True)
        bad["generation"].pop("execution_revision", None)
        if manifest_version == 1:
            bad["generation"].pop("engine", None)
            bad["period_manifest"] = legacy_semantic_manifest(service, bad["request"])
            bad["day_manifests"][pid + ":" + DAY] = legacy_semantic_manifest(service, bad["request"], True)
        with service.store.batch() as conn:
            conn.execute("UPDATE reports SET payload_json=? WHERE report_id=?", (json.dumps(bad), bad["report_id"]))
    service.reports.stop()
    service = DidWhatService(service.config)
    service.reports.provider_factory = supplier.provider
    before = len(supplier.calls)
    read = service.get_report(bad["report_id"])
    assert read["stale"] and read["content_md"] == bad["content_md"] and read["revision"] == bad["revision"]
    with pytest.raises(ReportError) as confirm:
        service.save_snapshot(bad["report_id"], bad["revision"])
    assert confirm.value.code == "stale_input"
    with pytest.raises(ReportError) as rewrite:
        service.rewrite_report(bad["report_id"], pid, bad["revision"], wait=True)
    assert rewrite.value.code == "revision_conflict"
    assert len(supplier.calls) == before and not service.list_snapshots()["snapshots"]
    assert len(service.list_report_jobs()["jobs"]) == 1
