from __future__ import annotations

import json

import httpx
import pytest

from didwhat.llm_provider import LLMProvider
from didwhat.report_models import ReportError, normalize_settings
from didwhat.service import DidWhatService
from didwhat.config import DidWhatConfig


def settings(monkeypatch, protocol="openai"):
    monkeypatch.setenv("TEST_MODEL_KEY", "fixture-secret-value")
    return normalize_settings({"allow_outbound": True, "protocol": protocol, "base_url": "https://model.invalid/v1",
        "api_key_env": "TEST_MODEL_KEY", "extraction_model": "extract", "writing_model": "write"})


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_provider_protocol_auth_budget_and_response(protocol, monkeypatch):
    value = settings(monkeypatch, protocol)
    def handler(request):
        body = json.loads(request.read())
        assert body["model"] == "write" and not body.get("tools")
        assert "fixture-secret-value" not in body["messages"][-1]["content"]
        if protocol == "openai":
            assert request.url.path == "/v1/chat/completions" and request.headers["authorization"] == "Bearer fixture-secret-value"
            assert body["max_completion_tokens"] == value["output_tokens"]
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}]})
        assert request.url.path == "/v1/messages" and request.headers["x-api-key"] == "fixture-secret-value"
        assert request.headers["anthropic-version"] == value["anthropic_version"] and body["max_tokens"] == value["output_tokens"]
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": "hidden"}, {"type": "text", "text": '{"ok":true}'}]})
    result = LLMProvider(value, httpx.MockTransport(handler)).complete("write", "Only JSON.", {"credential_in_log": "fixture-secret-value"})
    assert result["data"] == {"ok": True}


@pytest.mark.parametrize("failure", ["http", "json", "refusal", "size", "timeout"])
def test_provider_failures_are_explicit_without_retry_or_secret_echo(monkeypatch, failure):
    value = settings(monkeypatch)
    calls = []
    def handler(request):
        calls.append(request)
        if failure == "http":
            return httpx.Response(401, text="fixture-secret-value")
        if failure == "timeout":
            raise httpx.ReadTimeout("provider timeout", request=request)
        if failure == "size":
            return httpx.Response(200, content=b"x" * (8 * 1024 * 1024 + 1))
        if failure == "json":
            return httpx.Response(200, text="not json")
        return httpx.Response(200, json={"choices": [{"finish_reason": "length" if failure == "length" else "stop",
            "message": {"content": '{"ok":true}', "refusal": "refused" if failure == "refusal" else None}}]})
    with pytest.raises(ReportError) as result:
        LLMProvider(value, httpx.MockTransport(handler)).complete("write", "Only JSON.", {})
    assert len(calls) == 1 and "fixture-secret-value" not in str(result.value)


@pytest.mark.parametrize("protocol,reason", [("openai", "length"), ("anthropic", "max_tokens"), ("anthropic", "stop_sequence")])
def test_complete_json_is_usable_without_a_natural_stop_marker(protocol, reason, monkeypatch):
    value = settings(monkeypatch, protocol)
    def handler(request):
        if protocol == "openai":
            return httpx.Response(200, json={"choices": [{"finish_reason": reason, "message": {"content": '{"ok":true}'}}]})
        return httpx.Response(200, json={"stop_reason": reason, "content": [{"type": "text", "text": '{"ok":true}'}]})
    response = LLMProvider(value, httpx.MockTransport(handler)).complete("write", "Only JSON", {})
    assert response["data"] == {"ok": True} and response["stop_reason"] == reason


def test_truncated_json_at_the_output_budget_remains_an_error(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"ok":'}}]})
    with pytest.raises(ReportError) as failure:
        LLMProvider(settings(monkeypatch), httpx.MockTransport(handler)).complete("write", "Only JSON", {})
    assert failure.value.code == "provider_incomplete"


def test_explicit_dsh_credentials_never_enter_settings_or_reports(tmp_path, monkeypatch):
    (tmp_path / ".credentials.yaml").write_text("version: 1\nrefs:\n  ACME_TEST_KEY: fixture-dsh-secret\nrecords: {}\n", encoding="utf-8")
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path / "data", db_path=tmp_path / "index.db"))
    public = service.configure_reports({"allow_outbound": True, "protocol": "anthropic", "base_url": "https://model.invalid/v1",
        "api_key_env": "ACME_TEST_KEY", "credential_source": "dsh_credentials", "dsh_home": str(tmp_path),
        "extraction_model": "extract", "writing_model": "write"})
    assert public["key_present"] and public["ready"]
    assert "fixture-dsh-secret" not in json.dumps(public)
    assert "fixture-dsh-secret" not in json.dumps(service.reports.repo.settings())
    (tmp_path / ".credentials.yaml").write_text("version: 1\nrefs: [broken secret: fixture-dsh-secret", encoding="utf-8")
    public = service.get_report_settings()
    assert not public["ready"] and "credential store" in public["configuration_error"]
    assert "fixture-dsh-secret" not in json.dumps(public)


def test_invalid_or_secret_bearing_settings_are_not_silently_accepted():
    for raw in ({"api_key": "secret"}, {"allow_outbound": "true"}, {"base_url": "https://user:secret@model.invalid/v1"},
        {"api_key_env": "not-a-key-reference"}, {"schedule": {"enabled": True, "time": "25:00"}}, {"protocol": "unknown"}):
        with pytest.raises(ReportError):
            normalize_settings(raw)
