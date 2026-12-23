"""Independent V2 acceptance, only synthetic evidence and offline providers."""
import json
import os
from pathlib import Path
import sys

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from report_fixtures import ms, put
from report_v2_fixtures import configured, dataset
from test_report_retry_boundaries import ObservedSupplier, failed_task
from test_report_v2_review import ReviewSupplier

DAY = "2026-12-04"
TS = ms(DAY + "T10:00:00Z")
WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")


@pytest.fixture(autouse=True)
def offline(monkeypatch, request):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-acceptance")
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)
    import report_v2_fixtures as fixtures
    original = fixtures.configured
    created = []

    def recorded(*args, **kwargs):
        service, supplier = original(*args, **kwargs)
        created.append((service, supplier))
        return service, supplier

    monkeypatch.setattr(fixtures, "configured", recorded)
    monkeypatch.setattr(sys.modules[__name__], "configured", recorded)
    yield
    target = os.environ.get("DIDWHAT_ACCEPTANCE_EVIDENCE_DIR")
    if not target:
        return
    runs = []
    for service, supplier in created:
        with service.store.connection() as conn:
            reports = [service.reports.repo._report(row) for row in conn.execute("SELECT * FROM reports ORDER BY created_at_ms")]
            jobs = [dict(row) for row in conn.execute("SELECT job_id,kind,state,error_code,error_message,progress_json FROM report_jobs ORDER BY created_at_ms")]
            nodes = [dict(row) for row in conn.execute("SELECT cache_key,kind,payload_json FROM report_materials WHERE kind IN ('summary','reference_group','split_plan') ORDER BY created_at_ms")]
        runs.append({"requests": supplier.calls, "urls": getattr(supplier, "urls", []),
            "extract_calls": sum("evidence" in call for call in supplier.calls),
            "write_calls": sum("facts" in call for call in supplier.calls), "reports": reports, "jobs": jobs,
            "nodes": nodes})
    directory = Path(target)
    directory.mkdir(parents=True, exist_ok=True)
    name = request.node.name.replace(" ", "spaced").replace("[", "-").replace("]", "")
    (directory / (name + ".json")).write_text(json.dumps({"synthetic": True, "test": request.node.nodeid,
        "runs": runs}, ensure_ascii=False, indent=2), encoding="utf-8")


def confirm_edit(s, uid, text):
    pid = s.get_session_detail(uid)["project_id"]
    daily = s.generate_report(date=DAY, timezone="UTC", wait=True)
    edited = s.update_report(daily["report_id"], daily["revision"], {pid: text})
    return s.save_snapshot(edited["report_id"], edited["revision"])["snapshots"][0]


def test_excluded_session_cannot_return_through_a_manual_snapshot(tmp_path):
    s, m = configured(tmp_path, supplier=ReviewSupplier(split_states=True))
    try:
        uid, _ = put(s, "excluded", [NormalizedMessage(1, "assistant", "OMIT_731 delivered.", TS)])
        put(s, "kept", [NormalizedMessage(1, "assistant", "Public check.", TS + 1)])
        saved = confirm_edit(s, uid, "OMIT_731 delivered. Public check. Updated wording.")
        assert uid in saved["source_uids"]
        s.set_session_included(uid, False)
        assert s.get_snapshot(saved["snapshot_id"])["stale"]
        before = len(m.calls)
        report = None
        error = None
        try:
            report = s.generate_report(**WEEK, wait=True)
        except ReportError as exc:
            error = exc.code
        actual = m.calls[before:]
        print("EXCLUSION", dict(writes=[f["work"] for c in actual for f in c.get("facts", [])],
                                warnings=report and report["warnings"], error=error))
        assert "OMIT_731" not in json.dumps(actual), "Excluded material sent through stale edited snapshot"
        if report:
            assert "OMIT_731" not in report["content_md"] and "Public check" in report["content_md"]
    finally:
        s.reports.stop()


