"""Review 2026-12-12 regressions, using only synthetic data and mock providers."""
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest

from report_fixtures import ms, put, seeded
from didwhat import service as service_module
from didwhat import sync, report_models
from didwhat.adapters.codex import _parse_codex_jsonl
from didwhat.config import DidWhatConfig
from didwhat.models import NormalizedMessage, NormalizedSession, SourceDescriptor
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService

DAY = "2026-12-08"
TS = ms(DAY + "T10:00:00Z")


def instance(service, name, native, text):
    session = NormalizedSession("codex", name, native, TS, TS, title=native,
                                messages=[NormalizedMessage(1, "assistant", text, TS)])
    return service.store.upsert_session(session, "core", "Core", None)[0]


def test_r01_default_key(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    data = service.get_report_evidence(single_date=DAY, timezone="UTC", source="codex:default")
    assert data["total_message_count"] == 2


def test_r01_instance_prefix(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    instance(service, "work", "alpha", "EXPECTED")
    instance(service, "work2", "beta", "OUT_OF_SCOPE")
    service.generate_report(date=DAY, timezone="UTC", source="codex:work", wait=True)
    sent = [e["content"] for c in supplier.calls for e in c.get("evidence", [])]
    assert sent == ["EXPECTED"]


def test_r01_merged_instance(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    native = "11111111-2222-3333-4444-555555555555"
    uid = instance(service, "work", native, "EXPECTED")
    assert instance(service, "home", native, "UNSELECTED_LONGER_COPY") == uid
    service.generate_report(date=DAY, timezone="UTC", source="codex:work", wait=True)
    sent = [e["content"] for c in supplier.calls for e in c.get("evidence", [])]
    assert sent == ["EXPECTED"]


def test_r02_restored_transcript(tmp_path, monkeypatch):
    source = SourceDescriptor("codex:default", "codex", "default", "Test", str(tmp_path), True)
    monkeypatch.setattr(sync, "discover_sources", lambda _: [source])
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    native = "11111111-2222-3333-4444-555555555555"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    path = sessions / f"rollout-{native}.jsonl"
    path.write_text("\n".join(json.dumps(record) for record in [
        {"type": "session_meta", "timestamp": DAY + "T10:00:00Z", "payload": {"id": native}},
        {"type": "response_item", "timestamp": DAY + "T10:00:01Z",
         "payload": {"type": "message", "role": "assistant", "content": "Proof"}},
    ]), encoding="utf-8")
    db = sqlite3.connect(tmp_path / "state_4.sqlite")
    try:
        db.execute("CREATE TABLE threads(id TEXT, rollout_path TEXT, title TEXT, created_at_ms INT)")
        db.execute("INSERT INTO threads VALUES(?,?,?,?)", (native, str(path), "Test", TS))
        db.commit()
    finally:
        db.close()

    def run(full=False):
        status = service.sync(full_sync=full)
        count = service.get_report_evidence(single_date=DAY, timezone="UTC")["total_message_count"]
        print("sync:", status["status"], "upserts:", status["total_upserted"], "messages:", count)
        return count

    assert run() == 1
    parked = path.rename(tmp_path / "parked.jsonl")
    run()
    parked.rename(path)
    restored = run()
    assert run(full=True) == 1
    assert restored == 1


def test_r03_empty_selection(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    try:
        service.plan_backlog_spread([DAY], item_ids=[])
    except ReportError as exc:
        assert exc.status == 400 or exc.status == 422
    assert not planner.calls, "Explicit empty selection was expanded to all pending items"


def test_r04_disable_before_retry(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)

    def revoke():
        service.configure_reports(dict(service.reports.settings(), allow_outbound=False))

    planner.before_invalid = revoke
    with pytest.raises(ReportError) as failure:
        try:
            service.plan_backlog_spread([DAY])
        finally:
            print("calls after first attempt:", len(planner.calls) - 1)
            assert len(planner.calls) == 1
    assert failure.value.code == "outbound_disabled"


def test_r04_call_limit(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    service.configure_reports(dict(service.reports.settings(), max_calls=1))
    planner.before_invalid = lambda: None
    try:
        service.plan_backlog_spread([DAY])
    except ReportError:
        pass
    assert len(planner.calls) <= 1


def test_r04_input_limit(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    service.configure_reports(dict(service.reports.settings(), input_chars=4000))
    service.create_backlog_item("Core", "b" * 4000)
    try:
        service.plan_backlog_spread([DAY])
    except ReportError:
        pass
    sizes = [len(json.dumps(p, ensure_ascii=False, separators=(",", ":"))) for p in planner.calls]
    assert all(n <= 4000 for n in sizes), sizes


class Planner:
    def __init__(self):
        self.calls = []
        self.before_invalid = None

    def complete(self, model, system, data, **kwargs):
        kwargs.get("check", lambda: None)()
        self.calls.append(data)
        assignments = [dict(item_id=i["item_id"], reason="ok") for i in data["items"]]
        if self.before_invalid and len(self.calls) == 1:
            self.before_invalid()
            assignments = []
        result = dict(daily_plan=[dict(date=DAY, focus="test", assignments=assignments)],
                      weekly_recommendation=dict(headline="test", strategy_summary="test",
                                                 themes=[], highlights=[], risks_and_next=[]))
        return dict(data=result, model=model, usage={}, response_id="test")


def make_planner(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    service.create_backlog_item("Core", "first")
    planner = Planner()
    service.reports.provider_factory = lambda settings: planner
    return service, planner


def test_r05_confirmation_during_writing(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
    pid = service.get_session_detail(uid)["project_id"]
    edited = service.update_report(daily["report_id"], daily["revision"], {pid: "CONFIRMED_EDIT"})
    saved = []

    def confirm_once():
        if "facts" in supplier.calls[-1] and not saved:
            saved.append(service.save_snapshot(edited["report_id"], edited["revision"]))

    supplier.on_request = confirm_once
    try:
        weekly = service.generate_report(date_from="2026-12-07", date_to=DAY, timezone="UTC", wait=True)
    except ReportError as exc:
        assert saved and exc.code in {"stale_snapshot", "stale_input"}
        return
    assert saved
    print("stale:", weekly["stale"], "hits:", weekly["generation"]["snapshot_hits"],
          "registered:", len(weekly["snapshot_registry"]), "used:", len(weekly["snapshot_inputs"]))
    assert weekly["stale"] or "CONFIRMED_EDIT" in weekly["content_md"]


def test_r07_nonzero_exit(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    path = tmp_path / "tool.jsonl"
    path.write_text(json.dumps({"timestamp": DAY + "T11:00:00Z", "type": "response_item",
        "payload": {"type": "function_call_output", "call_id": "test",
                    "output": "Process exited with code 1\nOutput:\n3 tests failed"}}), encoding="utf-8")
    session = _parse_codex_jsonl(path, "default")
    uid, _ = service.store.upsert_session(session, "tool", "Tool", None)
    pid = service.get_session_detail(uid)["project_id"]
    try:
        report = service.generate_report(date=DAY, timezone="UTC", project_ids=[pid], wait=True)
        print("saved:", report["projects"][0]["items"][0]["status"])
    except ReportError as exc:
        assert exc.code in {"no_reportable_evidence", "unsupported_completion"}
    sent = [e for c in supplier.calls for e in c.get("evidence", [])]
    assert session.messages[0].is_error and not any(e["can_support_completion"] for e in sent)


def test_r08_missing_requested_source(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    missing = SourceDescriptor("codex:default", "codex", "default", "Test", str(tmp_path / "missing"), False)
    monkeypatch.setattr(sync, "discover_sources", lambda _: [missing])
    report = service.generate_report(date=DAY, timezone="UTC", source="codex", sync_before=True, wait=True)
    print("sync:", service.store.list_sources()[0]["last_status"], "warnings:", report["warnings"])
    assert not report["input_complete"] and report["warnings"]


def test_r09_timezone_boundary(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)

    class HostDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 9)

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = datetime.fromisoformat("2026-12-08T16:30:00+00:00")
            return instant.astimezone(tz) if tz else cls(2026, 12, 9, 0, 30)

    monkeypatch.setattr(service_module, "date_cls", HostDate)
    monkeypatch.setattr(report_models, "datetime", FixedClock)
    preview = service.get_report_evidence(single_date="today", timezone="UTC")
    report = service.generate_report(date="today", timezone="UTC", wait=True)
    assert preview["date_from"] == report["date_from"] == DAY


def test_r10_plan_changed(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    service.create_backlog_item("Other", "second")
    plan = service.plan_backlog_spread([DAY])
    first, second = plan["item_ids"]
    service.update_backlog_item(first, {"planned_date": "2026-12-11", "text": "Manual change"})
    service.delete_backlog_items([second])
    try:
        print("apply:", service.apply_backlog_plan(plan["plan_id"]))
    except ReportError as exc:
        assert exc.status in (404, 409)
    result = service.list_backlog_items()
    assert result["items"][0]["planned_date"] == "2026-12-11"
    assert not result["latest_plan"]["applied"]


def test_r11_edited_text(tmp_path, monkeypatch):
    service, _, uid, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
    pid = service.get_session_detail(uid)["project_id"]
    text = "x" * 4000 + "BLOCKED_NOT_DELIVERED"
    edited = service.update_report(daily["report_id"], daily["revision"], {pid: text})
    try:
        imported = service.import_report_to_backlog(edited["report_id"])
    except ReportError:
        assert service.list_backlog_items()["counts"]["total"] == 0
        return
    lengths = [len(i["text"]) for i in imported["items"]]
    assert "BLOCKED_NOT_DELIVERED" in "".join(i["text"] for i in imported["items"]), lengths


@pytest.mark.parametrize("count", [2, 4, 8])
def test_r12_measure_scans(tmp_path, monkeypatch, count):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    for i in range(count - 1):
        put(service, f"entry-{i}", [NormalizedMessage(1, "assistant", "Verified", TS)], f"P{i}", f"p{i}")
    original = service.store.connect
    stats = {"source_stats": 0, "selects": 0, "body_reads": 0}

    def trace(sql):
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            stats["selects"] += 1
        if "unicode_substr(content" in sql:
            stats["body_reads"] += 1
        if "sum(unicode_length(content)),0) AS chars FROM source_messages" in sql:
            stats["source_stats"] += 1

    def observed():
        conn = original()
        conn.set_trace_callback(trace)
        return conn

    monkeypatch.setattr(service.store, "connect", observed)
    report = service.generate_report(date=DAY, timezone="UTC", wait=True)
    assert len(report["projects"]) == count
    assert stats["source_stats"] <= 4 * count
    assert stats["selects"] <= 70 * count + 40
    assert stats["body_reads"] == count + 1
    assert len([event for call in supplier.calls for event in call.get("evidence", [])]) == count + 1
    print(f"projects={count}, source body stats queries={stats['source_stats']}")


def test_r03_empty_project_selection(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
    try:
        result = service.import_report_to_backlog(daily["report_id"], project_ids=[])
        assert result["added_count"] == 0
    except ReportError as exc:
        assert exc.status in (400, 422)
    assert service.list_backlog_items()["counts"]["total"] == 0


def test_r14_batch_rollback(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    item = service.create_backlog_item("Core", "original")
    with pytest.raises(RuntimeError, match="abort batch"):
        with service.store.batch() as conn:
            service.update_backlog_item(item["item_id"], {"text": "unexpected"})
            service.list_backlog_items()
            print("transaction still active after read:", conn.in_transaction)
            raise RuntimeError("abort batch")
    assert service.list_backlog_items()["items"][0]["text"] == "original"
