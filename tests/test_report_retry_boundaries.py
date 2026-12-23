"""Every retry uses the same explicit scope and destination approval contract."""
import json

import pytest
from fastapi.testclient import TestClient

from didwhat.api import create_app
from didwhat.cli import build_parser
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.report_cli import run_report_command
from didwhat.report_models import ReportError
from report_v2_fixtures import CompleteSupplier, dataset


WEEK = dict(date_from="2026-12-01", date_to="2026-12-07", timezone="UTC")


class ObservedSupplier(CompleteSupplier):
    def __init__(self):
        self.hosts = []
        self.urls = []
        super().__init__()

    def handle(self, request):
        self.hosts.append(request.url.host)
        self.urls.append(str(request.url))
        return super().handle(request)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "offline-only")
    monkeypatch.setattr("didwhat.generation._backoff_seconds", lambda *args: 0)


def failed_task(service, supplier, kind):
    if kind == "rewrite":
        draft = service.generate_report(**WEEK, wait=True)
        supplier.fail_projects = {"P0"}
        action = lambda: service.rewrite_report(draft["report_id"], draft["projects"][0]["project_id"], draft["revision"], wait=True)
    else:
        service.configure_reports(dict(service.reports.settings(), max_calls=1))
        action = lambda: (service.preprocess_report if kind == "preprocess" else service.generate_report)(**WEEK, wait=True)
    with pytest.raises(ReportError) as failure:
        action()
    supplier.fail_projects.clear()
    service.configure_reports(dict(service.reports.settings(), max_calls=20))
    return failure.value.job_id


@pytest.mark.parametrize("v2,kind", [(True, "generate"), (False, "generate"), (True, "preprocess"), (True, "rewrite"), (False, "rewrite")])
@pytest.mark.parametrize("selection", [[], ["outside"], [None], [["bad"]]])
def test_invalid_retry_selection_sends_nothing(tmp_path, v2, kind, selection):
    s, m, _ = dataset(tmp_path, projects=2 if kind == "preprocess" else 1, days=1)
    try:
        s.configure_reports(dict(s.reports.settings(), engine_v2=v2))
        job = failed_task(s, m, kind)
        before = len(m.calls)
        with pytest.raises(ReportError) as error:
            s.retry_report_job(job, project_ids=selection, wait=True)
        assert error.value.code == "invalid_project" and len(m.calls) == before
    finally:
        s.reports.stop()


@pytest.mark.parametrize("kind", ["generate", "preprocess"])
@pytest.mark.parametrize("concurrency", [1, 3])
@pytest.mark.parametrize("mode", ["missing", "all"])
def test_subset_retry_keeps_unselected_missing_projects_resumable(tmp_path, kind, concurrency, mode):
    s, m, rows = dataset(tmp_path, projects=3, days=1, concurrency=concurrency)
    try:
        job = failed_task(s, m, kind)
        ids = [s.get_session_detail(uid)["project_id"] for uid, _ in rows]
        selected = ids[1]
        before = len(m.calls)
        with pytest.raises(ReportError) as missing:
            s.retry_report_job(job, project_ids=[selected], mode=mode, wait=True)
        assert missing.value.code == "project_not_retried"
        assert {c["project_id"] for c in m.calls[before:]} <= {selected}
        state = s.get_report_job_projects(missing.value.job_id)["projects"]
        assert any(p["error"] and p["error"]["code"] == "project_not_retried" for p in state)
        before = len(m.calls)
        s.retry_report_job(missing.value.job_id, wait=True)
        assert selected not in {c["project_id"] for c in m.calls[before:]}
        print("SUBSET", json.dumps({"kind": kind, "concurrency": concurrency, "selected": selected,
            "later_sent": [c["project_id"] for c in m.calls[before:]]}))
    finally:
        s.reports.stop()


