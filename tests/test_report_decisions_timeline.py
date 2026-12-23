"""Human decisions, evidence identity, partial time orders and old-cache semantics."""
import json

import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_decisions import superseded
from didwhat.report_fact_policy import current_status, later_than, state_history, validate_current_completion
from didwhat.report_models import ReportError, json_text
from report_fixtures import ms, put
from report_v2_fixtures import configured, dataset
from test_report_v2_review import ReviewSupplier


DAY = "2026-12-04"
TS = ms(DAY + "T10:00:00Z")
WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-only")


def fact(seq=1, source="s", timestamp=TS, status="completed", day=None):
    ref = {"kind": "session", "source_id": source, "seq": seq, "timestamp_ms": timestamp}
    if day:
        ref = {"kind": "snapshot", "date": day, "timezone": "Asia/Shanghai"}
    return {"fact_id": f"{source}:{seq}:{day}", "work": "OPS-42 delivery", "status": status, "references": [ref]}


def test_evidence_replacement_requires_source_sequence_version_and_exact_span():
    old = {"kind": "session", "source_id": "old", "seq": 1, "content_version": "v1", "quote_offset": 0, "raw_quote": "Verification passed."}
    assert superseded(dict(old), old)
    for change in ({"source_id": "new"}, {"seq": 2}, {"content_version": "v2"}, {"quote_offset": 20}):
        assert not superseded(dict(old, **change), old)
    legacy = {k: v for k, v in old.items() if k != "content_version"}
    assert superseded(old, legacy)
    assert not superseded(dict(old, source_id="new"), legacy)
    assert not superseded(dict(old, raw_quote="New work"), legacy)
    assert not superseded(old, {"kind": "session", "uid": "u", "seq": 1, "raw_quote": old["raw_quote"]})


def test_timeline_orders_known_days_and_same_source_sequences_but_retains_ambiguity():
    complete = fact()
    rollback = fact(seq=2, status="blocked")
    assert later_than(rollback, complete) and not later_than(complete, rollback)
    assert current_status([complete, rollback]) == "blocked"
    assert [e["status"] for e in state_history([rollback, complete])[0]["events"]] == ["completed", "blocked"]
    other_source = fact(seq=200, source="other", status="blocked")
    assert not later_than(other_source, complete)
    assert current_status([complete, other_source]) == "conflicted"
    with pytest.raises(ReportError):
        validate_current_completion({"status": "completed"}, [complete], [complete, other_source])
    unknown = fact(source="unknown", timestamp=None, status="blocked")
    assert not later_than(complete, unknown) and current_status([complete, unknown]) == "conflicted"
    dec3, dec4 = fact(day="2026-12-03"), fact(day=DAY, status="blocked")
    assert later_than(dec4, dec3) and current_status([dec3, dec4]) == "blocked"


def test_old_rewritten_snapshot_recovers_manual_provenance_without_changing_history(tmp_path):
    m = ReviewSupplier()
    s, _ = configured(tmp_path, supplier=m)
    try:
        uid, session = put(s, "manual", [NormalizedMessage(1, "assistant", "OldFeature passed.", TS)])
        pid = s.get_session_detail(uid)["project_id"]
        daily = s.generate_report(date=DAY, timezone="UTC", wait=True)
        edited = s.update_report(daily["report_id"], daily["revision"], {pid: "Only retained decision."})
        m.keep_rewrite = True
        rewritten = s.rewrite_report(edited["report_id"], pid, edited["revision"], wait=True)
        snapshot = s.save_snapshot(rewritten["report_id"], rewritten["revision"])["snapshots"][0]
        # Exact old defect: a rewrite retained edit: facts but reset the edited flag.
        snapshot["provenance"]["edited"] = False
        snapshot.pop("manual_decision")
        with s.store.batch() as conn:
            conn.execute("UPDATE report_snapshots SET payload_json=? WHERE snapshot_id=?", (json_text(snapshot), snapshot["snapshot_id"]))
        session.messages.append(NormalizedMessage(2, "assistant", "NewFeature passed.", TS + 1))
        s.store.upsert_session(session, "core", "Core", None)
        m.keep_rewrite = False
        before = len(m.calls)
        monthly = s.generate_report(**WEEK, wait=True)
        assert "OldFeature" not in monthly["content_md"] and "NewFeature" in monthly["content_md"]
        assert monthly["warnings"] and monthly["projects"][0]["fact_decisions"]
        writer = [c for c in m.calls[before:] if "facts" in c]
        assert all("OldFeature" not in json.dumps(c) for c in writer)
        historical = s.get_report(edited["report_id"])
        assert historical["content_md"] == rewritten["content_md"] and historical["revision"] == rewritten["revision"]
    finally:
        s.reports.stop()