def test_two_rest_previews_cannot_swap_legacy_approval(tmp_path):
    from fastapi.testclient import TestClient
    from didwhat.api import create_app
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        job = failed_task(s, m, "rewrite")
        app = create_app(s)
        path = f"/api/report-jobs/{job}"
        a, b = [TestClient(app, base_url="http://127.0.0.1:3890") for _ in range(2)]
        for client, host in [(a, "alpha.invalid"), (b, "beta.invalid")]:
            s.configure_reports(dict(s.reports.settings(), base_url=f"https://{host}/v1"))
            preview = client.get(path + "/resume-preview").json()
            assert preview["destination_confirmation_required"]
            assert preview["destinations"]["writing"]["base_url"] == f"https://{host}/v1"
        before = len(m.calls)
        # A confirms what A saw using the older boolean-only contract; B never approved.
        reply = a.post(path + "/retry", json={"approve_destination_change": True})
        if reply.status_code == 202:
            s.reports.wait(reply.json()["job_id"])
        print("PREVIEWS", dict(a="alpha.invalid", b="beta.invalid", status=reply.status_code, sent=m.urls[before:]))
        assert not m.urls[before:] and reply.status_code in (400, 409, 422)
    finally:
        s.reports.stop()


@pytest.mark.parametrize("sep", [" ", ""])
def test_chinese_ticket_after_rollback(tmp_path, sep):
    s, m = configured(tmp_path)
    try:
        put(s, "ops", [NormalizedMessage(1, "assistant", f"工单{sep}OPS-42{sep}已上线", TS),
                       NormalizedMessage(2, "assistant", f"工单{sep}OPS-42{sep}已回滚 ROLLBACK", TS + 1)])
        report = s.generate_report(**WEEK, wait=True)
        items = report["projects"][0]["items"]
        print("TICKET", dict(separator=sep, writer=[(f["work"], f["status"]) for f in m.calls[-1]["facts"]],
                             statuses=[i["status"] for i in items]))
        assert not any(i["status"] == "completed" for i in items)
        assert any(i["status"] == "blocked" for i in items)
    finally:
        s.reports.stop()


class JointEvidence(ReviewSupplier):
    """The second extraction cites both the initial deployment and its rollback."""
    def handle(self, request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if len(data.get("evidence", [])) != 2:
            return super().handle(request)
        self.calls.append(data)
        out = {"facts": [{"title": "OPS-42", "work": "OPS-42 ROLLBACK blocked", "status": "blocked",
                          "modules": [], "result": "", "difficulty": "",
                          "evidence": [{"evidence_id": e["evidence_id"]} for e in data["evidence"]]}]}
        return httpx.Response(200, json={"id": "offline", "model": "extract", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(out)}}]})


def test_joint_old_and_new_references_cannot_erase_a_new_rollback(tmp_path):
    s, m = configured(tmp_path, supplier=JointEvidence(split_states=True))
    try:
        uid, session = put(s, "ops", [NormalizedMessage(1, "assistant", "OPS-42 deployed.", TS)])
        confirm_edit(s, uid, "OPS-42 deployed; awaiting monitoring.")
        session.messages.append(NormalizedMessage(2, "assistant", "OPS-42 ROLLBACK blocked", TS + 1))
        s.store.upsert_session(session, "core", "Core", None)
        before = len(m.calls)
        report = s.generate_report(**WEEK, wait=True)
        project = report["projects"][0]
        print("JOINT", dict(events=[e["seq"] for c in m.calls[before:] for e in c.get("evidence", [])],
                            sent_to_writer=[f["work"] for c in m.calls[before:] for f in c.get("facts", [])],
                            decisions=[d["reason"] for d in project["fact_decisions"]], result=project["content_md"]))
        assert "ROLLBACK" in project["content_md"], "A new blocker vanished when the fact cited one old event too"
        assert any(item["status"] == "blocked" for item in project["items"])
    finally:
        s.reports.stop()


@pytest.mark.parametrize("sep", [" ", ""])
def test_distinct_tickets_in_the_same_module_never_share_completion(tmp_path, sep):
    s, m = configured(tmp_path, supplier=ReviewSupplier(split_states=True))
    try:
        put(s, "ops", [NormalizedMessage(1, "assistant", f"工单{sep}OPS-42{sep}已回滚 ROLLBACK", TS),
                       NormalizedMessage(2, "assistant", f"工单{sep}OPS-43{sep}已上线", TS + 1)])
        report = s.generate_report(**WEEK, wait=True)
        project = report["projects"][0]
        print("DISTINCT", dict(sep=sep, extracted=[(f["work"], f["status"]) for f in project["facts"]],
                              writer=[(f["work"], f["status"]) for f in m.calls[-1]["facts"]]))
        assert next(i["status"] for i in project["items"] if "OPS-42" in i["text"]) == "blocked"
        assert next(i["status"] for i in project["items"] if "OPS-43" in i["text"]) == "completed"
    finally:
        s.reports.stop()


