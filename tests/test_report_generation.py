from __future__ import annotations

import pytest

from didwhat.models import NormalizedMessage, SourceDescriptor
from didwhat.report_models import ReportError
from report_fixtures import ms, put, seeded


def test_daily_generation_is_cited_included_date_scoped_and_cached(tmp_path, monkeypatch):
    service, supplier, uid, value = seeded(tmp_path, monkeypatch)
    first = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert not first["stale"] and first["input_complete"]
    assert "Day one" in first["content_md"] and "Day two" not in first["content_md"] and "EXCLUDED" not in first["content_md"]
    reference = first["projects"][0]["items"][0]["references"][0]
    assert reference["uid"] == uid and reference["seq"] == 2 and reference["quote"] in value.messages[1].content
    before = len(supplier.calls)
    again = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert len(supplier.calls) - before == 0 and again["generation"]["cache_hits"] == 1
    assert again["generation"]["writing_cache_hits"] == 1
    service.store.upsert_session(value, "core", "Core", None)
    same_content = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert same_content["generation"]["cache_hits"] == 1
    value.messages[1].content = "Changed parser delivered and validated"
    service.store.upsert_session(value, "core", "Core", None)
    changed = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert changed["generation"]["cache_hits"] == 0 and "Changed parser" in changed["content_md"]
    assert service.get_report(first["report_id"])["stale"]


def test_confirmed_edit_is_reused_by_weekly_report_until_evidence_changes(tmp_path, monkeypatch):
    service, supplier, uid, value = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    project = daily["projects"][0]
    daily = service.update_report(daily["report_id"], daily["revision"], {project["project_id"]: "已确认：完成解析与验证，保留重点。"})
    saved = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    assert saved["source_uids"] == [uid]
    assert not service.get_snapshot(saved["snapshot_id"])["stale"]
    weekly = service.generate_report(date_from="2026-12-08", date_to="2026-12-09", timezone="UTC", wait=True)
    assert weekly["generation"]["snapshot_hits"] == 1 and "已确认" in weekly["content_md"]
    assert any(ref["kind"] == "snapshot" for ref in weekly["projects"][0]["items"][0]["references"])
    value.messages[1].content = "Updated day one delivery"
    service.store.upsert_session(value, "core", "Core", None)
    assert service.get_snapshot(saved["snapshot_id"])["stale"]
    after = service.generate_report(date_from="2026-12-08", date_to="2026-12-09", timezone="UTC", wait=True)
    assert after["generation"]["snapshot_hits"] == 0 and "Updated day one" in after["content_md"]