def test_reconfirmation_clears_the_same_structured_issue_on_every_cache_path(tmp_path):
    s, m = configured(tmp_path)
    try:
        uid, session = put(s, "manual", [NormalizedMessage(1, "assistant", "Old work", TS)])
        pid = s.get_session_detail(uid)["project_id"]
        daily = s.generate_report(date=DAY, timezone="UTC", wait=True)
        edited = s.update_report(daily["report_id"], daily["revision"], {pid: "Retained manual work"})
        s.save_snapshot(edited["report_id"], edited["revision"])
        session.messages.append(NormalizedMessage(2, "assistant", "New work", TS + 1))
        s.store.upsert_session(session, "core", "Core", None)
        s.preprocess_report(**WEEK, wait=True)
        first = s.generate_report(**WEEK, wait=True)
        hot = s.generate_report(**WEEK, wait=True)
        styled = s.generate_report(**WEEK, style="tech", wait=True)
        assert first["review_issues"] and first["review_issues"] == hot["review_issues"] == styled["review_issues"]
        assert first["warnings"] == hot["warnings"] == styled["warnings"]
        current = s.generate_report(date=DAY, timezone="UTC", wait=True)
        current = s.update_report(current["report_id"], current["revision"], {pid: "Retained manual work and new work"})
        s.save_snapshot(current["report_id"], current["revision"])
        refreshed = s.generate_report(**WEEK, wait=True)
        assert not refreshed["review_issues"] and not refreshed["warnings"]
    finally:
        s.reports.stop()


def test_old_resume_invalidates_only_bad_semantics_not_trusted_facts_or_other_projects(tmp_path, monkeypatch):
    import didwhat.report_v2 as v2
    import didwhat.report_summaries as summaries
    import didwhat.report_fact_policy as policy
    import didwhat.report_writer_v2 as writer
    from didwhat.service import DidWhatService
    m = ReviewSupplier(split_states=True)
    s, _ = configured(tmp_path, supplier=m, max_calls=5)
    try:
        put(s, "P0-timeline", [NormalizedMessage(1, "assistant", "OPS-42 deployed", TS),
            NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK", TS)], "P0", "p0")
        put(s, "P1-valid", [NormalizedMessage(1, "assistant", "OTHER_DELIVERY", TS)], "P1", "p1")
        put(s, "P2-missing", [NormalizedMessage(1, "assistant", "MISSING_DELIVERY", TS)], "P2", "p2")
        # Reproduce the original implementation's writer/timeline semantics in an
        # isolated seed job; no assertion or repaired production path is weakened.
        with monkeypatch.context() as old:
            old.setattr(v2, "POLICY_REVISION", "pre-recheck")
            old.setattr(summaries, "POLICY_REVISION", "pre-recheck")
            old.setattr(writer, "writer_context", lambda facts: facts)
            old.setattr(policy, "validate_current_completion", lambda *args: None)
            old.setattr(writer, "validate_current_completion", lambda *args: None)
            with pytest.raises(ReportError) as failed:
                s.generate_report(**WEEK, wait=True)
        assert failed.value.code == "call_budget"
        partial = s.get_report_job_projects(failed.value.job_id)["projects"]
        assert sum(p["state"] == "written" for p in partial) == 2
        assert any(i["status"] == "completed" for p in partial if p["project_name"] == "P0" for i in p["project"]["items"])
        s.reports.stop()
        s = DidWhatService(s.config)
        s.reports.provider_factory = m.provider
        s.configure_reports(dict(s.reports.settings(), max_calls=20))
        preview = s.preview_report_resume(failed.value.job_id)
        reusable = {p["project_name"]: p["can_reuse_completed"] for p in preview["projects"]}
        assert reusable == {"P0": False, "P1": True, "P2": False}
        before = len(m.calls)
        current = s.retry_report_job(failed.value.job_id, wait=True)
        assert sum("evidence" in c for c in m.calls[before:]) == 0
        assert [c["project_name"] for c in m.calls[before:] if "facts" in c] == ["P0", "P2"]
        assert all(i["status"] == "blocked" for p in current["projects"] if p["project_name"] == "P0" for i in p["items"])
        assert s.get_report_job_projects(failed.value.job_id)["projects"] == partial
        print("POLICY_RECOVERY", json.dumps({"reusable": reusable, "extract": 0, "writes": [c["project_name"] for c in m.calls[before:]]}))
    finally:
        s.reports.stop()
