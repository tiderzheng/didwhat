"""New cited spans stay traceable, and ticket identity never depends on Chinese spacing."""
import json

import httpx
import pytest

from didwhat.models import NormalizedMessage
from didwhat.report_fact_policy import current_status, later_than, work_identity
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from report_fixtures import ms, put
from report_v2_fixtures import configured
from test_report_v2_independent_acceptance import JointEvidence, confirm_edit


DAY = "2026-12-04"
TS = ms(DAY + "T10:00:00Z")
WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-acceptance")
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)


@pytest.mark.parametrize("text", ["工单OPS-42已回滚", "工单 OPS-42 已回滚", "（OPS-42）：回滚", "ops-42, rollback"])
def test_ticket_boundaries_use_identifier_characters_not_unicode_word_boundaries(text):
    assert work_identity({"title": "Work", "work": text, "modules": ["backend"]}) == "ticket:OPS-42"


def test_distinct_and_multiple_ticket_ids_do_not_fall_back_to_a_shared_module():
    base = {"title": "Work", "modules": ["backend"]}
    first = work_identity(dict(base, work="工单OPS-42已回滚"))
    second = work_identity(dict(base, work="工单OPS-43已上线"))
    both = work_identity(dict(base, work="OPS-42 / OPS-43"))
    assert len({first, second, both}) == 3
    assert work_identity(dict(base, work="login rollback")) != work_identity(dict(base, work="billing shipped"))
    assert not work_identity(dict(base, work="prefix_OPS-42suffix")).startswith("ticket:")


def test_a_new_same_source_event_follows_the_confirmed_observation_not_the_whole_day():
    old = {"work": "OPS-42 deployed", "status": "user_reported", "references": [{"kind": "snapshot",
        "date": DAY, "timezone": "UTC", "covered_source_positions": [["a", 1, TS]]}]}
    new = {"work": "OPS-42 rollback", "status": "blocked", "references": [{"kind": "session",
        "source_id": "a", "seq": 2, "timestamp_ms": TS + 1}]}
    assert later_than(new, old) and current_status([old, new]) == "blocked"
    other = dict(new, references=[dict(new["references"][0], source_id="b")])
    assert not later_than(other, old) and current_status([old, other]) == "conflicted"


def test_mixed_refinement_preserves_the_original_package_and_reuses_valid_new_facts(tmp_path):
    s, m = configured(tmp_path, supplier=JointEvidence(split_states=True))
    try:
        uid, session = put(s, "ops", [NormalizedMessage(1, "assistant", "OldFeature verified.", TS)])
        confirm_edit(s, uid, "Only retained decision.")
        session.messages.append(NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK blocked", TS + 1))
        s.store.upsert_session(session, "core", "Core", None)
        before = len(m.calls)
        doc = s.generate_report(**WEEK, wait=True)
        sent = m.calls[before:]
        assert [sorted(e["seq"] for e in c["evidence"]) for c in sent if "evidence" in c] == [[1, 2], [2]]
        assert all("OldFeature" not in json.dumps(c) for c in sent if "facts" in c)
        project = doc["projects"][0]
        assert any(i["status"] == "blocked" and any(r.get("seq") == 2 for r in i["references"]) for i in project["items"])
        decision = next(d for d in project["fact_decisions"] if d["reason"] == "mixed_reference_reextraction")
        with s.store.connection() as conn:
            retained = json.loads(conn.execute("SELECT payload_json FROM report_facts WHERE fact_id=? LIMIT 1", (decision["fact_id"],)).fetchone()[0])
        assert {r["seq"] for r in retained["references"]} == {1, 2}
        s.reports.stop()
        s = DidWhatService(s.config)
        s.reports.provider_factory = m.provider
        before = len(m.calls)
        hot = s.generate_report(**WEEK, wait=True)
        assert len(m.calls) == before and hot["content_md"] == doc["content_md"]
        styled = s.generate_report(**WEEK, style="tech", wait=True)
        assert len(m.calls) - before == 1 and "facts" in m.calls[-1]
        assert styled["projects"][0]["fact_decisions"] == project["fact_decisions"]
        assert "OldFeature" not in styled["content_md"]
        print("MIXED_CACHE", {"original_refs": [1, 2], "derived_refs": [2], "hot_calls": 0, "style_calls": 1})
    finally:
        s.reports.stop()


class FailedRefinement(JointEvidence):
    def __init__(self, empty=False):
        super().__init__(split_states=True)
        self.reject = True
        self.empty = empty

    def handle(self, request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if self.reject and len(data.get("evidence", [])) == 1 and "ROLLBACK" in data["evidence"][0]["content"]:
            self.calls.append(data)
            if self.empty:
                return httpx.Response(200, json={"id": "offline", "model": "extract", "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"facts":[]}'}}]})
            return httpx.Response(503, headers={"retry-after": "0"}, json={"error": {"message": "Synthetic refinement failure"}})
        return super().handle(request)


@pytest.mark.parametrize("empty", [False, True])
def test_refinement_failure_is_an_explicit_gap_and_other_projects_remain_available(tmp_path, empty):
    s, m = configured(tmp_path, supplier=FailedRefinement(empty))
    try:
        uid, session = put(s, "ops", [NormalizedMessage(1, "assistant", "OldFeature verified.", TS)], "P0", "p0")
        put(s, "healthy", [NormalizedMessage(1, "assistant", "OTHER-42 verified", TS)], "P1", "p1")
        confirm_edit(s, uid, "Only retained decision.")
        session.messages.append(NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK blocked", TS + 1))
        s.store.upsert_session(session, "p0", "P0", None)
        with pytest.raises(ReportError) as failed:
            s.generate_report(**WEEK, wait=True)
        assert failed.value.code == ("mixed_reference_gap" if empty else "provider_temporary")
        partial = s.get_report_job_projects(failed.value.job_id)["projects"]
        assert next(p for p in partial if p["project_name"] == "P0")["state"] == "failed"
        healthy = next(p for p in partial if p["project_name"] == "P1")
        assert healthy["state"] == "written"
        if not empty:
            m.reject = False
            before = len(m.calls)
            final = s.retry_report_job(failed.value.job_id, wait=True)
            delta = m.calls[before:]
            assert sum("evidence" in c for c in delta) == sum("facts" in c for c in delta) == 1
            assert [e["seq"] for c in delta for e in c.get("evidence", [])] == [2]
            assert next(p for p in final["projects"] if p["project_name"] == "P1")["content_md"] == healthy["project"]["content_md"]
            assert "OldFeature" not in final["content_md"]
            print("MIXED_RECOVERY", {"new_extract": 1, "new_write": 1, "reused_project": "P1", "new_sequences": [2]})
    finally:
        s.reports.stop()
