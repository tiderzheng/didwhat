"""Formal regressions promoted from the original V2 review; offline only."""
from __future__ import annotations

import json
import httpx
import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from report_fixtures import Supplier, ms, put
from report_v2_fixtures import configured, dataset


DAY = "2026-12-04"
TS = ms(DAY + "T10:00:00Z")
MONTH = {"date_from": "2026-12-01", "date_to": "2026-12-31", "timezone": "UTC", "report_type": "monthly"}
WEEK = {"date_from": "2026-12-01", "date_to": "2026-12-07", "timezone": "UTC"}


class ReviewSupplier(Supplier):
    def __init__(self, *, contextual=False, split_states=False):
        self.contextual = contextual
        self.split_states = split_states
        self.keep_rewrite = False
        super().__init__()

    def handle(self, request):
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        self.calls.append(data)
        if "evidence" in data:
            facts = []
            for event in data["evidence"]:
                if event["role"] != "assistant" or event["scope"] != "period":
                    continue
                title = data["session_title"] if self.contextual else "Work"
                work = title + " completed verification" if self.contextual else event["content"]
                facts.append({"title": title, "work": work, "result": "", "difficulty": "", "modules": [title],
                    "status": "blocked" if "ROLLBACK" in event["content"] else "completed",
                    "evidence": [{"evidence_id": event["evidence_id"]}]})
            result = {"facts": facts}
        else:
            ids = list(dict.fromkeys(i for fact in data["facts"] for i in fact["fact_ids"]))
            if self.keep_rewrite:
                # Correct, fully cited rewrite: keep the user's text, do not restore OldFeature.
                result = {"priority": 80, "items": [{"text": "KeepFeature verification passed.", "status": "user_reported", "fact_ids": ids}]}
            elif self.split_states:
                result = {"priority": 80, "items": [{"text": fact["work"], "status": fact["status"], "fact_ids": fact["fact_ids"]}
                    for fact in data["facts"]]}
            else:
                statuses = {fact["status"] for fact in data["facts"]}
                status = next((s for s in ("blocked", "in_progress", "planned", "user_reported", "reviewed", "completed") if s in statuses))
                result = {"priority": 80, "items": [{"text": " | ".join(fact["work"] for fact in data["facts"]), "status": status, "fact_ids": ids}]}
        return httpx.Response(200, json={"id": "review-only", "model": body["model"], "choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(result)}}], "usage": {"prompt_tokens": 5, "completion_tokens": 10}})


@pytest.fixture(autouse=True)
def synthetic_only(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "synthetic-review-only")


def test_new_work_with_same_quote_survives_a_stale_edited_snapshot(tmp_path):
    supplier = ReviewSupplier(contextual=True)
    service, _ = configured(tmp_path, supplier=supplier)
    try:
        uid, _ = put(service, "old-work", [NormalizedMessage(1, "assistant", "Verification passed.", TS)])
        pid = service.get_session_detail(uid)["project_id"]
        daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
        edited = service.update_report(daily["report_id"], daily["revision"], {pid: "Only keep the user's revised note."})
        snapshot = service.save_snapshot(edited["report_id"], edited["revision"])["snapshots"][0]
        put(service, "new-work", [NormalizedMessage(1, "assistant", "Verification passed.", TS + 1000)])
        assert service.get_snapshot(snapshot["snapshot_id"])["stale"]
        before = len(supplier.calls)
        report = error = None
        try:
            report = service.generate_report(**MONTH, wait=True)
        except ReportError as exc:
            error = exc.code
        print("QUOTE_COLLISION", json.dumps({"error": error, "new_extract_requests": [c["session_title"] for c in supplier.calls[before:] if "evidence" in c],
            "write_calls": sum("facts" in c for c in supplier.calls[before:]), "content": report and report["content_md"]}))
        assert error is None, "A distinct new-work fact with a different source was removed by raw-quote equality"
        assert "new-work" in report["content_md"]
    finally:
        service.reports.stop()


def test_manual_deletion_survives_rewrite_confirmation_and_new_evidence(tmp_path):
    supplier = ReviewSupplier()
    service, _ = configured(tmp_path, supplier=supplier)
    try:
        uid, value = put(service, "feature-session", [NormalizedMessage(1, "assistant", "OldFeature passed.", TS),
            NormalizedMessage(2, "assistant", "KeepFeature passed.", TS + 1)])
        pid = service.get_session_detail(uid)["project_id"]
        daily = service.generate_report(date=DAY, timezone="UTC", wait=True)
        edited = service.update_report(daily["report_id"], daily["revision"], {pid: "KeepFeature verification passed."})
        assert edited["projects"][0]["edited"]
        supplier.keep_rewrite = True
        rewritten = service.rewrite_report(edited["report_id"], pid, edited["revision"], "Preserve only the manually retained work.", wait=True)
        assert "OldFeature" not in rewritten["content_md"]
        snapshot = service.save_snapshot(rewritten["report_id"], rewritten["revision"])["snapshots"][0]
        supplier.keep_rewrite = False
        fresh = service.generate_report(**MONTH, wait=True)
        assert "OldFeature" not in fresh["content_md"]
        value.messages.append(NormalizedMessage(3, "assistant", "NewFeature passed.", TS + 2))
        service.store.upsert_session(value, "core", "Core", None)
        assert service.get_snapshot(snapshot["snapshot_id"])["stale"]
        before = len(supplier.calls)
        current = service.generate_report(**MONTH, wait=True)
        print("LOST_MANUAL_PROVENANCE", json.dumps({"edited_after_rewrite": rewritten["projects"][0]["edited"],
            "snapshot_edited": snapshot["provenance"]["edited"], "fresh_snapshot_kept_deletion": "OldFeature" not in fresh["content_md"],
            "writer_facts_after_increment": [f["work"] for c in supplier.calls[before:] for f in c.get("facts", [])],
            "current_content": current["content_md"], "warnings": current["warnings"], "stale": current["stale"]}))
        assert "OldFeature" not in current["content_md"], "Confirmed manual deletion was lost after a correct rewrite and an incremental update"
        assert "NewFeature" in current["content_md"]
    finally:
        service.reports.stop()


def test_project_rewrite_uses_the_current_display_name_after_rename(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=1, days=1)
    try:
        original = service.generate_report(**WEEK, wait=True)
        pid = original["projects"][0]["project_id"]
        service.rename_project("P0", "Renamed", pid)
        read = service.get_report(original["report_id"])
        before = len(supplier.calls)
        result = error = None
        try:
            result = service.rewrite_report(original["report_id"], pid, original["revision"], wait=True)
        except ReportError as exc:
            error = exc.code
        delta = supplier.calls[before:]
        print("RENAME_REWRITE", json.dumps({"report_stale_before_rewrite": read["stale"], "error": error,
            "actual_requests": [{"project_name": c["project_name"], "writing": "facts" in c} for c in delta],
            "report_revision_after": service.get_report(original["report_id"])["revision"]}))
        assert error is None
        assert result["projects"][0]["project_name"] == "Renamed"
        assert delta[0]["project_name"] == "Renamed"
    finally:
        service.reports.stop()


def test_confirmed_daily_snapshots_keep_the_later_rollback_as_current_state(tmp_path):
    supplier = ReviewSupplier(split_states=True)
    service, _ = configured(tmp_path, supplier=supplier)
    try:
        first_day = "2026-12-03"
        put(service, "confirmed-timeline", [NormalizedMessage(1, "assistant", "OPS-42 deployed", ms(first_day + "T10:00:00Z")),
            NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK blocked", TS)])
        for day in (first_day, DAY):
            daily = service.generate_report(date=day, timezone="UTC", wait=True)
            service.save_snapshot(daily["report_id"], daily["revision"])
        before = len(supplier.calls)
        weekly = service.generate_report(**WEEK, wait=True)
        with service.store.connection() as conn:
            payload = json.loads(conn.execute("SELECT payload_json FROM report_materials WHERE kind='period' AND date_from=? AND date_to=?",
                (first_day, DAY)).fetchone()[0])
        history = next(item for item in payload["state_history"] if item["work_id"] == "ticket:OPS-42")
        print("CONFIRMED_TIMELINE", json.dumps({"snapshot_hits": weekly["generation"]["snapshot_hits"],
            "writer_facts": [f for c in supplier.calls[before:] for f in c.get("facts", [])],
            "state_history": history, "references": [f["references"] for f in weekly["projects"][0]["facts"]],
            "report_stale": weekly["stale"]}))
        assert history["current_status"] == "blocked", "Dec-4 confirmed rollback was ordered before Dec-3 confirmed completion"
    finally:
        service.reports.stop()


def test_later_same_source_sequence_blocks_completion_even_with_equal_timestamp(tmp_path):
    supplier = ReviewSupplier(split_states=True)
    service, _ = configured(tmp_path, supplier=supplier)
    try:
        put(service, "same-second", [NormalizedMessage(1, "assistant", "OPS-42 deployed", TS),
            NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK blocked", TS)])
        report = error = None
        try:
            report = service.generate_report(**WEEK, wait=True)
        except ReportError as exc:
            error = exc.code
        print("SAME_TIMESTAMP", json.dumps({"error": error, "items": report and report["projects"][0]["items"],
            "fact_references": report and [{"work": f["work"], "references": f["references"]} for f in report["projects"][0]["facts"]]}))
        if error:
            assert error == "unsupported_report_completion"
        else:
            assert all(item["status"] != "completed" for item in report["projects"][0]["items"]), "Later seq=2 rollback did not invalidate seq=1 completion"
    finally:
        service.reports.stop()


def test_legacy_fallback_does_not_expand_an_empty_retry_selection(tmp_path):
    service, supplier, _ = dataset(tmp_path, projects=2, days=1, max_calls=1)
    try:
        with pytest.raises(ReportError) as first:
            service.generate_report(**WEEK, wait=True)
        assert first.value.code == "call_budget"
        service.configure_reports(dict(service.reports.settings(), engine_v2=False, max_calls=10))
        before = len(supplier.calls)
        report = error = None
        try:
            report = service.retry_report_job(first.value.job_id, project_ids=[], wait=True)
        except ReportError as exc:
            error = exc.code
        print("LEGACY_EMPTY_RETRY", json.dumps({"error": error, "additional_calls": len(supplier.calls) - before,
            "requests": [{"project_name": c["project_name"], "extract": "evidence" in c, "write": "facts" in c} for c in supplier.calls[before:]],
            "report_projects": report and [p["project_name"] for p in report["projects"]]}))
        assert error in {"invalid_project", "engine_v2_disabled"} and len(supplier.calls) == before, "An explicit empty retry selection was ignored in legacy fallback"
    finally:
        service.reports.stop()
