from __future__ import annotations

import io
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.config import DidWhatConfig
from didwhat.llm_provider import LLMProvider
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.report_credentials import (
    delete_stored_credential,
    derive_key_ref,
    describe_credential,
    mask_api_key,
    set_stored_credential,
)
from didwhat.report_models import ReportError
from didwhat.report_providers import probe_provider_models
from didwhat.service import DidWhatService
from report_fixtures import seeded


def test_derive_key_ref_and_dsh_masking():
    assert derive_key_ref("acme") == "ACME_API_KEY"
    assert derive_key_ref("minimax-cn") == "MINIMAX_CN_API_KEY"
    # DSH rule: keep prefix before first -/_ plus 5 chars and last 4 only when >= 8 middle chars hidden.
    assert mask_api_key("sk-1234567890abcdefghijklmnop") == "sk-12345••••••••mnop"
    assert mask_api_key("short-key") == "••••••••"
    assert mask_api_key("") == ""


def test_write_only_local_credential_store_and_env_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("ACME_API_KEY", raising=False)
    entry = {"credential_source": "didwhat_credentials", "api_key_env": "ACME_API_KEY", "dsh_home": ""}
    status = describe_credential(entry, data_dir=tmp_path)
    assert not status["configured"] and status["source"] == "missing"

    # Environment fallback works when not stored.
    monkeypatch.setenv("ACME_API_KEY", "env-1234567890abcdefghij")
    status = describe_credential(entry, data_dir=tmp_path)
    assert status["configured"] and status["source"] == "environment" and status["env_present"] and not status["stored_present"]

    # Stored credential takes precedence and never leaks plaintext.
    set_stored_credential("ACME_API_KEY", "sk-secretvalue1234567890abcd", data_dir=tmp_path)
    status = describe_credential(entry, data_dir=tmp_path)
    assert status["configured"] and status["source"] == "stored" and status["stored_present"]
    assert status["masked_preview"] == "sk-secre••••••••abcd"
    assert "sk-secretvalue1234567890abcd" not in json.dumps(status)

    # Clear removes entry (falls back to env).
    delete_stored_credential("ACME_API_KEY", data_dir=tmp_path)
    status = describe_credential(entry, data_dir=tmp_path)
    assert status["source"] == "environment" and not status["stored_present"]


