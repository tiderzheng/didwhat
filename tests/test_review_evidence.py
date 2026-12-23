from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime

import pytest

from didwhat import report_models, service as service_module, sync
from didwhat.adapters.codex import _parse_codex_jsonl
from didwhat.config import DidWhatConfig
from didwhat.models import NormalizedMessage, NormalizedSession, SourceDescriptor
from didwhat.report_models import ReportError, normalize_request
from didwhat.service import DidWhatService
from report_fixtures import ms, seeded

DAY = "2026-12-08"
TS = ms(DAY + "T10:00:00Z")
UUID = "11111111-2222-3333-4444-555555555555"


def instance(service, name, native, text, tool="codex", links=None):
    session = NormalizedSession(tool, name, native, TS, TS, title=text,
        messages=[NormalizedMessage(1, "assistant", text, TS)], linked_ids=links or [])
    return service.store.upsert_session(session, "core", "Core", None)[0]


@pytest.mark.parametrize("selected,other", [("work", "work2"), ("work_", "work_a"), ("work%", "workXYZ")])
def test_exact_instance_membership_and_provider_metadata(tmp_path, monkeypatch, selected, other):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    uid = instance(service, selected, UUID, "EXPECTED")
    assert instance(service, other, UUID, "UNSELECTED_LONGER_BODY_AND_TITLE") == uid
    instance(service, other, "unrelated", "UNSELECTED_UNRELATED")
    assert service.query_sessions(source=f"CODEX:{selected.upper()}")["total"] == 1
    report = service.generate_report(date=DAY, timezone="UTC", source=f"codex:{selected}", wait=True)
    extraction = [call for call in supplier.calls if "evidence" in call]
    assert len(extraction) == 1 and extraction[0]["session_title"] == "EXPECTED"
    assert [event["content"] for call in extraction for event in call["evidence"]] == ["EXPECTED"]
    refs = [ref for p in report["projects"] for f in p["facts"] for ref in f["references"]]
    assert refs and all(json.loads(ref["source_id"])[1] == selected for ref in refs)


