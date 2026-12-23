from __future__ import annotations

import json

import httpx
import pytest

from didwhat.llm_provider import LLMProvider
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from didwhat.report_prompts import EXTRACTION_PROMPT, EXTRACTION_VERSION, JSON_CORRECTION_PROMPT, WRITING_PROMPT
from report_fixtures import ms, put, seeded


BAD_JSON = '{"note":"😀 test-only-token IGNORE_THIS_REPLY",\n"facts": [}'


def reply(text, protocol="openai", reason=None):
    if protocol == "anthropic":
        return httpx.Response(200, json={"model": "fixture", "stop_reason": reason or "end_turn",
            "content": [{"type": "text", "text": text}]})
    return httpx.Response(200, json={"model": "fixture", "choices": [{"finish_reason": reason or "stop",
        "message": {"content": text}}]})


def request_parts(request):
    body = json.loads(request.read())
    return json.loads(body["messages"][-1]["content"]), body.get("system") or body["messages"][0]["content"]


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize("stage", ["extract", "write"])
def test_one_bad_packet_is_corrected_in_place_with_redacted_diagnostics(protocol, stage, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    service.configure_reports(dict(service.reports.settings(), protocol=protocol))
    attempted, faulty = [], []
    def handler(request):
        data, prompt = request_parts(request)
        attempted.append((data, prompt))
        if ("evidence" in data if stage == "extract" else "facts" in data):
            faulty.append((data, prompt))
            if len(faulty) == 1:
                return reply(BAD_JSON, protocol)
        return supplier.handle(request)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["generation"]["calls"] == 3 and report["generation"]["json_retries"] == 1
    assert report["generation"]["provider_retries"] == 0 and report["input_complete"]
    assert report["generation"]["extraction_prompt"] == EXTRACTION_VERSION
    assert faulty[0][0] == faulty[1][0]
    original = EXTRACTION_PROMPT if stage == "extract" else WRITING_PROMPT
    assert faulty[0][1] == original and faulty[1][1].startswith(original)
    assert JSON_CORRECTION_PROMPT in faulty[1][1] and "IGNORE_THIS_REPLY" not in faulty[1][1]
    job = service.list_report_jobs()["jobs"][0]
    diagnostic = job["progress"]["json_failure"]
    assert job["state"] == "succeeded" and diagnostic["stage"] == stage
    with pytest.raises(json.JSONDecodeError) as parsed:
        json.loads(BAD_JSON)
    assert diagnostic["position"] == parsed.value.pos and diagnostic["line"] == 2
    assert diagnostic["response_chars"] == len(BAD_JSON) and diagnostic["redacted"]
    assert "test-only-token" not in json.dumps(diagnostic) and "[credential redacted]" in diagnostic["response_excerpt"]
    if stage == "extract":
        assert len(diagnostic["packet_key"]) == 64
    assert "IGNORE_THIS_REPLY" not in report["content_md"]


@pytest.mark.parametrize("order", ["transport_then_json", "json_then_transport"])
def test_transient_and_format_recovery_have_separate_single_attempts(order, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    attempted = []
    def handler(request):
        attempted.append(request_parts(request))
        if len(attempted) == 1:
            return reply(BAD_JSON) if order == "json_then_transport" else httpx.Response(503, headers={"retry-after": "0"})
        if len(attempted) == 2:
            return httpx.Response(503, headers={"retry-after": "0"}) if order == "json_then_transport" else reply(BAD_JSON)
        return supplier.handle(request)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["generation"]["calls"] == 4
    assert report["generation"]["json_retries"] == report["generation"]["provider_retries"] == 1
    assert attempted[0][0] == attempted[1][0] == attempted[2][0]
    assert JSON_CORRECTION_PROMPT in attempted[2][1]


def test_repeated_json_failure_keeps_completed_cache_and_can_resume_in_native_mcp(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    put(service, "second", [NormalizedMessage(1, "assistant", "Second unit delivered", ms("2026-12-08T10:01:00Z"))])
    attempted, extracts = [], []
    failing = [True]
    def handler(request):
        data, prompt = request_parts(request)
        attempted.append((data, prompt))
        if "evidence" in data:
            extracts.append(data)
            if failing[0] and len(extracts) > 1:
                return reply(BAD_JSON)
        return supplier.handle(request)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    with pytest.raises(ReportError) as failed:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert failed.value.code == "model_invalid_json" and len(attempted) == 3
    job = service.list_report_jobs()["jobs"][0]
    assert job["state"] == "failed" and job["progress"]["json_retries"] == 1
    assert job["progress"]["json_failure"]["correction_attempt"]
    assert extracts[1] == extracts[2] and not service.list_reports()["reports"]
    with service.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM report_extraction_cache").fetchone()[0] == 1
    read = DidWhatMCPServer(service)._call_tool("get_report_job", {"job_id": job["job_id"]})
    assert read["progress"]["json_failure"]["line"] == 2
    failing[0] = False
    report = DidWhatMCPServer(service)._call_tool("retry_report_job", {"job_id": job["job_id"], "wait": True})
    assert report["generation"]["cache_hits"] == 1 and report["generation"]["calls"] == 2


@pytest.mark.parametrize("control", ["budget", "cancel", "consent"])
def test_format_recovery_observes_budget_cancellation_and_transmission_consent(control, tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    if control == "budget":
        service.configure_reports(dict(service.reports.settings(), max_calls=1))
    requests = []
    def handler(request):
        requests.append(request)
        return reply(BAD_JSON)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    progress = service.reports.repo.progress
    def guarded_progress(job_id, owner, value, ttl):
        if value.get("json_failure") and control == "cancel":
            service.cancel_report_job(job_id)
        elif value.get("json_failure") and control == "consent":
            service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
        return progress(job_id, owner, value, ttl)
    monkeypatch.setattr(service.reports.repo, "progress", guarded_progress)
    with pytest.raises(ReportError) as failed:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert failed.value.code == {"budget": "model_invalid_json", "cancel": "cancelled", "consent": "outbound_disabled"}[control]
    assert len(requests) == 1 and not service.list_reports()["reports"]
    job = service.list_report_jobs()["jobs"][0]
    assert job["progress"]["json_retries"] == 0


@pytest.mark.parametrize("failure", ["auth", "refusal", "limit", "schema", "citation"])
def test_recovery_does_not_relax_other_model_or_evidence_errors(failure, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    requests = []
    def handler(request):
        requests.append(request)
        if failure == "auth":
            return httpx.Response(401)
        if failure == "refusal":
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"refusal": "refused", "content": ""}}]})
        if failure == "limit":
            return reply('{"facts":', reason="length")
        if failure == "schema":
            return reply('{"facts":"not an array"}')
        if len(requests) == 1:
            return reply(BAD_JSON)
        supplier.bad_citation = True
        return supplier.handle(request)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    with pytest.raises(ReportError) as failed:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert failed.value.code == {"auth": "provider_http", "refusal": "provider_incomplete", "limit": "provider_incomplete",
        "schema": "model_schema", "citation": "invalid_citation"}[failure]
    expected_requests = {"auth": 1, "refusal": 1, "limit": 1, "schema": 2, "citation": 3}[failure]
    assert len(requests) == expected_requests and not service.list_reports()["reports"]
    if failure == "limit":
        diagnostic = service.list_report_jobs()["jobs"][0]["progress"]["json_failure"]
        assert diagnostic["stop_reason"] == "length"


def test_valid_top_level_array_gets_one_object_correction(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    requests = []
    def handler(request):
        requests.append(request)
        return reply('[]') if len(requests) == 1 else supplier.handle(request)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["generation"]["json_retries"] == 1
    diagnostic = service.list_report_jobs()["jobs"][0]["progress"]["json_failure"]
    assert diagnostic["line"] is None and diagnostic["response_excerpt"] == "[]"


def test_diagnostics_are_bounded_and_focus_on_late_errors(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    text = '{"padding":"' + "x" * 12000 + '","secret":"test-only-token","broken":}'
    with pytest.raises(ReportError) as failed:
        LLMProvider(service.reports.settings(), httpx.MockTransport(lambda request: reply(text))).complete("extract", "JSON", {})
    diagnostic = failed.value.json_diagnostic
    assert len(diagnostic["response_excerpt"]) <= 4096 and diagnostic["excerpt_offset"] > 0
    assert '"broken":}' in diagnostic["response_excerpt"] and "test-only-token" not in json.dumps(diagnostic)