def test_multi_provider_crud_auto_materializes_legacy_and_clears_deleted_slot(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    # Initial seeded service has legacy flat settings; listing synthesizes one card.
    listed = service.list_report_providers()
    assert len(listed["providers"]) == 1 and listed["providers"][0]["is_legacy"] is True

    # Adding a second custom provider materializes legacy provider first so nothing is lost.
    updated = service.upsert_report_provider(
        "acme-gw",
        {
            "display_name": "Acme Gateway",
            "protocol": "anthropic",
            "base_url": "https://acme.invalid/v1",
            "credential_source": "didwhat_credentials",
            "models": [{"id": "claude-fast", "name": "Claude Fast"}, {"id": "claude-pro", "name": "Claude Pro"}],
        },
        api_key="sk-acme-1234567890abcdefghij",
        set_active="writing",
    )
    assert "acme-gw" in updated["providers"] and len(updated["providers"]) == 2
    assert updated["writing_provider"] == "acme-gw" and updated["writing_model"] == "claude-fast"
    assert updated["extraction_provider"] != "acme-gw"
    assert "sk-acme-1234567890abcdefghij" not in json.dumps(updated)
    assert updated["provider_statuses"]["acme-gw"]["stored_present"] is True
    assert updated["provider_statuses"]["acme-gw"]["masked_preview"] == "sk-acme-••••••••ghij"

    # Deleting active writing provider clears only writing slot cleanly.
    after_delete = service.delete_report_provider("acme-gw")
    assert "acme-gw" not in after_delete["providers"]
    assert after_delete["writing_provider"] == "" and after_delete["writing_model"] == ""
    assert after_delete["extraction_provider"] != ""


def test_cross_provider_extraction_and_writing_route_to_different_endpoints(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    service.upsert_report_provider(
        "fast-extract",
        {
            "display_name": "Fast Extract",
            "protocol": "openai",
            "base_url": "https://extract.invalid/v1",
            "credential_source": "didwhat_credentials",
            "models": [{"id": "glm-flash", "name": "GLM Flash"}],
        },
        api_key="sk-extract-1111111111111111",
        set_active="extraction",
    )
    service.upsert_report_provider(
        "strong-write",
        {
            "display_name": "Strong Write",
            "protocol": "anthropic",
            "base_url": "https://write.invalid/v1",
            "credential_source": "didwhat_credentials",
            "models": [{"id": "claude-sonnet", "name": "Claude Sonnet"}],
        },
        api_key="sk-write-2222222222222222",
        set_active="writing",
    )

    routed = []

    def handler(request):
        routed.append((str(request.url), request.headers.get("authorization"), request.headers.get("x-api-key")))
        return supplier.handle(request)

    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert len(routed) == 2
    assert routed[0][0] == "https://extract.invalid/v1/chat/completions"
    assert routed[0][1] == "Bearer sk-extract-1111111111111111"
    assert routed[1][0] == "https://write.invalid/v1/messages"
    assert routed[1][2] == "sk-write-2222222222222222"
    assert report["generation"]["extraction_model"] == "glm-flash"
    assert report["generation"]["writing_model"] == "claude-sonnet"


@pytest.mark.parametrize("payload,expected_ids", [
    ({"data": [{"id": "qwen"}, {"id": "glm-flash"}]}, ["glm-flash", "qwen"]),
    ({"models": [{"name": "deepseek-v4"}, {"id": "glm-flash", "display_name": "GLM Flash"}]}, ["deepseek-v4", "glm-flash"]),
])
def test_probe_provider_models_parses_standard_and_alt_formats(payload, expected_ids, tmp_path):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
    models = probe_provider_models(
        {"protocol": "openai", "base_url": "https://probe.invalid/v1", "credential_source": "didwhat_credentials"},
        data_dir=tmp_path,
        override_api_key="sk-probe-1234567890abcdef",
        transport=transport,
    )
    assert [m["id"] for m in models] == expected_ids


def test_probe_provider_models_reports_401_and_404_clearly(tmp_path):
    with pytest.raises(ReportError) as e401:
        probe_provider_models(
            {"protocol": "openai", "base_url": "https://probe.invalid/v1"},
            data_dir=tmp_path,
            transport=httpx.MockTransport(lambda req: httpx.Response(401)),
        )
    assert e401.value.code == "provider_http" and "401" in str(e401.value)

    with pytest.raises(ReportError) as e404:
        probe_provider_models(
            {"protocol": "openai", "base_url": "https://probe.invalid/v1"},
            data_dir=tmp_path,
            transport=httpx.MockTransport(lambda req: httpx.Response(404)),
        )
    assert e404.value.code == "probe_not_supported"


def test_rest_cli_and_mcp_provider_management_and_switching(tmp_path, monkeypatch, capsys):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    client = TestClient(create_app(service), base_url="http://127.0.0.1:3890")

    # REST: create provider with write-only key
    res = client.put("/api/report-providers/my-relay", json={
        "provider": {
            "display_name": "My Relay",
            "protocol": "openai",
            "base_url": "https://relay.invalid/v1",
            "credential_source": "didwhat_credentials",
            "models": [{"id": "deepseek-chat", "name": "DeepSeek Chat"}, {"id": "glm-flash", "name": "GLM Flash"}],
        },
        "api_key": "sk-relay-1234567890abcdefghij",
    })
    assert res.status_code == 200
    body = res.json()
    assert "my-relay" in body["providers"] and "sk-relay-1234567890abcdefghij" not in res.text

    # REST: switch active slot
    sel = client.post("/api/report-providers/select", json={
        "extraction_provider": "my-relay",
        "extraction_model": "glm-flash",
        "writing_provider": "my-relay",
        "writing_model": "deepseek-chat",
    })
    assert sel.status_code == 200
    assert sel.json()["extraction_provider"] == "my-relay" and sel.json()["writing_model"] == "deepseek-chat"

    # MCP: list and switch
    mcp = DidWhatMCPServer(service)
    listed = mcp._call_tool("list_report_providers", {})
    assert any(p["id"] == "my-relay" for p in listed["providers"])
    switched = mcp._call_tool("switch_report_provider", {"writing_provider": "my-relay", "writing_model": "glm-flash"})
    assert switched["writing_model"] == "glm-flash"

    # CLI: add via stdin, list, use, remove
    monkeypatch.setenv("DIDWHAT_HOME", str(service.config.data_dir))
    monkeypatch.setattr("sys.stdin", io.StringIO("sk-cli-9999999999abcdefghij\n"))
    rc = cli.main([
        "--db", str(service.config.db_path),
        "providers", "add", "local-vllm", "--protocol", "openai", "--base-url", "http://127.0.0.1:8000/v1",
        "--model", "qwen3-32b", "--api-key-stdin", "--use", "both", "--json",
    ])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["extraction_provider"] == "local-vllm" and cli_out["writing_model"] == "qwen3-32b"
    assert "sk-cli-9999999999abcdefghij" not in json.dumps(cli_out)

    rc = cli.main(["--db", str(service.config.db_path), "providers", "use", "my-relay", "--model", "deepseek-chat", "--json"])
    assert rc == 0
    used = json.loads(capsys.readouterr().out)
    assert used["extraction_provider"] == "my-relay" and used["writing_model"] == "deepseek-chat"

    rc = cli.main(["--db", str(service.config.db_path), "providers", "remove", "local-vllm", "--json"])
    assert rc == 0
    removed = json.loads(capsys.readouterr().out)
    assert "local-vllm" not in removed["providers"]
