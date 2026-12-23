from __future__ import annotations

from datetime import date, datetime
import json
from zoneinfo import ZoneInfo

import pytest

from didwhat import report_models
from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError, normalize_request
from report_fixtures import ms, put, seeded
from report_v2_fixtures import CompleteSupplier, ReadObserver, configured, dataset


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "synthetic-test-only")


@pytest.mark.parametrize("preset,first,last,kind", [
    ("month", "2024-02-01", "2024-02-29", "monthly"), ("last_month", "2024-01-01", "2024-01-31", "monthly"),
    ("quarter", "2024-01-01", "2024-02-29", "quarterly"), ("last_quarter", "2023-10-01", "2023-12-31", "quarterly"),
    ("year", "2024-01-01", "2024-02-29", "yearly"), ("last_year", "2023-01-01", "2023-12-31", "yearly"),
])
def test_a07_natural_periods_leap_year_and_previous_quarter(monkeypatch, preset, first, last, kind):
    monkeypatch.setattr(report_models, "local_now", lambda timezone: datetime(2024, 2, 29, 12, tzinfo=ZoneInfo("UTC")))
    request = normalize_request({"preset": preset, "timezone": "UTC"})
    assert [request[k] for k in ("date_from", "date_to", "report_type")] == [first, last, kind]
    custom = normalize_request({"date_from": "2024-02-27", "date_to": "2024-02-29", "report_type": kind})
    assert custom["date_from"] == "2024-02-27" and custom["date_to"] == "2024-02-29"


@pytest.mark.parametrize("day,timezone,times", [
    ("2024-02-29", "UTC", ["2024-02-28T23:59:59Z", "2024-02-29T00:00:00Z", "2024-02-29T23:59:59Z", "2024-03-01T00:00:00Z"]),
    ("2024-03-10", "America/New_York", ["2024-03-10T04:59:59Z", "2024-03-10T05:00:00Z", "2024-03-11T03:59:59Z", "2024-03-11T04:00:00Z"]),
    ("2024-11-03", "America/New_York", ["2024-11-03T03:59:59Z", "2024-11-03T05:30:00Z", "2024-11-03T06:30:00Z", "2024-11-04T05:00:00Z"]),
    ("2026-12-01", "Asia/Shanghai", ["2026-11-30T15:59:59Z", "2026-11-30T16:00:00Z", "2026-12-01T15:59:59Z", "2026-12-01T16:00:00Z"]),
])
def test_a07_candidates_match_independent_calendar_enumeration(tmp_path, day, timezone, times):
    service, supplier = configured(tmp_path)
    messages = [NormalizedMessage(i, "assistant", f"Boundary {i} verified", ms(t)) for i, t in enumerate(times, 1)]
    put(service, "boundary", messages, "Calendar", "calendar")
    report = service.generate_report(date=day, timezone=timezone, wait=True)
    expected = {i for i, t in enumerate(times, 1) if datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ZoneInfo(timezone)).date().isoformat() == day}
    seen = {e["seq"] for call in supplier.calls for e in call.get("evidence", [])}
    assert seen == expected
    assert {r["seq"] for p in report["projects"] for item in p["items"] for r in item["references"]} == expected


def test_a07_custom_quarter_crosses_year_without_expanding_dates_or_using_undated_text(tmp_path):
    service, supplier = configured(tmp_path)
    times = ["2026-12-30T23:59:59Z", "2026-12-31T00:00:00Z", "2027-01-01T23:59:59Z", "2027-01-02T00:00:00Z"]
    messages = [NormalizedMessage(i, "assistant", f"Quarter boundary {i} verified", ms(t)) for i, t in enumerate(times, 1)]
    messages.append(NormalizedMessage(5, "assistant", "UNDATED_NOT_A_QUARTER_FACT", None))
    put(service, "quarter-boundary", messages)
    first, last = "2026-12-31", "2027-01-01"
    report = service.generate_report(date_from=first, date_to=last, report_type="quarterly", timezone="UTC", wait=True)
    expected = {i for i, t in enumerate(times, 1) if first <= datetime.fromisoformat(t.replace("Z", "+00:00")).date().isoformat() <= last}
    actual = {e["seq"] for c in supplier.calls for e in c.get("evidence", [])}
    assert actual == expected == {2, 3}
    assert {r["seq"] for p in report["projects"] for item in p["items"] for r in item["references"]} == expected
    assert report["date_from"] == first and report["date_to"] == last and report["report_type"] == "quarterly"
    assert "UNDATED_NOT_A_QUARTER_FACT" not in json.dumps(supplier.calls) and not report["input_complete"]
    assert report["evidence_issues"][0]["undated_message_count"] == 1


