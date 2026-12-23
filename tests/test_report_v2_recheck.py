"""Formal regressions promoted from the independent V2 recheck; offline only."""
from __future__ import annotations

from collections import Counter
import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from report_fixtures import ms, put
from report_v2_fixtures import CompleteSupplier, configured, dataset

WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")
DAY = "2026-12-04"
TS = ms(DAY + "T10:00:00Z")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-only")


def test_preprocessing_retry_respects_explicit_selection(tmp_path):
    s, m, rows = dataset(tmp_path, projects=3, days=1, max_calls=1)
    try:
        ids = [s.get_session_detail(uid)["project_id"] for uid, _ in rows]
        with pytest.raises(ReportError) as failure:
            s.preprocess_report(**WEEK, wait=True)
        assert failure.value.code == "call_budget" and len(m.calls) == 1
        chosen = next(pid for pid in ids if pid != m.calls[0]["project_id"])
        s.configure_reports(dict(s.reports.settings(), max_calls=20))
        error = None
        try:
            s.retry_report_job(failure.value.job_id, project_ids=[chosen], wait=True)
        except ReportError as exc:
            error = exc.code
        sent = [c["project_id"] for c in m.calls[1:]]
        print("PREPARE", dict(selected=chosen, actual=sent, error=error))
        assert set(sent) <= {chosen}, "Unselected project evidence reached the provider"
        assert chosen in sent or error in {"invalid_project", "unsupported_retry_scope"}
    finally:
        s.reports.stop()


class HostObserver(CompleteSupplier):
    def __init__(self):
        self.hosts = []
        super().__init__()

    def handle(self, request):
        self.hosts.append(request.url.host)
        return super().handle(request)


def test_rewrite_retry_requires_destination_confirmation(tmp_path):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=HostObserver())
    try:
        draft = s.generate_report(**WEEK, wait=True)
        m.fail_projects = {"P0"}
        with pytest.raises(ReportError) as failure:
            s.rewrite_report(draft["report_id"], draft["projects"][0]["project_id"],
                             draft["revision"], "Rewrite concisely.", wait=True)
        assert set(m.hosts) == {"supplier.invalid"} and "facts" in m.calls[-1]
        before = len(m.calls)
        m.fail_projects.clear()
        s.configure_reports(dict(s.reports.settings(), base_url="https://other.invalid/v1"))
        preview = s.preview_report_resume(failure.value.job_id)
        error = None
        try:
            s.retry_report_job(failure.value.job_id, wait=True)
        except ReportError as exc:
            error = exc.code
        print("REWRITE", dict(confirmation=preview.get("destination_confirmation_required"),
                              sent_to=m.hosts[before:], error=error))
        assert not m.hosts[before:], "New destination received facts before confirmation"
        assert preview.get("destination_confirmation_required") and error == "destination_confirmation_required"
    finally:
        s.reports.stop()


def test_manual_snapshot_warning_survives_cache_hits(tmp_path):
    s, m = configured(tmp_path)
    try:
        uid, session = put(s, "work", [NormalizedMessage(1, "assistant", "Old work.", TS)])
        pid = s.get_session_detail(uid)["project_id"]
        daily = s.generate_report(date=DAY, timezone="UTC", wait=True)
        edited = s.update_report(daily["report_id"], daily["revision"], {pid: "Only manual statement."})
        snapshot = s.save_snapshot(edited["report_id"], edited["revision"])["snapshots"][0]
        session.messages.append(NormalizedMessage(2, "assistant", "New work.", TS + 1))
        s.store.upsert_session(session, "core", "Core", None)
        assert s.get_snapshot(snapshot["snapshot_id"])["stale"]
        results = []
        for options in ({}, {}, {"style": "tech"}):
            before = len(m.calls)
            doc = s.generate_report(**WEEK, **options, wait=True)
            results.append(dict(warnings=doc["warnings"], stale=doc["stale"], sent=len(m.calls)-before,
                                draft_hits=doc["generation"]["writing_cache_hits"],
                                period_hits=doc["generation"]["period_summary_hits"]))
        print("WARNINGS", results)
        assert results[0]["warnings"] and results[1]["draft_hits"] and results[2]["period_hits"]
        assert all(row["warnings"] == results[0]["warnings"] for row in results[1:])
    finally:
        s.reports.stop()


def test_version_lookups_do_not_open_one_connection_per_message(tmp_path):
    counts = []
    for n in (2, 100):
        s, m = configured(tmp_path / str(n))
        try:
            messages = [NormalizedMessage(i, "user", "Check.", TS + i) for i in range(1, n)]
            messages.append(NormalizedMessage(n, "assistant", "Verified.", TS + n))
            put(s, "dense", messages)
            original = s.store.connect
            stats = Counter()

            def connect():
                conn = original()
                stats["connections"] += 1
                def count(sql):
                    if sql.lower().startswith("select content_version from report_message_versions where"):
                        stats["point_queries"] += 1
                conn.set_trace_callback(count)
                return conn

            s.store.connect = connect
            s.generate_report(**WEEK, wait=True)
            stats["requests"] = len(m.calls)
            stats["messages"] = n
            counts.append(dict(stats))
        finally:
            s.reports.stop()
    print("VERSION_LOOKUPS", counts)
    assert all(row["requests"] == 2 for row in counts)
    delta = counts[1]["connections"] - counts[0]["connections"]
    assert delta <= 5, f"Same page and model budget, but 98 more messages added {delta} connections"


class CompactWriter(CompleteSupplier):
    """A single topic; reduce each packet to one short line, keeping ALL citations."""

    def handle(self, request):
        import httpx
        import json
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        if "facts" not in data:
            return super().handle(request)
        self.calls.append(data)
        ids = list(dict.fromkeys(i for fact in data["facts"] for i in fact["fact_ids"]))
        out = {"priority": 80, "items": [{"text": "回归验证通过。", "fact_ids": ids, "status": "completed"}]}
        return httpx.Response(200, json={"id": "offline", "model": body["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(out)}}]})


def test_dense_ready_periods_keep_coverage_with_small_input_window(tmp_path):
    s, m = configured(tmp_path, supplier=CompactWriter())
    try:
        year = dict(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC")
        month = dict(year, date_to="2026-01-31", report_type="monthly")
        messages = []
        for mm in range(1, 13):
            t = ms(f"2026-{mm:02d}-04T10:00:00Z")
            for k in range(40):
                seq = len(messages) + 1
                messages.append(NormalizedMessage(seq, "assistant", f"Regression check {seq} passed.", t+k))
        put(s, "regression", messages)
        s.preprocess_report(**year, wait=True)
        print("PREPARED", len(m.calls))
        results = []
        for selection, limit in ((month, 5000), (year, 5000), (year, 100000)):
            s.configure_reports(dict(s.reports.settings(), input_chars=limit))
            before = len(m.calls)
            preview = s.preflight_report(**selection)
            error = None
            cited = 0
            try:
                doc = s.generate_report(**selection, wait=True)
                cited = len({i for item in doc["projects"][0]["items"] for i in item["fact_ids"]})
            except ReportError as exc:
                error = (exc.code, str(exc))
            new = m.calls[before:]
            row = dict(period=selection["report_type"], limit=limit, estimate=preview["estimated_calls"],
                       extract=sum("evidence" in c for c in new), write=sum("facts" in c for c in new),
                       error=error, cited=cited)
            print("DENSE", row)
            results.append(row)
        assert not any(r["extract"] for r in results)
        assert [r["cited"] for r in results] == [40, 480, 480]
    finally:
        s.reports.stop()
