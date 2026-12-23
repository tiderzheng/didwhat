"""Check legacy artifacts locally; retain trustworthy packets, facts and historical bodies."""
import json

import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_fact_policy import POLICY_REVISION
from didwhat.report_models import ReportError, json_text
from didwhat.service import DidWhatService
from report_fixtures import ms, put
from report_v2_fixtures import configured
from report_acceptance_evidence import record_mock_evidence
from test_report_v2_recheck import CompactWriter
from test_report_v2_review import ReviewSupplier


TS = ms("2026-12-04T10:00:00Z")
WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-cache-only")


def test_legacy_good_groups_refresh_history_and_keep_actual_models_during_missing_only_resume(tmp_path):
    s, m = configured(tmp_path, supplier=CompactWriter())
    try:
        put(s, "large", [NormalizedMessage(i+1, "assistant", f"Check {i} passed", TS+i) for i in range(40)], "P0", "p0")
        put(s, "missing", [NormalizedMessage(1, "assistant", "OTHER-42 passed", TS)], "P1", "p1")
        s.preprocess_report(**WEEK, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=5000))
        minimum = s.preflight_report(**WEEK)["projects"][0]["estimated_calls"][0]
        assert minimum > 1
        s.configure_reports(dict(s.reports.settings(), max_calls=minimum))
        with pytest.raises(ReportError) as failure:
            s.generate_report(**WEEK, wait=True)
        partial = s.get_report_job_projects(failure.value.job_id)["projects"]
        p0 = next(p for p in partial if p["project_name"] == "P0")
        assert failure.value.code == "call_budget" and p0["state"] == "written"
        with s.store.batch() as conn:
            key = conn.execute("SELECT result_key FROM report_project_results WHERE job_id=? AND project_name='P0'", (failure.value.job_id,)).fetchone()[0]
            payload = json.loads(conn.execute("SELECT payload_json FROM report_materials WHERE cache_key=?", (key,)).fetchone()[0])
            payload["policy_revision"] = "scoped-facts-tickets-v2"
            for group in payload["project"]["reference_groups"]:
                group.pop("history_revision", None)
                group.pop("history_key", None)
            conn.execute("UPDATE report_materials SET payload_json=? WHERE cache_key=?", (json_text(payload), key))
        s.reports.stop()
        s = DidWhatService(s.config)
        s.reports.provider_factory = m.provider
        s.configure_reports(dict(s.reports.settings(), max_calls=1, writing_model="write-current"))
        before = len(m.calls)
        doc = s.retry_report_job(failure.value.job_id, wait=True)
        assert [c["project_name"] for c in m.calls[before:]] == ["P1"]
        projects = {p["project_name"]: p for p in doc["projects"]}
        assert projects["P0"]["content_md"] == p0["project"]["content_md"]
        assert projects["P0"]["models"]["writing"]["model"] == "write"
        assert projects["P1"]["models"]["writing"]["model"] == "write-current"
        for group in projects["P0"]["reference_groups"]:
            assert group["history_revision"] == POLICY_REVISION
            with s.store.connection() as conn:
                history = json.loads(conn.execute("SELECT payload_json FROM report_materials WHERE cache_key=?", (group["history_key"],)).fetchone()[0])
            assert {e["fact_id"] for h in history["state_history"] for e in h["events"]} == set(group["fact_ids"])
        # Verifying an old model's recovered output must not cache it under a new model.
        s.configure_reports(dict(s.reports.settings(), max_calls=100))
        before = len(m.calls)
        independent = s.generate_report(**WEEK, wait=True)
        assert len(m.calls) - before == minimum
        assert all(c["project_name"] == "P0" and "facts" in c for c in m.calls[before:])
        assert all(p["models"]["writing"]["model"] == "write-current" for p in independent["projects"])
        print("LEGACY_GROUPS", {"recovered_writes": 1, "recovered_model": "write",
            "new_independent_writes": minimum, "history_revision": POLICY_REVISION})
    finally:
        s.reports.stop()


def test_legacy_chinese_completion_is_invalidated_without_reextracting_or_touching_history(tmp_path, monkeypatch):
    import didwhat.report_v2 as v2
    import didwhat.report_summaries as summaries
    import didwhat.report_fact_policy as policy
    s, m = configured(tmp_path, supplier=ReviewSupplier(split_states=True), max_calls=5)
    try:
        put(s, "tickets", [NormalizedMessage(1, "assistant", "工单OPS-42已回滚 ROLLBACK", TS),
            NormalizedMessage(2, "assistant", "工单OPS-43已上线", TS+1)], "P0", "p0")
        put(s, "valid", [NormalizedMessage(1, "assistant", "Valid check", TS)], "P1", "p1")
        put(s, "missing", [NormalizedMessage(1, "assistant", "Missing check", TS)], "P2", "p2")
        real_identity = policy.work_identity
        with monkeypatch.context() as old:
            old.setattr(v2, "POLICY_REVISION", "pre-independent")
            old.setattr(summaries, "POLICY_REVISION", "pre-independent")
            # Exact old defect: generic module/title merges distinct Chinese-adjacent IDs.
            old.setattr(policy, "work_identity", lambda f: "object:Work" if "工单OPS-" in f["work"] else real_identity(f))
            with pytest.raises(ReportError) as failure:
                s.generate_report(**WEEK, wait=True)
        partial = s.get_report_job_projects(failure.value.job_id)["projects"]
        assert all(i["status"] == "completed" for p in partial if p["project_name"] == "P0" for i in p["project"]["items"])
        s.configure_reports(dict(s.reports.settings(), max_calls=20))
        preview = s.preview_report_resume(failure.value.job_id)
        assert {p["project_name"]: p["can_reuse_completed"] for p in preview["projects"]} == {"P0": False, "P1": True, "P2": False}
        before = len(m.calls)
        doc = s.retry_report_job(failure.value.job_id, wait=True)
        assert [c["project_name"] for c in m.calls[before:]] == ["P0", "P2"]
        assert all("facts" in c for c in m.calls[before:])
        items = next(p for p in doc["projects"] if p["project_name"] == "P0")["items"]
        assert next(i["status"] for i in items if "OPS-42" in i["text"]) == "blocked"
        assert next(i["status"] for i in items if "OPS-43" in i["text"]) == "completed"
        assert s.get_report_job_projects(failure.value.job_id)["projects"] == partial
        print("LEGACY_CHINESE", {"new_extract": 0, "new_writes": ["P0", "P2"], "history_unchanged": True})
    finally:
        s.reports.stop()
