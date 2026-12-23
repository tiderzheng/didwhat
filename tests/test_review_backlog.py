from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from didwhat.model_calls import ModelCallGuard
from didwhat.report_backlog import BACKLOG_PLAN_PROMPT
from didwhat.report_models import ReportError, json_text
from didwhat.service import DidWhatService
from report_fixtures import seeded
from test_review_regressions import DAY, Planner, make_planner


@pytest.mark.parametrize("operation", ["plan", "compose", "mark", "delete"])
def test_partial_selection_is_rejected_before_send_or_write(tmp_path, monkeypatch, operation):
    service, planner = make_planner(tmp_path, monkeypatch)
    item = service.list_backlog_items()["items"][0]
    ids = [item["item_id"], "missing-item"]
    with pytest.raises(ReportError) as error:
        if operation == "plan":
            service.plan_backlog_spread([DAY], item_ids=ids)
        elif operation == "compose":
            service.compose_backlog_markdown(ids, mark_reported=True)
        elif operation == "mark":
            service.batch_update_backlog(ids, reported=True)
        else:
            service.delete_backlog_items(ids)
    assert error.value.status == 404 and error.value.missing_ids == ["missing-item"]
    assert not planner.calls
    current = service.list_backlog_items()["items"][0]
    assert current == item


def test_missing_report_project_rejects_all_import_candidates(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    report = service.generate_report(date=DAY, timezone="UTC", wait=True)
    with pytest.raises(ReportError) as error:
        service.import_report_to_backlog(report["report_id"], [report["projects"][0]["project_id"], "missing-project"])
    assert error.value.missing_ids == ["missing-project"]
    assert service.list_backlog_items()["counts"]["total"] == 0


@pytest.mark.parametrize("length", [4000, 4001])
@pytest.mark.parametrize("multiline", [False, True])
def test_import_preserves_all_text_or_rejects_without_partial_writes(tmp_path, monkeypatch, length, multiline):
    service, _, _, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    report = service.generate_report(date=DAY, timezone="UTC", wait=True)
    pid = report["projects"][0]["project_id"]
    text = ("- item\n" if multiline else "") + "x" * (length - (5 if multiline else 0))
    edited = service.update_report(report["report_id"], report["revision"], {pid: "Small first paragraph\n\n" + text})
    # The Markdown bullet is formatting, but the entire task paragraph is bounded.
    expected = text.removeprefix("- ")
    if len(expected) > 4000:
        with pytest.raises(ReportError, match="4,000"):
            service.import_report_to_backlog(edited["report_id"])
        assert service.list_backlog_items()["counts"]["total"] == 0
    else:
        imported = service.import_report_to_backlog(edited["report_id"])
        assert expected in [i["text"] for i in imported["items"]]
        assert service.import_report_to_backlog(edited["report_id"])["added_count"] == 0


def test_planner_counts_system_and_correction_prompt_budget(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    service.create_backlog_item("Core", "x" * 3500)
    service.plan_backlog_spread([DAY])
    total = len(BACKLOG_PLAN_PROMPT) + len(json_text(planner.calls[0]))
    assert total > 4000
    service.configure_reports(dict(service.reports.settings(), input_chars=total - 1))
    with pytest.raises(ReportError) as error:
        service.plan_backlog_spread([DAY])
    assert error.value.code == "input_budget" and len(planner.calls) == 1
    service.configure_reports(dict(service.reports.settings(), input_chars=total))
    service.plan_backlog_spread([DAY])
    assert len(planner.calls) == 2


def test_latest_input_budget_is_checked_before_retry(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    service.create_backlog_item("Core", "x" * 4000)
    planner.before_invalid = lambda: service.configure_reports(dict(service.reports.settings(), input_chars=4000))
    with pytest.raises(ReportError) as error:
        service.plan_backlog_spread([DAY])
    assert error.value.code == "input_budget" and len(planner.calls) == 1


def test_json_retry_has_usage_and_stays_within_call_ceiling(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    original = planner.complete
    attempts = []
    def complete(model, system, data, **kwargs):
        kwargs["check"]()
        attempts.append(data)
        if len(attempts) == 1:
            failure = ReportError("model_invalid_json", "broken reply", 502)
            failure.provider_response = {"model": model, "usage": {"prompt_tokens": 12, "completion_tokens": 3}}
            raise failure
        return original(model, system, data, **kwargs)
    planner.complete = complete
    service.configure_reports(dict(service.reports.settings(), max_calls=2))
    service.plan_backlog_spread([DAY])
    with service.store.connection() as conn:
        usage = [dict(r) for r in conn.execute("SELECT failed,input_tokens,output_tokens FROM report_model_usage WHERE stage='plan' ORDER BY timestamp_ms,event_id")]
    assert len(attempts) == len(usage) == 2
    assert any(r["failed"] and r["input_tokens"] == 12 and r["output_tokens"] == 3 for r in usage)


def test_revocation_after_valid_response_does_not_persist_plan(tmp_path, monkeypatch):
    service, planner = make_planner(tmp_path, monkeypatch)
    original = planner.complete
    def complete(*args, **kwargs):
        result = original(*args, **kwargs)
        service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
        return result
    planner.complete = complete
    with pytest.raises(ReportError) as error:
        service.plan_backlog_spread([DAY])
    assert error.value.code == "outbound_disabled" and len(planner.calls) == 1
    assert service.list_backlog_items()["latest_plan"] is None


def test_call_reservations_are_atomic_across_workers():
    settings = {"allow_outbound": True, "max_calls": 3, "input_chars": 4000}
    guard = ModelCallGuard(settings, lambda: settings)
    def reserve(_):
        try:
            return guard.begin({})
        except ReportError as error:
            assert error.code == "call_budget"
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(reserve, range(16)))
    assert sorted(n for n in results if n is not None) == [1, 2, 3]


@pytest.mark.parametrize("change", ["text", "date", "reported", "delete"])
def test_apply_is_all_or_nothing_on_input_version_conflicts(tmp_path, monkeypatch, change):
    service, _ = make_planner(tmp_path, monkeypatch)
    service.create_backlog_item("Other", "second")
    plan = service.plan_backlog_spread([DAY])
    first, second = plan["item_ids"]
    if change == "delete":
        service.delete_backlog_items([first])
    else:
        service.update_backlog_item(first, {"text": "Manual"} if change == "text" else
            {"planned_date": "2026-12-11"} if change == "date" else {"reported": True})
    before = service.list_backlog_items()["items"]
    with pytest.raises(ReportError) as error:
        service.apply_backlog_plan(plan["plan_id"])
    assert error.value.code == "plan_conflict" and error.value.status == 409
    assert [c["item_id"] for c in error.value.conflicts] == [first]
    current = service.list_backlog_items()
    assert current["items"] == before and not current["latest_plan"]["applied"]
    assert next(i for i in current["items"] if i["item_id"] == second)["planned_date"] is None


def test_repeated_application_does_not_restore_old_dates(tmp_path, monkeypatch):
    service, _ = make_planner(tmp_path, monkeypatch)
    plan = service.plan_backlog_spread([DAY])
    assert service.apply_backlog_plan(plan["plan_id"])["applied_items"] == 1
    service.update_backlog_item(plan["item_ids"][0], {"planned_date": "2026-12-11"})
    repeated = service.apply_backlog_plan(plan["plan_id"])
    assert repeated["already_applied"] and repeated["applied_items"] == 0
    assert service.list_backlog_items()["items"][0]["planned_date"] == "2026-12-11"


def test_two_store_instances_apply_the_plan_once(tmp_path, monkeypatch):
    service, _ = make_planner(tmp_path, monkeypatch)
    service.create_backlog_item("Other", "second")
    plan = service.plan_backlog_spread([DAY])
    other = DidWhatService(service.config)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda s: s.apply_backlog_plan(plan["plan_id"]), [service, other]))
    assert sorted(r["applied_items"] for r in results) == [0, 2]
    assert all(i["planned_date"] == DAY for i in service.list_backlog_items()["items"])


def test_legacy_unversioned_plan_is_readable_but_requires_replanning(tmp_path, monkeypatch):
    service, _ = make_planner(tmp_path, monkeypatch)
    plan = service.plan_backlog_spread([DAY])
    with service.store.batch() as conn:
        payload = json.loads(conn.execute("SELECT plan_json FROM report_backlog_plans WHERE plan_id=?", (plan["plan_id"],)).fetchone()[0])
        del payload["item_revisions"]
        conn.execute("UPDATE report_backlog_plans SET plan_json=? WHERE plan_id=?", (json_text(payload), plan["plan_id"]))
    assert service.list_backlog_items()["latest_plan"]["daily_plan"] == plan["daily_plan"]
    with pytest.raises(ReportError) as error:
        service.apply_backlog_plan(plan["plan_id"])
    assert error.value.conflicts[0]["reason"] == "unversioned"
