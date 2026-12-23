"""Dense annual reports, full leaf citations, durable local groups and partial retries."""
from collections import Counter
import json
import re

import httpx
import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from report_fixtures import ms, put
from report_v2_fixtures import configured
from test_report_v2_recheck import CompactWriter


YEAR = dict(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-only")
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)


def dense(service, mixed=False):
    messages = []
    for month in range(1, 13):
        timestamp = ms(f"2026-{month:02d}-04T10:00:00Z")
        for k in range(40):
            seq = len(messages) + 1
            text = f"Regression check {seq} passed."
            if mixed:
                ticket = "OPS-42" if k % 2 == 0 else "OPS-43"
                text = f"{ticket} check {seq} " + ("ROLLBACK blocked" if month == 12 and ticket == "OPS-42" else "verified delivery")
            messages.append(NormalizedMessage(seq, "assistant", text, timestamp + k))
    put(service, "regression", messages)


class InterruptedWriter(CompactWriter):
    def __init__(self):
        super().__init__()
        self.failure = True
        self.successful = []
        self.write_count = 0

    def handle(self, request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if "facts" in data:
            self.write_count += 1
            if self.failure and self.write_count >= 5:
                self.calls.append(data)
                raise httpx.ReadTimeout("Synthetic checkpoint failure", request=request)
            self.successful.append(json.dumps(data, sort_keys=True))
        return super().handle(request)


def test_dense_year_resume_only_sends_missing_groups_and_expands_all_480_citations(tmp_path):
    m = InterruptedWriter()
    s, _ = configured(tmp_path, supplier=m)
    try:
        dense(s)
        s.preprocess_report(**YEAR, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=5000))
        preview = s.preflight_report(**YEAR)
        assert preview["estimated_calls"][0] > 5 and preview["projects"][0]["writing_plan"]["mode"] == "reference_tree"
        with pytest.raises(ReportError) as failure:
            s.generate_report(**YEAR, wait=True)
        assert failure.value.code == "provider_timeout"
        accepted = set(m.successful)
        assert len(accepted) == 4
        continued_preview = s.preview_report_resume(failure.value.job_id)
        assert continued_preview["projects"][0]["writing_plan"]["cached_writer_packets"] == 4
        with s.store.connection() as conn:
            assert conn.execute("SELECT count(*) FROM report_materials WHERE kind='reference_group'").fetchone()[0] == 4
        s.reports.stop()
        s = DidWhatService(s.config)
        s.reports.provider_factory = m.provider
        m.failure = False
        before = len(m.calls)
        doc = s.retry_report_job(failure.value.job_id, wait=True)
        project = doc["projects"][0]
        ids = {i for item in project["items"] for i in item["fact_ids"]}
        assert len(ids) == 480 and ids == {f["fact_id"] for f in project["facts"]}
        assert {r["seq"] for item in project["items"] for r in item["references"]} == set(range(1, 481))
        assert all(count == 1 for signature, count in Counter(m.successful).items() if signature in accepted)
        assert not any("evidence" in c for c in m.calls[before:])
        assert any(any(i.startswith("G") for row in c["facts"] for i in row["fact_ids"]) for c in m.calls[before:])
        assert all(len(json.dumps(c, ensure_ascii=False, separators=(",", ":"))) < 5000 for c in m.calls[before:])
        assert len(s.list_reports()["reports"]) == 1 and not doc["stale"]
        assert continued_preview["estimated_calls"][0] <= len(m.calls) - before <= continued_preview["estimated_calls"][1]
        print("DENSE_RESUME", json.dumps({"coverage": len(ids), "retained_groups": len(accepted), "new_extract": 0,
            "new_writes": len(m.calls) - before, "summary_hits": doc["generation"]["summary_cache_hits"],
            "reference_groups": len(project["reference_groups"]), "estimate": preview["estimated_calls"]}))
    finally:
        s.reports.stop()


def test_only_missing_root_is_estimated_and_written_with_one_call_budget(tmp_path):
    class LastRootFailure(InterruptedWriter):
        def handle(self, request):
            data = json.loads(json.loads(request.read())["messages"][-1]["content"])
            if "facts" in data:
                self.write_count += 1
                if self.failure and self.write_count >= 52:
                    self.calls.append(data)
                    raise httpx.ReadTimeout("Synthetic final root failure", request=request)
                self.successful.append(json.dumps(data, sort_keys=True))
            return CompactWriter.handle(self, request)
    s, m = configured(tmp_path, supplier=LastRootFailure())
    try:
        dense(s)
        s.preprocess_report(**YEAR, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=5000))
        with pytest.raises(ReportError) as failure:
            s.generate_report(**YEAR, wait=True)
        assert failure.value.code == "provider_timeout" and len(m.successful) == 51
        preview = s.preview_report_resume(failure.value.job_id)
        assert preview["estimated_calls"] == [1, 5]
        assert preview["projects"][0]["writing_plan"]["cached_writer_packets"] == 51
        s.configure_reports(dict(s.reports.settings(), max_calls=1))
        m.failure = False
        before = len(m.calls)
        doc = s.retry_report_job(failure.value.job_id, wait=True)
        assert len(m.calls) - before == 1 and "facts" in m.calls[-1]
        assert len({i for item in doc["projects"][0]["items"] for i in item["fact_ids"]}) == 480
    finally:
        s.reports.stop()