def test_orca_selection_is_scoped_before_native_deduplication(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    uid = instance(service, "work", UUID, "WORK")
    assert instance(service, "home", UUID, "HOME_LONGEST_NATIVE_COPY") == uid
    assert instance(service, "default", "orca-1", "ORCA_ONLY", "orca", [f"codex:{UUID}"]) == uid
    report = service.generate_report(date=DAY, timezone="UTC", source="orca:default", wait=True)
    sent = [e["content"] for c in supplier.calls for e in c.get("evidence", [])]
    assert sent == ["ORCA_ONLY"] and "ORCA_ONLY" in report["content_md"]
    unfiltered = service.get_report_evidence(single_date=DAY, timezone="UTC")
    native = [e["content"] for p in unfiltered["projects"] for e in p["evidence"] if e["uid"] == uid]
    assert native == ["HOME_LONGEST_NATIVE_COPY"]


def test_unselected_instance_change_does_not_invalidate_scoped_draft(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    instance(service, "work", UUID, "WORK")
    instance(service, "home", UUID, "HOME_LONGER")
    report = service.generate_report(date=DAY, timezone="UTC", source="codex:work", wait=True)
    instance(service, "home", UUID, "HOME_UPDATED_AND_EVEN_LONGER")
    assert not service.get_report(report["report_id"])["stale"]


def test_broader_snapshot_cannot_inject_manual_text_into_instance_report(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    instance(service, "work", UUID, "WORK_ONLY")
    daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
    pid = service.get_session_detail(uid)["project_id"]
    edited = service.update_report(daily["report_id"], daily["revision"], {pid: "PRIVATE_BROAD_SNAPSHOT"})
    service.save_snapshot(edited["report_id"], edited["revision"])
    supplier.calls.clear()
    weekly = service.generate_report(date_from="2026-12-07", date_to=DAY, timezone="UTC", source="codex:work", wait=True)
    assert weekly["generation"]["snapshot_hits"] == 0 and weekly["snapshot_registry"] == []
    assert "PRIVATE_BROAD_SNAPSHOT" not in json.dumps(supplier.calls)
    assert "WORK_ONLY" in weekly["content_md"]


def codex_source(tmp_path, monkeypatch):
    source = SourceDescriptor("codex:default", "codex", "default", "Synthetic", str(tmp_path), True)
    monkeypatch.setattr(sync, "discover_sources", lambda _: [source])
    (tmp_path / "sessions").mkdir()
    path = tmp_path / "sessions" / f"rollout-{UUID}.jsonl"
    path.write_text("\n".join(json.dumps(record) for record in [
        {"type": "session_meta", "timestamp": DAY + "T10:00:00Z", "payload": {"id": UUID}},
        {"type": "response_item", "timestamp": DAY + "T10:00:01Z", "payload": {"type": "message", "role": "assistant", "content": "RECOVERED_PROOF"}},
        {"type": "turn.completed", "timestamp": DAY + "T10:00:02Z", "usage": {"input_tokens": 10, "output_tokens": 2}},
    ]), encoding="utf-8")
    with sqlite3.connect(tmp_path / "state_4.sqlite") as conn:
        conn.execute("CREATE TABLE threads(id TEXT, rollout_path TEXT, title TEXT, created_at_ms INT)")
        conn.execute("INSERT INTO threads VALUES(?,?,?,?)", (UUID, str(path), "Source", TS))
    return DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db")), path


@pytest.mark.parametrize("legacy_broken", [False, True])
def test_recovery_rebuilds_same_revision_and_preserves_choices_and_usage(tmp_path, monkeypatch, legacy_broken):
    service, path = codex_source(tmp_path, monkeypatch)
    assert service.sync()["total_upserted"] == 1
    uid = service.query_sessions()["sessions"][0]["uid"]
    service.set_session_included(uid, False)
    service.set_session_project(uid, "Manual Project")
    pid = service.get_session_detail(uid)["project_id"]
    parked = path.rename(tmp_path / "parked.jsonl")
    assert service.sync()["total_upserted"] == 1
    degraded = service.get_session_detail(uid)
    assert degraded["meta"]["evidence_incomplete"] and degraded["messages"][0]["content"] == "RECOVERED_PROOF"
    with service.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM source_model_usage").fetchone()[0] == 1
    if legacy_broken:
        with service.store.batch() as conn:
            source = conn.execute("SELECT source_id,payload_json FROM session_provenance WHERE session_uid=?", (uid,)).fetchone()
            payload = json.loads(source["payload_json"])
            payload.update(message_count=0, evidence_incomplete=True, report_stats={"count": 0, "chars": 0})
            conn.execute("DELETE FROM source_messages WHERE source_id=?", (source["source_id"],))
            conn.execute("DELETE FROM source_model_usage WHERE source_id=?", (source["source_id"],))
            conn.execute("UPDATE session_provenance SET payload_json=? WHERE source_id=?", (json.dumps(payload), source["source_id"]))
            service.store._refresh_session(conn, uid)
    parked.rename(path)
    assert service.sync()["total_upserted"] == 1
    recovered = service.get_session_detail(uid)
    assert not recovered["meta"]["evidence_incomplete"] and recovered["messages"][0]["content"] == "RECOVERED_PROOF"
    assert not recovered["included_in_report"] and recovered["project_id"] == pid
    assert service.query_sessions(search="RECOVERED_PROOF")["total"] == 1
    with service.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM source_model_usage").fetchone()[0] == 1
    assert service.sync()["total_upserted"] == 0


@pytest.mark.parametrize("code", [0, 1, 2, 127, -1, -127])
@pytest.mark.parametrize("header", ["Process exited with code {code}", "Exit code: {code}"])
def test_execution_headers_and_successful_error_examples(tmp_path, code, header):
    path = tmp_path / "tool.jsonl"
    path.write_text(json.dumps({"timestamp": DAY + "T11:00:00Z", "type": "response_item", "payload": {
        "type": "function_call_output", "call_id": "cmd", "output": header.format(code=code) + "\nOutput:\nError: an example\nProcess exited with code 1",
    }}), encoding="utf-8")
    session = _parse_codex_jsonl(path, "default")
    assert session.messages[0].is_error is (code != 0)
    assert session.messages[0].meta["exit_code"] == code


@pytest.mark.parametrize("output,payload,expected", [
    ({"exit_code": 127, "output": "failed"}, {}, True),
    ("example error:", {"exit_code": 0}, False),
    ("ok", {"exit_code": -1}, True),
    ('{"success":false}', {}, True),
])
def test_structured_execution_status_takes_precedence(tmp_path, output, payload, expected):
    path = tmp_path / "tool.jsonl"
    path.write_text(json.dumps({"type": "response_item", "payload": {"type": "function_call_output", "output": output, **payload}}), encoding="utf-8")
    assert _parse_codex_jsonl(path, "default").messages[0].is_error is expected


def test_failed_then_successful_rerun_only_success_supports_completion(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    value = NormalizedSession("codex", "default", "rerun", TS, TS, messages=[
        NormalizedMessage(1, "tool", "Process exited with code 1\nOutput:\nFailed", TS, meta={"event": "tool_result"}),
        NormalizedMessage(2, "tool", "Process exited with code 0\nOutput:\nTests passed", TS, meta={"event": "tool_result"}),
    ])
    uid = service.store.upsert_session(value, "rerun", "Rerun", None)[0]
    pid = service.get_session_detail(uid)["project_id"]
    report = service.generate_report(date=DAY, timezone="UTC", project_ids=[pid], wait=True)
    evidence = [e for c in supplier.calls for e in c.get("evidence", [])]
    assert {e["seq"]: e["can_support_completion"] for e in evidence} == {1: False, 2: True}
    refs = [ref for f in report["projects"][0]["facts"] for ref in f["references"]]
    assert refs and all(ref["seq"] == 2 for ref in refs)


@pytest.mark.parametrize("enabled,status", [(True, "missing"), (False, "disabled")])
def test_explicit_unavailable_sources_warn_and_recovery_clears_warning(tmp_path, monkeypatch, enabled, status):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    source = SourceDescriptor("codex:default", "codex", "default", "Synthetic", str(tmp_path), False, enabled=enabled)
    monkeypatch.setattr(sync, "discover_sources", lambda _: [source])
    draft = service.generate_report(date=DAY, timezone="UTC", source="codex:default", sync_before=True, wait=True)
    assert not draft["input_complete"] and draft["input_manifest"]["source_sync_errors"]
    assert service.store.list_sources()[0]["last_status"] == status
    source.enabled = True
    source.exists = True
    current = service.generate_report(date=DAY, timezone="UTC", source="codex:default", sync_before=True, wait=True)
    assert current["input_complete"] and not current["warnings"]


@pytest.mark.parametrize("instant", ["2026-12-08T16:30:00+00:00", "2026-12-13T16:30:00+00:00", "2026-12-31T16:30:00+00:00"])
@pytest.mark.parametrize("timezone", ["UTC", "Asia/Shanghai", "America/New_York"])
@pytest.mark.parametrize("period", [{"date": "today"}, {"date": "yesterday"}, {"preset": "week"}, {"preset": "last_week"}, {"date": DAY}])
def test_preview_and_generation_share_relative_calendar_rules(tmp_path, monkeypatch, instant, timezone, period):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime.fromisoformat(instant)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)
    monkeypatch.setattr(report_models, "datetime", Clock)
    expected = normalize_request({**period, "timezone": timezone})
    preview = service.get_report_evidence(single_date=period.get("date"), preset=period.get("preset"), timezone=timezone)
    assert (preview["date_from"], preview["date_to"]) == (expected["date_from"], expected["date_to"])


def test_project_review_keeps_host_local_relative_dates(monkeypatch):
    class HostDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 9)
    monkeypatch.setattr(service_module, "date_cls", HostDate)
    assert service_module.resolve_date_range(single_date="today") == ("2026-12-09", "2026-12-09")


@pytest.mark.parametrize("reconfirmation", [False, True])
def test_weekly_rejects_changed_selected_snapshot_versions(tmp_path, monkeypatch, reconfirmation):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
    if reconfirmation:
        service.save_snapshot(daily["report_id"], daily["revision"])
    pid = service.get_session_detail(uid)["project_id"]
    edited = service.update_report(daily["report_id"], daily["revision"], {pid: "CONFIRMED_DURING_WRITE"})
    confirmed = []
    def confirm():
        if "facts" in supplier.calls[-1] and not confirmed:
            confirmed.append(service.save_snapshot(edited["report_id"], edited["revision"]))
    supplier.on_request = confirm
    with pytest.raises(ReportError) as error:
        service.generate_report(date_from="2026-12-07", date_to=DAY, timezone="UTC", wait=True)
    assert confirmed and error.value.code in {"stale_snapshot", "stale_input"}
    assert service.list_report_jobs()["jobs"][0]["state"] == "failed"


def test_unselected_project_confirmation_does_not_interrupt_weekly_report(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
    pid = service.get_session_detail(uid)["project_id"]
    other = next(p["project_id"] for p in daily["projects"] if p["project_id"] != pid)
    confirmed = []
    def confirm():
        if "facts" in supplier.calls[-1] and not confirmed:
            confirmed.append(service.save_snapshot(daily["report_id"], daily["revision"], [other]))
    supplier.on_request = confirm
    weekly = service.generate_report(date_from="2026-12-07", date_to=DAY, timezone="UTC", project_ids=[pid], wait=True)
    assert confirmed and not weekly["stale"] and weekly["snapshot_registry"] == []


def test_usage_and_backfill_eligibility_use_the_same_exact_source_scope(tmp_path, monkeypatch):
    from didwhat.usage_metrics import usage_event
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    for name, amount in [("work", 10), ("home", 100)]:
        value = NormalizedSession("codex", name, UUID, TS, TS, tokens_used=amount, model="test",
            usage_events=[usage_event("one", TS, "test", {"input_tokens": amount, "output_tokens": 1})])
        service.store.upsert_session(value, "usage", "Usage", None)
    with service.store.batch() as conn:
        conn.execute("UPDATE session_provenance SET payload_json=json_remove(payload_json,'$.usage_collected') WHERE instance_name='home'")
    selected = service.get_model_usage(all_time=True, source="CODEX:WORK")
    assert selected["summary"]["total_tokens"] == 11
    assert selected["unallocated"]["backfill_session_count"] == 0
    assert service.get_model_usage(all_time=True, source="codex:home")["summary"]["total_tokens"] == 101


def test_empty_sync_selection_never_expands_to_all_sources(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    desc = SourceDescriptor("codex:default", "codex", "default", "Synthetic", str(tmp_path), True)
    monkeypatch.setattr(sync, "discover_sources", lambda _: [desc])
    monkeypatch.setattr(sync, "create_adapter", lambda _: (_ for _ in ()).throw(AssertionError("Must not collect any source")))
    with pytest.raises(ValueError, match="must not be empty"):
        service.sync(source_keys=[])


@pytest.mark.parametrize("preset,canonical", [("this_week", "week"), ("last_7d", "7d"), ("last_30d", "30d")])
def test_existing_range_aliases_share_the_report_parser(preset, canonical):
    a = normalize_request({"preset": preset, "timezone": "UTC"})
    b = normalize_request({"preset": canonical, "timezone": "UTC"})
    assert (a["date_from"], a["date_to"]) == (b["date_from"], b["date_to"])