@pytest.mark.parametrize("v2,kind", [(True, "generate"), (False, "generate"), (True, "preprocess"), (True, "rewrite"), (False, "rewrite")])
def test_destination_confirmation_is_bound_to_preview_for_every_task(tmp_path, v2, kind):
    s, m, _ = dataset(tmp_path, projects=2 if kind == "preprocess" else 1, days=1, supplier=ObservedSupplier())
    try:
        s.configure_reports(dict(s.reports.settings(), engine_v2=v2))
        job = failed_task(s, m, kind)
        s.configure_reports(dict(s.reports.settings(), base_url="https://first-new.invalid/v1"))
        preview = s.preview_report_resume(job)
        assert preview["destination_confirmation_required"]
        before = len(m.hosts)
        with pytest.raises(ReportError) as denied:
            s.retry_report_job(job, wait=True)
        assert denied.value.code == "destination_confirmation_required"
        s.configure_reports(dict(s.reports.settings(), base_url="https://second-new.invalid/v1"))
        with pytest.raises(ReportError) as changed:
            s.retry_report_job(job, approve_destination_change=True, expected_destinations=preview["destinations"], wait=True)
        assert changed.value.code == "destination_confirmation_required" and len(m.hosts) == before
        # The legacy bool also remains bound to the last explicit in-process preview.
        with pytest.raises(ReportError):
            s.retry_report_job(job, approve_destination_change=True, wait=True)
        current = s.preview_report_resume(job)
        result = s.retry_report_job(job, approve_destination_change=True, expected_destinations=current["destinations"], wait=True)
        assert set(m.hosts[before:]) == {"second-new.invalid"}
        print("DESTINATIONS", json.dumps({"engine": 2 if v2 else 1, "kind": kind, "sent_to": m.hosts[before:],
            "projects": [c["project_name"] for c in m.calls[before:]], "result": result.get("report_id"),
            "requests": [{"project_id": c.get("project_id"), "project_name": c["project_name"],
                "stage": "extract" if "evidence" in c else "write", "url": m.urls[before + i]}
                for i, c in enumerate(m.calls[before:])]}))
    finally:
        s.reports.stop()


@pytest.mark.parametrize("v2", [True, False])
def test_destination_change_after_enqueue_stops_before_send(tmp_path, v2, monkeypatch):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        s.configure_reports(dict(s.reports.settings(), engine_v2=v2))
        job = failed_task(s, m, "rewrite")
        monkeypatch.setattr(s.reports, "start", lambda: None)
        queued = s.retry_report_job(job)
        before = len(m.hosts)
        s.configure_reports(dict(s.reports.settings(), base_url="https://changed-after-enqueue.invalid/v1"))
        with pytest.raises(ReportError) as denied:
            s.reports.wait(queued["job_id"])
        assert denied.value.code == "destination_changed" and len(m.hosts) == before
    finally:
        s.reports.stop()


def test_retry_confirmation_has_equivalent_rest_mcp_cli_inputs(tmp_path, capsys):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        job = failed_task(s, m, "rewrite")
        s.configure_reports(dict(s.reports.settings(), base_url="https://new.invalid/v1"))
        mcp = DidWhatMCPServer(s)
        preview = mcp._call_tool("preview_report_resume", {"job_id": job})
        with TestClient(create_app(s), base_url="http://127.0.0.1:3890") as client:
            rest = client.get(f"/api/report-jobs/{job}/resume-preview").json()
            assert rest["destinations"] == preview["destinations"]
            assert client.post(f"/api/report-jobs/{job}/retry", json={}).status_code == 409
        args = build_parser().parse_args(["report-job", job, "--retry", "--approve-destination-change",
            "--expected-destinations", json.dumps(preview["destinations"]), "--json"])
        assert run_report_command(args, s) == 0
        report = json.loads(capsys.readouterr().out)
        before = len(m.calls)
        replay = mcp._call_tool("retry_report_job", {"job_id": job, "wait": True})
        assert replay["report_id"] == report["report_id"] and len(m.calls) == before
    finally:
        s.reports.stop()


@pytest.mark.parametrize("kind", ["rewrite", "preprocess"])
def test_independent_provider_changes_compare_only_stages_that_can_send(tmp_path, kind):
    s, m, _ = dataset(tmp_path, projects=2, days=1, supplier=ObservedSupplier())
    try:
        entry = {"protocol": "openai", "credential_source": "environment", "api_key_env": "DIDWHAT_TEST_KEY"}
        s.configure_reports(dict(s.reports.settings(), providers={"ext": dict(entry, base_url="https://extraction.invalid/v1"),
            "wrt": dict(entry, base_url="https://writing.invalid/v1")}, extraction_provider="ext", writing_provider="wrt"))
        job = failed_task(s, m, kind)
        irrelevant = "ext" if kind == "rewrite" else "wrt"
        providers = s.reports.settings()["providers"]
        providers[irrelevant] = dict(providers[irrelevant], base_url="https://unused-new.invalid/v1")
        s.configure_reports(dict(s.reports.settings(), providers=providers))
        preview = s.preview_report_resume(job)
        assert not preview["destination_confirmation_required"]
        assert set(preview["destinations"]) == ({"writing"} if kind == "rewrite" else {"extraction"})
        before = len(m.hosts)
        s.retry_report_job(job, wait=True)
        assert set(m.hosts[before:]) == ({"writing.invalid"} if kind == "rewrite" else {"extraction.invalid"})
        print("INDEPENDENT_DESTINATIONS", json.dumps({"kind": kind, "confirmation_required": False,
            "sent_to": m.hosts[before:], "urls": m.urls[before:]}))
    finally:
        s.reports.stop()