class TopicWriter(CompactWriter):
    def handle(self, request):
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        if "facts" not in data:
            return super().handle(request)
        self.calls.append(data)
        groups = {}
        for fact in data["facts"]:
            ticket = re.search(r"OPS-\d+", fact["work"])[0]
            groups.setdefault((ticket, fact["status"]), []).extend(fact["fact_ids"])
        out = {"priority": 80, "items": [{"text": ticket + (" rollback, repair blocked" if status == "blocked" else " verified delivery"),
            "status": status, "fact_ids": list(dict.fromkeys(ids))} for (ticket, status), ids in groups.items()]}
        return httpx.Response(200, json={"id": "offline", "model": body["model"], "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(out)}}]})


def test_dense_year_keeps_distinct_work_and_later_rollback_without_losing_refs(tmp_path):
    s, m = configured(tmp_path, supplier=TopicWriter())
    try:
        dense(s, mixed=True)
        s.preprocess_report(**YEAR, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=5000))
        before = len(m.calls)
        doc = s.generate_report(**YEAR, wait=True)
        items = doc["projects"][0]["items"]
        assert len(items) == 2
        assert next(i for i in items if "OPS-42" in i["text"])["status"] == "blocked"
        assert next(i for i in items if "OPS-43" in i["text"])["status"] == "completed"
        assert len({r["seq"] for i in items for r in i["references"]}) == 480
        assert not any("evidence" in c for c in m.calls[before:])
        with s.store.connection() as conn:
            nodes = [json.loads(r[0]) for r in conn.execute("SELECT payload_json FROM report_materials WHERE kind='reference_group'")]
        observed = {event["status"] for node in nodes for history in node["state_history"] if history["work_id"] == "ticket:OPS-42" for event in history["events"]}
        assert observed == {"completed", "blocked"}  # Local nodes retain historical events as well as final status.
    finally:
        s.reports.stop()


def test_ready_year_with_known_insufficient_budget_sends_zero_writing_requests(tmp_path):
    s, m = configured(tmp_path, supplier=CompactWriter())
    try:
        dense(s)
        s.preprocess_report(**YEAR, wait=True)
        s.configure_reports(dict(s.reports.settings(), input_chars=5000, max_calls=10))
        preview = s.preflight_report(**YEAR)
        assert preview["estimated_calls"][0] > 10
        before = len(m.calls)
        with pytest.raises(ReportError) as error:
            s.generate_report(**YEAR, wait=True)
        assert error.value.code == "call_budget" and len(m.calls) == before
        print("KNOWN_BUDGET", json.dumps({"estimate": preview["estimated_calls"], "authorized": 10, "sent": 0}))
    finally:
        s.reports.stop()


def test_dense_ready_default_window_stays_one_direct_writing_call(tmp_path):
    s, m = configured(tmp_path, supplier=CompactWriter())
    try:
        dense(s)
        s.preprocess_report(**YEAR, wait=True)
        before = len(m.calls)
        doc = s.generate_report(**YEAR, wait=True)
        assert len(m.calls) - before == 1 and doc["projects"][0]["writing_plan"]["mode"] == "direct"
        assert len({r["seq"] for i in doc["projects"][0]["items"] for r in i["references"]}) == 480
    finally:
        s.reports.stop()


def test_verified_empty_facts_do_not_estimate_or_send_a_writing_call(tmp_path):
    s, m = configured(tmp_path, supplier=CompactWriter())
    try:
        put(s, "user-only", [NormalizedMessage(1, "user", "Please plan next work.", ms("2026-01-04T10:00:00Z"))])
        s.preprocess_report(**YEAR, wait=True)
        assert not m.calls
        preview = s.preflight_report(**YEAR)
        assert preview["estimated_calls"] == [0, 0] and preview["projects"][0]["state"] == "no_facts"
        with pytest.raises(ReportError) as error:
            s.generate_report(**YEAR, wait=True)
        assert error.value.code == "no_reportable_evidence" and not m.calls
    finally:
        s.reports.stop()