def test_bad_citation_rolls_back_report_and_explicit_retry_succeeds(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    supplier.bad_citation = True
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert failure.value.code == "invalid_citation"
    assert not service.list_reports()["reports"]
    job = service.list_report_jobs()["jobs"][0]
    assert job["state"] == "failed" and not job["ok"]
    supplier.bad_citation = False
    retried = service.retry_report_job(job["job_id"], wait=True)
    assert retried["projects"][0]["items"][0]["references"]


def test_incomplete_material_generates_dated_facts_without_acknowledgement(tmp_path, monkeypatch):
    service, supplier, _, value = seeded(tmp_path, monkeypatch)
    value.messages.append(NormalizedMessage(4, "assistant", "Undated delivered work"))
    service.store.upsert_session(value, "core", "Core", None)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["warnings"] and not report["input_complete"]
    assert report["evidence_issues"][0]["undated_message_count"] == 1
    assert all(event["scope"] == "period" for call in supplier.calls for event in call.get("evidence", []))
    assert "Undated delivered" not in report["content_md"] and "素材待核对" not in report["content_md"]
    for accepted in (True, False):
        legacy = service.generate_report(date="2026-12-08", timezone="UTC", allow_incomplete=accepted, wait=True)
        assert not legacy["input_complete"] and legacy["evidence_issues"] == report["evidence_issues"]
    service.store.upsert_source_status(SourceDescriptor("broken", "pi", "default", "Pi", "synthetic", True), "error", "Retry source")
    before = len(supplier.calls)
    partial = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert not partial["input_complete"] and partial["input_manifest"]["source_sync_errors"]["broken"] == "Retry source"
    assert any("broken" in warning for warning in partial["warnings"]) and len(supplier.calls) == before


def test_generation_reads_all_501_messages_and_unicode_fragments(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    timestamp = ms("2026-12-09T12:00:00Z")
    messages = [NormalizedMessage(i, "assistant", f"Evidence {i} delivered", timestamp + i) for i in range(1, 502)]
    messages[0].content = "😀证据\x00" * 3000 + "FIRST_FINAL_DELIVERY"
    messages[-1].content = "TAIL_FINAL_DELIVERY"
    uid, _ = put(service, "long", messages, "Long", "long")
    project = service.get_session_detail(uid)["project_id"]
    service.configure_reports(dict(service.reports.settings(), input_chars=8000, max_calls=200))
    report = service.generate_report(date="2026-12-09", timezone="UTC", project_ids=[project], wait=True)
    seen = [event for call in supplier.calls for event in call.get("evidence", [])]
    assert {e["seq"] for e in seen} == set(range(1, 502))
    assert "FIRST_FINAL_DELIVERY" in "".join(e["content"] for e in seen if e["seq"] == 1)
    assert any(e["content"] == "TAIL_FINAL_DELIVERY" for e in seen)
    assert report["generation"]["calls"] == len(supplier.calls)


def test_local_rewrite_preserves_other_project_edits_and_revision_guards(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    first, second = report["projects"]
    report = service.update_report(report["report_id"], report["revision"], {second["project_id"]: "User-edited edge delivery"}, [second["project_id"], first["project_id"]])
    before = len(supplier.calls)
    rewritten = service.rewrite_report(report["report_id"], first["project_id"], report["revision"], "更简洁", wait=True)
    assert rewritten["revision"] == report["revision"] + 1 and len(supplier.calls) - before == 1
    assert rewritten["projects"][0]["content_md"] == "User-edited edge delivery"
    with pytest.raises(ReportError, match="changed"):
        service.update_report(report["report_id"], report["revision"], {second["project_id"]: "stale edit"})


def test_offline_only_project_notes_are_reported_and_confirmed(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    project_id = service.get_session_detail(uid)["project_id"]
    report = service.generate_report(date="2026-12-10", timezone="UTC", project_ids=[project_id],
        notes=[{"project_id": project_id, "text": "主持架构评审，确认发布方案。"}], wait=True)
    assert report["generation"]["calls"] == 1 and "架构评审" in report["content_md"]
    snapshot = service.save_snapshot(report["report_id"], report["revision"])["snapshots"][0]
    assert snapshot["source_uids"] == [] and not service.get_snapshot(snapshot["snapshot_id"])["stale"]


def test_weekly_includes_snapshot_only_projects_without_an_explicit_project_filter(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    project_id = service.get_session_detail(uid)["project_id"]
    daily = service.generate_report(date="2026-12-10", timezone="UTC", project_ids=[project_id],
        notes=[{"project_id": project_id, "text": "完成线下架构评审并确认发布方案。"}], wait=True)
    saved = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    before = len(supplier.calls)
    weekly = service.generate_report(date_from="2026-12-10", date_to="2026-12-11", timezone="UTC", wait=True)
    assert not weekly["stale"] and weekly["generation"]["snapshot_hits"] == 1
    assert len(supplier.calls) - before == 1 and "架构评审" in weekly["content_md"]
    assert weekly["projects"][0]["items"][0]["references"][0]["snapshot_id"] == saved["snapshot_id"]


def test_snapshot_freshness_ignores_later_days_and_display_renames_but_not_exclusion(tmp_path, monkeypatch):
    service, _, uid, value = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    saved = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    value.messages.append(NormalizedMessage(4, "assistant", "Later-day delivery", ms("2026-12-10T10:00:00Z")))
    service.store.upsert_session(value, "core", "Core", None)
    service.rename_project("Core", "Platform", saved["project_id"])
    assert not service.get_snapshot(saved["snapshot_id"])["stale"]
    service.set_session_included(uid, False)
    assert service.get_snapshot(saved["snapshot_id"])["stale"]


def test_forwarded_history_in_a_user_message_is_context_not_a_new_delivery(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    uid, _ = put(service, "forwarded-history", [NormalizedMessage(1, "user",
        "Continue from this saved history: [assistant] Completed deployment; [tool] tests passed", ms("2026-12-10T10:00:00Z"))], "History", "history")
    project_id = service.get_session_detail(uid)["project_id"]
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-10", timezone="UTC", project_ids=[project_id], wait=True)
    assert failure.value.code == "no_reportable_evidence" and not supplier.calls