def test_single_extra_fact_does_not_force_a_writer_call_per_active_day(tmp_path):
    from test_report_v2_recheck import CompactWriter
    from didwhat.report_packets import iter_packets
    from didwhat.report_writer_v2 import writer_base, writer_row, writing_inputs
    from didwhat.report_prompts import WRITING_PROMPT
    year = dict(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC", style="balanced")
    s, m = configured(tmp_path, supplier=CompactWriter())
    try:
        start = ms("2026-01-01T10:00:00Z")
        messages = [NormalizedMessage(n+1, "assistant", f"Check {n:03d} " + "x"*685,
                    start + (n//5)*14*86400000 + n) for n in range(117)]
        _, session = put(s, "boundary", messages[:116])
        results = []
        for count in (116, 117):
            if count == 117:
                session.messages.append(messages[-1])
                s.store.upsert_session(session, "core", "Core", None)
            s.preprocess_report(**year, wait=True)
            preview = s.preflight_report(**year)
            before = len(m.calls)
            report = s.generate_report(**year, wait=True)
            project = report["projects"][0]
            assert len({i for item in project["items"] for i in item["fact_ids"]}) == count
            assert all("facts" in c for c in m.calls[before:])
            limit = s.reports.settings()["input_chars"]
            compact, *_ = writing_inputs(project, project["facts"], year, limit)
            direct = list(iter_packets([writer_row(f) for f in compact], writer_base(project, year),
                                       "facts", limit-len(WRITING_PROMPT)-600))
            row = dict(facts=count, window=limit, days=preview["active_project_days"],
                       estimate=preview["estimated_calls"], greedy_packets=len(direct), writes=len(m.calls)-before)
            results.append(row)
            print("BOUNDARY", row)
        # A proposed regression budget: allow 2x the compact leaf count + one root.
        assert results[1]["writes"] <= 2*results[1]["greedy_packets"] + 1
    finally:
        s.reports.stop()


class OneLimitThenHealthy(ReviewSupplier):
    """Transient context limit on the first full packet; seven themes, two checks each."""
    def __init__(self):
        super().__init__(split_states=True)
        self.sizes = []

    def handle(self, request):
        data = json.loads(json.loads(request.read())["messages"][-1]["content"])
        if "facts" not in data:
            return super().handle(request)
        self.sizes.append(len(data["facts"]))
        if len(self.sizes) == 1:
            self.calls.append(data)
            return httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
        if len(self.sizes) <= 3 and len(data["facts"]) == 7:
            return super().handle(request)
        self.calls.append(data)
        groups = {}
        for row in data["facts"]:
            groups.setdefault(row["work"].split()[0], []).extend(row["fact_ids"])
        out = {"priority": 80, "items": [{"text": key + " verified", "status": "completed",
               "fact_ids": list(dict.fromkeys(ids))} for key, ids in groups.items()]}
        return httpx.Response(200, json={"id": "offline", "model": "write", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(out)}}]})


def test_valid_split_children_can_finish_even_if_their_combined_count_exceeds_twelve(tmp_path):
    s, m = configured(tmp_path, supplier=OneLimitThenHealthy())
    try:
        put(s, "context", [NormalizedMessage(i + 1, "assistant", f"OPS-{10+i%7} check {i} passed", TS+i)
                           for i in range(14)])
        doc, job, attempts = None, None, []
        for _ in range(2):
            before = len(m.sizes)
            try:
                doc = s.generate_report(**WEEK, wait=True) if job is None else s.retry_report_job(job, wait=True)
                break
            except ReportError as exc:
                job = exc.job_id
                attempts.append((exc.code, m.sizes[before:]))
        print("SPLIT", dict(errors=attempts, writer_packets=m.sizes))
        assert doc is not None, "A valid 7+7 split is stuck even after the provider recovers"
        items = doc["projects"][0]["items"]
        assert len(items) <= 12 and len({i for item in items for i in item["fact_ids"]}) == 14
    finally:
        s.reports.stop()
