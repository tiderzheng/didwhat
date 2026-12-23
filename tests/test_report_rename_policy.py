"""Historical reads keep their names; an explicit new revision uses the current name."""
import pytest

from report_v2_fixtures import dataset


@pytest.mark.parametrize("v2", [True, False])
def test_explicit_rewrite_uses_current_name_without_mutating_other_historical_drafts(tmp_path, monkeypatch, v2):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-only")
    s, m, _ = dataset(tmp_path, projects=1, days=1)
    try:
        s.configure_reports(dict(s.reports.settings(), engine_v2=v2))
        week = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")
        original = s.generate_report(**week, wait=True)
        historical = s.generate_report(**week, wait=True)
        pid = original["projects"][0]["project_id"]
        s.rename_project("P0", "Renamed", pid)
        assert s.get_report(original["report_id"])["content_md"] == original["content_md"]
        before = len(m.calls)
        rewritten = s.rewrite_report(original["report_id"], pid, original["revision"], wait=True)
        assert rewritten["revision"] == original["revision"] + 1
        assert rewritten["projects"][0]["project_name"] == "Renamed"
        assert [c["project_name"] for c in m.calls[before:]] == ["Renamed"]
        assert not any("evidence" in c for c in m.calls[before:])
        assert s.get_report(historical["report_id"])["content_md"] == historical["content_md"]
    finally:
        s.reports.stop()