@pytest.mark.parametrize("v2", [True, False])
def test_switching_engine_does_not_bypass_destination_confirmation(tmp_path, v2):
    s, m, _ = dataset(tmp_path, projects=1, days=1, supplier=ObservedSupplier())
    try:
        s.configure_reports(dict(s.reports.settings(), engine_v2=v2))
        job = failed_task(s, m, "generate")
        s.configure_reports(dict(s.reports.settings(), engine_v2=not v2, base_url="https://switched.invalid/v1"))
        before = len(m.calls)
        with pytest.raises(ReportError) as denied:
            s.retry_report_job(job, wait=True)
        assert denied.value.code == "destination_confirmation_required" and len(m.calls) == before
        preview = s.preview_report_resume(job)
        s.retry_report_job(job, approve_destination_change=True, expected_destinations=preview["destinations"], wait=True)
        assert set(m.hosts[before:]) == {"switched.invalid"}
    finally:
        s.reports.stop()


def test_legacy_extraction_packet_shape_and_restart_cache_remain_compatible(tmp_path, monkeypatch):
    from didwhat.generation import GenerationPipeline
    from didwhat.service import DidWhatService
    s, m, _ = dataset(tmp_path, projects=1, days=1)
    try:
        s.configure_reports(dict(s.reports.settings(), engine_v2=False))
        original = GenerationPipeline._extract_packet
        captured = []
        def capture(self, packet, *args):
            captured.extend(packet["evidence"])
            return original(self, packet, *args)
        monkeypatch.setattr(GenerationPipeline, "_extract_packet", capture)
        first = s.generate_report(**WEEK, wait=True)
        assert captured and all("content_version" not in e for e in captured)
        s.reports.stop()
        s = DidWhatService(s.config)
        s.reports.provider_factory = m.provider
        before = len(m.calls)
        second = s.generate_report(**WEEK, wait=True)
        assert second["content_md"] == first["content_md"]
        assert sum("evidence" in c for c in m.calls[before:]) == 0
        assert sum("facts" in c for c in m.calls[before:]) == 1
    finally:
        s.reports.stop()


@pytest.mark.parametrize("v2", [True, False])
def test_permission_revoked_at_the_actual_send_callback_sends_nothing(tmp_path, monkeypatch, v2):
    from didwhat.model_calls import ModelCallGuard
    from didwhat.report_v2 import V2Pipeline
    s, m, _ = dataset(tmp_path, projects=1, days=1)
    try:
        s.configure_reports(dict(s.reports.settings(), engine_v2=v2))
        if v2:
            original = V2Pipeline.sent_call
            def revoke(self, number):
                s.configure_reports(dict(s.reports.settings(), allow_outbound=False))
                return original(self, number)
            monkeypatch.setattr(V2Pipeline, "sent_call", revoke)
        else:
            original = ModelCallGuard.before_send
            def revoke(self, *args, **kwargs):
                s.configure_reports(dict(s.reports.settings(), allow_outbound=False))
                return original(self, *args, **kwargs)
            monkeypatch.setattr(ModelCallGuard, "before_send", revoke)
        with pytest.raises(ReportError) as error:
            s.generate_report(**WEEK, wait=True)
        assert error.value.code == "outbound_disabled" and not m.calls
    finally:
        s.reports.stop()


def test_legacy_concurrent_reservations_recheck_the_lowered_budget_at_send(tmp_path, monkeypatch):
    import threading
    from didwhat.model_calls import ModelCallGuard
    from didwhat.models import NormalizedMessage
    from report_fixtures import ms, put
    s, m, _ = dataset(tmp_path, projects=1, days=1, concurrency=2)
    try:
        put(s, "same-project-second-session", [NormalizedMessage(1, "assistant", "P0 extra delivery", ms("2026-12-04T11:00:00Z"))], "P0", "v2-p0")
        s.configure_reports(dict(s.reports.settings(), engine_v2=False, max_calls=10))
        barrier = threading.Barrier(2)
        original = ModelCallGuard.begin
        def lower(self, data, **kwargs):
            number = original(self, data, **kwargs)
            if "evidence" in data:
                barrier.wait(timeout=10)
                s.configure_reports(dict(s.reports.settings(), max_calls=1))
            return number
        monkeypatch.setattr(ModelCallGuard, "begin", lower)
        with pytest.raises(ReportError) as error:
            s.generate_report(**WEEK, wait=True)
        assert error.value.code == "call_budget" and len(m.calls) == 1
    finally:
        s.reports.stop()
