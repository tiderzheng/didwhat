from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from didwhat.api import create_app
from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError, normalize_settings
from report_fixtures import ms, put, seeded


def test_defaults_support_multi_project_weekly_reports():
    settings = normalize_settings({})
    assert settings["max_calls"] == 2000
    assert settings["input_chars"] == 100000
    assert settings["output_tokens"] == 16384
    assert not settings["allow_outbound"] and not settings["schedule"]["enabled"]


def test_explicit_legacy_budgets_are_not_raised_implicitly():
    settings = normalize_settings({"max_calls": 80, "input_chars": 24000, "output_tokens": 4096})
    assert [settings[k] for k in ("max_calls", "input_chars", "output_tokens")] == [80, 24000, 4096]


def test_expanded_limits_support_large_context_and_call_budgets():
    settings = normalize_settings({"max_calls": 10000, "input_chars": 1000000})
    assert settings["max_calls"] == 10000 and settings["input_chars"] == 1000000


@pytest.mark.parametrize("settings", [{"max_calls": 10001}, {"input_chars": 1000001}, {"max_calls": 0}, {"max_calls": True}])
def test_budget_boundaries_still_reject_invalid_values(settings):
    with pytest.raises(ReportError) as failure:
        normalize_settings(settings)
    assert failure.value.code == "invalid_settings"


def test_rest_saves_expanded_budgets_without_a_model_call(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    settings = dict(service.reports.settings(), max_calls=3000, input_chars=500000)
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        response = client.put("/api/report-settings", json={"settings": settings})
        assert response.status_code == 200
        assert response.json()["max_calls"] == 3000 and response.json()["input_chars"] == 500000
    assert not supplier.calls


def test_explicit_retry_beyond_eighty_calls_reuses_all_completed_packets(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    timestamp = ms("2026-12-08T10:00:00Z")
    for number in range(83):
        uid, _ = put(service, f"weekly-{number}", [NormalizedMessage(1, "assistant", f"Delivered unit {number}", timestamp)], "Weekly", "weekly")
    project_id = service.get_session_detail(uid)["project_id"]
    service.configure_reports(dict(service.reports.settings(), max_calls=80))
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-08", timezone="UTC", project_ids=[project_id], wait=True)
    assert failure.value.code == "call_budget" and len(supplier.calls) == 80
    failed = service.list_report_jobs()["jobs"][0]
    service.configure_reports(dict(service.reports.settings(), max_calls=2000))
    report = service.retry_report_job(failed["job_id"], wait=True)
    assert report["generation"]["cache_hits"] == 80
    assert report["generation"]["calls"] == 4 and len(supplier.calls) == 84
    assert len(report["projects"][0]["facts"]) == 83