def test_a09_sparse_year_has_only_760_active_units_and_incremental_dependency(tmp_path):
    service, supplier, values = dataset(tmp_path, projects=20, days=38, annual=True, concurrency=3)
    selection = {"date_from": "2024-01-01", "date_to": "2024-12-31", "timezone": "UTC", "report_type": "yearly"}
    observer = ReadObserver(service.store).install()
    first = service.generate_report(**selection, wait=True)
    assert first["generation"]["active_project_days"] == 760
    assert sum("evidence" in c for c in supplier.calls) == 760 and sum("facts" in c for c in supplier.calls) == 20
    assert observer.stats["body_rows"] == 760 and observer.stats["source_body_stat_queries"] == 0
    assert len(first["projects"]) == 20 and len(service.list_reports()["reports"]) == 1 and not service.list_snapshots()["snapshots"]
    citations = {(r["source_id"], r["seq"]) for p in first["projects"] for item in p["items"] for r in item["references"]}
    assert len(citations) == 760
    before = len(supplier.calls)
    service.generate_report(**selection, wait=True)
    assert len(supplier.calls) == before and observer.stats["body_rows"] == 760
    uid, value = values[0]
    value.messages.append(NormalizedMessage(39, "assistant", "Single day increment verified", value.messages[0].timestamp_ms + 1))
    service.store.upsert_session(value, "v2-p0", "P0", None)
    observer.stats["body_rows"] = 0
    changed = service.generate_report(**selection, wait=True)
    assert sum("evidence" in c for c in supplier.calls[before:]) == 1 and sum("facts" in c for c in supplier.calls[before:]) == 1
    assert observer.stats["body_rows"] == 2 and "Single day increment" in changed["content_md"]


def test_a04_month_boundaries_never_reuse_wide_week_markdown(tmp_path):
    service, supplier = configured(tmp_path)
    messages = [NormalizedMessage(i, "assistant", text, ms(day + "T10:00:00Z")) for i, (day, text) in enumerate([
        ("2026-11-30", "NOVEMBER_UNSELECTED"), ("2026-12-01", "DECEMBER_START"), ("2026-12-31", "DECEMBER_END"), ("2027-01-01", "JANUARY_UNSELECTED")], 1)]
    put(service, "cross-month", messages)
    service.generate_report(date_from="2026-11-30", date_to="2026-12-06", timezone="UTC", wait=True)
    before = len(supplier.calls)
    monthly = service.generate_report(date_from="2026-12-01", date_to="2026-12-31", report_type="monthly", timezone="UTC", wait=True)
    sent = json.dumps(supplier.calls[before:], ensure_ascii=False)
    assert "NOVEMBER_UNSELECTED" not in sent and "JANUARY_UNSELECTED" not in sent
    assert "DECEMBER_START" in monthly["content_md"] and "DECEMBER_END" in monthly["content_md"]
    assert monthly["content_md"].startswith("# 工作月报")
    assert sum("evidence" in c for c in supplier.calls[before:]) == 1


def test_a06_long_period_preserves_reconfirmed_manual_deletion(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    pid = daily["projects"][0]["project_id"]
    edited = service.update_report(daily["report_id"], daily["revision"], {pid: "人工确认：仅保留新计划，MACHINE_REMOVED。"})
    service.save_snapshot(edited["report_id"], edited["revision"])
    monthly = service.generate_report(date_from="2026-12-01", date_to="2026-12-31", report_type="monthly", timezone="UTC", wait=True)
    assert monthly["generation"]["snapshot_hits"] == 1 and "Day one parser" not in monthly["content_md"]
    edited = service.update_report(edited["report_id"], edited["revision"], {pid: "人工确认：仅保留第二版计划。"})
    service.save_snapshot(edited["report_id"], edited["revision"])
    assert service.get_report(monthly["report_id"])["stale"]
    before = len(supplier.calls)
    changed = service.generate_report(date_from="2026-12-01", date_to="2026-12-31", report_type="monthly", timezone="UTC", wait=True)
    assert "第二版计划" in changed["content_md"] and "MACHINE_REMOVED" not in changed["content_md"]
    assert sum("evidence" in c for c in supplier.calls[before:]) == 0


@pytest.mark.parametrize("report_type", ["quarterly", "yearly"])
def test_a07_rollback_cannot_borrow_prior_completion(tmp_path, report_type):
    service, supplier = configured(tmp_path)
    put(service, "rollback", [NormalizedMessage(1, "assistant", "OPS-42 deployed", ms("2026-11-30T10:00:00Z")),
        NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK pending repair", ms("2026-12-01T10:00:00Z"))])
    original = supplier.handle
    import httpx
    writes = []
    def handle(request):
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        if "facts" not in data:
            return original(request)
        supplier.calls.append(data); writes.append(data)
        candidate = {"priority": 80, "items": [{"text": "OPS-42 deployed then ROLLBACK; repair remains blocked", "status": "completed" if len(writes) == 1 else "blocked",
            "fact_ids": [i for f in data["facts"] for i in f["fact_ids"]]}]}
        return httpx.Response(200, json={"model": "write", "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(candidate)}}]})
    supplier.transport = httpx.MockTransport(handle)
    report = service.generate_report(date_from="2026-01-01" if report_type == "yearly" else "2026-11-01",
        date_to="2026-12-31", report_type=report_type, timezone="UTC", wait=True)
    assert report["projects"][0]["items"][0]["status"] == "blocked" and "ROLLBACK" in report["content_md"]
    assert {r["seq"] for r in report["projects"][0]["items"][0]["references"]} == {1, 2}
    assert report["generation"]["validation_retries"] == 1 and len(writes) == 2
