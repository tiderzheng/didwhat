"""Explicit recovery of rejected fragments, empty days and non-reducing splits."""
import json
import sqlite3

import httpx
import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from didwhat.report_v2 import V2Pipeline
from didwhat.report_writer_v2 import summary_identity
from report_fixtures import put
from report_v2_fixtures import configured
from test_report_mixed_references_tickets import FailedRefinement
from test_report_runtime_merges import fourteen
from test_report_v2_independent_acceptance import DAY, TS, WEEK, confirm_edit
from test_report_v2_review import ReviewSupplier


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "fixture-only")
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)


def test_worker_handle_reuse_does_not_reuse_ownership_or_failed_transactions(tmp_path):
    from didwhat.report_v2_repository import ReportV2Repository
    s, _ = configured(tmp_path)
    store = s.store
    owned = ReportV2Repository(s.reports.repo, "missing", "test-owner")
    with store.reuse_connection():
        with pytest.raises(ValueError):
            with store.batch() as first:
                token = store.transaction_token
                first.execute("INSERT INTO meta VALUES ('transient-review-key','test')")
                with store.connection() as nested:
                    assert nested is first and token is store.transaction_token
                raise ValueError("rollback")
        assert not first.in_transaction
        with store.batch() as second:
            assert first is second and store.transaction_token is not token
            assert not second.execute("SELECT 1 FROM meta WHERE key='transient-review-key'").fetchone()
            with pytest.raises(ReportError):
                owned.owned(second)
    with pytest.raises(sqlite3.ProgrammingError):
        first.execute("SELECT 1")


def test_model_wait_holds_no_sqlite_transaction(tmp_path):
    s, m = configured(tmp_path)
    put(s, "check", [NormalizedMessage(1, "assistant", "Verified", TS)])
    observations = []
    def observe():
        observations.append(s.store.transaction_token)
        with s.store.batch() as conn:
            assert conn.in_transaction
    m.on_request = observe
    try:
        s.generate_report(**WEEK, wait=True)
        assert observations == [None, None]
        assert getattr(s.store._local, "worker_db", None) is None
    finally:
        s.reports.stop()


def test_empty_refinement_then_healthy_explicit_retry(tmp_path):
    s, m = configured(tmp_path, supplier=FailedRefinement(empty=True))
    try:
        uid, session = put(s, "ops", [NormalizedMessage(1, "assistant", "OldFeature verified.", TS)])
        confirm_edit(s, uid, "Only retained decision.")
        session.messages.append(NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK blocked", TS + 1))
        s.store.upsert_session(session, "core", "Core", None)
        with pytest.raises(ReportError) as first:
            s.generate_report(**WEEK, wait=True)
        assert first.value.code == "mixed_reference_gap"
        m.reject = False
        before = len(m.calls)
        error = report = None
        try:
            report = s.retry_report_job(first.value.job_id, wait=True)
        except ReportError as exc:
            error = exc.code
        sent = m.calls[before:]
        print("EMPTY_RETRY", dict(first=first.value.code, retry=error, new_calls=len(sent),
                                 new_sequences=[e["seq"] for c in sent for e in c.get("evidence", [])]))
        assert report is not None, "Explicit retry reused the rejected empty refinement"
        assert "ROLLBACK" in report["content_md"] and "OldFeature" not in report["content_md"]
        assert [e["seq"] for c in sent for e in c.get("evidence", [])] == [2]
    finally:
        s.reports.stop()


def test_last_session_removed_cannot_block_other_days(tmp_path):
    s, m = configured(tmp_path)
    try:
        uid, _ = put(s, "private", [NormalizedMessage(1, "assistant", "OMIT_731 delivered.", TS)])
        pid = s.get_session_detail(uid)["project_id"]
        saved = confirm_edit(s, uid, "OMIT_731 revised.")
        put(s, "next-day", [NormalizedMessage(1, "assistant", "PUBLIC_732 passed.", TS + 86400000)])
        s.set_session_included(uid, False)
        assert s.get_snapshot(saved["snapshot_id"])["stale"]
        before = len(m.calls)
        assert not s.preflight_report(**WEEK)["projects"][0]["requires_snapshot_confirmation"]
        report = s.generate_report(**WEEK, wait=True)
        assert any(i["code"] == "snapshot_empty_day_skipped" for i in report["review_issues"])
        assert not report["snapshot_inputs"]
        assert "OMIT_731" not in json.dumps(m.calls[before:])
        assert report and "PUBLIC_732" in report["content_md"], "No usable reconfirmation for an empty day"
    finally:
        s.reports.stop()


class PersistentLimit(ReviewSupplier):
    """The provider accepts seven rows but rejects larger leaves and parents alike."""
    def __init__(self):
        super().__init__(split_states=True)
        self.sizes = []
        self.limited = True

    def handle(self, request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if "facts" in data:
            self.sizes.append(len(data["facts"]))
            if not self.limited:
                ids = [i for f in data["facts"] for i in f["fact_ids"]]
                result = {"priority": 70, "items": [{"text": "Verified", "status": "completed", "fact_ids": ids}]}
                return httpx.Response(200, json={"model": "write", "choices": [{"finish_reason": "stop",
                    "message": {"content": json.dumps(result)}}]})
            if len(data["facts"]) > 7:
                self.calls.append(data)
                return httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
        return super().handle(request)


def test_persistent_limit_does_not_enter_same_unfinished_split(tmp_path, monkeypatch):
    s, m = configured(tmp_path, supplier=PersistentLimit(), max_calls=16)
    active, cycles, sizes = set(), [], []
    original = V2Pipeline.split_writer

    def guarded(self, model, prompt, data, validator, slot):
        # Only observe the real cache key. Stop on re-entry instead of exhausting
        # the Python stack or repeatedly writing the same local dependencies.
        key = summary_identity(self, data, prompt)[0]
        sizes.append(len(data["facts"]))
        if key in active:
            cycles.append(key)
            raise ReportError("probe_stopped_cycle", "Same unfinished split key entered twice")
        active.add(key)
        try:
            return original(self, model, prompt, data, validator, slot)
        finally:
            active.remove(key)

    monkeypatch.setattr(V2Pipeline, "split_writer", guarded)
    try:
        fourteen(s, rollback=False)
        error = None
        try:
            doc = s.generate_report(**WEEK, wait=True)
            assert len({r["seq"] for i in doc["projects"][0]["items"] for r in i["references"]}) == 14
        except ReportError as exc:
            error = exc.code
            job_id = exc.job_id
        print("PERSISTENT", dict(requests=m.sizes, split_sizes=sizes, active_key_reentered=bool(cycles), error=error))
        assert not cycles, "Re-entered an identical unfinished split without reducing the input"
        if error:
            assert error == "input_budget"
            before = len(m.sizes)
            m.limited = False
            doc = s.retry_report_job(job_id, wait=True)
            assert m.sizes[before:] == [14]
            assert len({r["seq"] for i in doc["projects"][0]["items"] for r in i["references"]}) == 14
    finally:
        s.reports.stop()
