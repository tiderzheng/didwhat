"""Scoped confirmation and caller-local approval at every external entry point."""
import json

import pytest
from fastapi.testclient import TestClient

from didwhat.api import create_app
from didwhat.cli import build_parser
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage
from didwhat.report_cli import run_report_command
from didwhat.report_models import ReportError
from report_fixtures import ms, put
from report_v2_fixtures import configured, dataset
from test_report_retry_boundaries import ObservedSupplier, failed_task
from test_report_v2_independent_acceptance import confirm_edit


DAY = "2026-12-04"
TS = ms(DAY + "T10:00:00Z")
WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-acceptance")
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)


@pytest.mark.parametrize("path", ["generate", "preprocess", "style", "resume"])
def test_scope_shrink_requires_confirmation_before_any_send_and_keeps_public_facts(tmp_path, path):
    s, m = configured(tmp_path)
    try:
        uid, _ = put(s, "excluded", [NormalizedMessage(1, "assistant", "OMIT_731 delivered.", TS)])
        kept, _ = put(s, "kept", [NormalizedMessage(1, "assistant", "Public check.", TS + 1)])
        snapshot = confirm_edit(s, uid, "OMIT_731 delivered. Public check. Updated wording.")
        historical_id = snapshot["provenance"]["report_id"]
        historical = s.get_report(historical_id)
        s.set_session_included(uid, False)
        preview = s.preflight_report(**WEEK)
        assert preview["projects"][0]["requires_snapshot_confirmation"]
        assert preview["projects"][0]["state"] == "snapshot_reconfirmation"
        before = len(m.calls)
        with pytest.raises(ReportError) as failed:
            if path == "preprocess":
                s.preprocess_report(**WEEK, wait=True)
            else:
                s.generate_report(**WEEK, **({"style": "tech"} if path == "style" else {}), wait=True)
        assert failed.value.code == "snapshot_scope_changed" and len(m.calls) == before
        if path == "resume":
            resume = s.preview_report_resume(failed.value.job_id)
            assert not resume["projects"][0]["can_reuse_completed"]
            with pytest.raises(ReportError) as again:
                s.retry_report_job(failed.value.job_id, wait=True)
            assert again.value.code == "snapshot_scope_changed" and len(m.calls) == before
        assert s.get_session_detail(kept)["included_in_report"]
        saved = s.get_report(historical_id)
        assert saved["content_md"] == historical["content_md"] and saved["revision"] == historical["revision"]
        # Reconfirm the current, narrower day. Previously verified public facts survive.
        current = s.generate_report(date=DAY, timezone="UTC", wait=True)
        assert "Public check" in current["content_md"] and "OMIT_731" not in current["content_md"]
        s.save_snapshot(current["report_id"], current["revision"])
        result = s.retry_report_job(failed.value.job_id, wait=True)
        assert not any("OMIT_731" in json.dumps(c) for c in m.calls[before:])
        assert not any("evidence" in c for c in m.calls[before:])
        if path != "preprocess":
            assert "Public check" in result["content_md"] and "OMIT_731" not in result["content_md"]
        print("SCOPED_CONFIRMATION", {"path": path, "blocked_sends": 0,
            "new_extract": 0, "writes_after_reconfirmation": sum("facts" in c for c in m.calls[before:])})
    finally:
        s.reports.stop()


def call_mcp(mcp, name, args):
    return mcp._call_tool(name, args)


@pytest.mark.parametrize("other_client", ["rest", "mcp"])
def test_interleaved_previews_require_the_callers_explicit_target(tmp_path, other_client):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        job = failed_task(s, m, "rewrite")
        path = f"/api/report-jobs/{job}"
        app, mcp = create_app(s), DidWhatMCPServer(s)
        a, b = [TestClient(app, base_url="http://127.0.0.1:3890") for _ in range(2)]
        s.configure_reports(dict(s.reports.settings(), base_url="https://alpha.invalid/v1"))
        alpha = a.get(path + "/resume-preview").json()
        s.configure_reports(dict(s.reports.settings(), base_url="https://beta.invalid/v1"))
        beta = b.get(path + "/resume-preview").json() if other_client == "rest" else call_mcp(mcp, "preview_report_resume", {"job_id": job})
        # Even an unrelated direct caller's current preview cannot authorize A.
        s.preview_report_resume(job)
        before = len(m.calls)
        absent = a.post(path + "/retry", json={"approve_destination_change": True})
        old = a.post(path + "/retry", json={"approve_destination_change": True, "expected_destinations": alpha["destinations"]})
        assert absent.status_code == old.status_code == 409 and len(m.calls) == before
        body = {"approve_destination_change": True, "expected_destinations": beta["destinations"]}
        if other_client == "rest":
            reply = b.post(path + "/retry", json=body)
            assert reply.status_code == 202
            report = s.reports.wait(reply.json()["job_id"])
        else:
            report = call_mcp(mcp, "retry_report_job", dict(body, job_id=job, wait=True))
        assert report["report_id"] and m.urls[before:] == ["https://beta.invalid/v1/chat/completions"]
        print("CROSS_CLIENT", {"client": other_client, "unapproved_sends": 0, "actual_urls": m.urls[before:]})
    finally:
        s.reports.stop()


@pytest.mark.parametrize("client", ["rest", "mcp"])
def test_unchanged_destination_preserves_old_external_retry(tmp_path, client):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        job = failed_task(s, m, "rewrite")
        before = len(m.calls)
        if client == "rest":
            reply = TestClient(create_app(s), base_url="http://127.0.0.1:3890").post(f"/api/report-jobs/{job}/retry", json={})
            assert reply.status_code == 202
            s.reports.wait(reply.json()["job_id"])
        else:
            call_mcp(DidWhatMCPServer(s), "retry_report_job", {"job_id": job, "wait": True})
        assert m.urls[before:] == ["https://supplier.invalid/v1/chat/completions"]
    finally:
        s.reports.stop()


def test_cli_cannot_borrow_a_preview_in_the_same_service(tmp_path, capsys):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        job = failed_task(s, m, "rewrite")
        s.configure_reports(dict(s.reports.settings(), base_url="https://beta.invalid/v1"))
        preview = s.preview_report_resume(job)
        before = len(m.calls)
        args = build_parser().parse_args(["report-job", job, "--retry", "--approve-destination-change", "--json"])
        assert run_report_command(args, s) != 0 and len(m.calls) == before
        capsys.readouterr()
        args = build_parser().parse_args(["report-job", job, "--retry", "--approve-destination-change", "--expected-destinations",
            json.dumps(preview["destinations"]), "--json"])
        assert run_report_command(args, s) == 0 and m.urls[before:] == ["https://beta.invalid/v1/chat/completions"]
    finally:
        s.reports.stop()


def test_external_preview_does_not_overwrite_the_local_preview(tmp_path):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        job = failed_task(s, m, "rewrite")
        s.configure_reports(dict(s.reports.settings(), base_url="https://alpha.invalid/v1"))
        s.preview_report_resume(job)
        s.configure_reports(dict(s.reports.settings(), base_url="https://beta.invalid/v1"))
        call_mcp(DidWhatMCPServer(s), "preview_report_resume", {"job_id": job})
        before = len(m.calls)
        with pytest.raises(ReportError) as denied:
            s.retry_report_job(job, approve_destination_change=True, wait=True)
        assert denied.value.code == "destination_confirmation_required" and len(m.calls) == before
    finally:
        s.reports.stop()
