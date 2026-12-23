from __future__ import annotations

import os
import ssl
import traceback

import certifi
import httpx
import httpx._client as httpx_client
import httpx._utils as httpx_utils
import pytest

from didwhat import provider_http
from didwhat.llm_provider import LLMProvider
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.report_models import ReportError, normalize_settings
from report_fixtures import seeded


URLS = ["http://example.com", "https://api.example.com", "http://notexample.com",
    "http://localhost", "http://foo.localhost", "http://127.0.0.1", "https://[::1]",
    "http://[::1]:8080", "https://[2001:db8::5]", "http://port.test:8080",
    "https://port.test:8080", "https://secure.test:444", "http://192.168.0.0", "http://192.168.1.2"]
PROXIES = {"http": "http-proxy.test:8081", "https": "http://https-proxy.test:8082",
    "all": "socks5h://socks-proxy.test:1080", "travis_apt": "ignored"}


@pytest.fixture
def routing(monkeypatch):
    instances = []

    class RoutingTransport(httpx.BaseTransport):
        def __init__(self, proxy=None, **kwargs):
            self.proxy, self.options, self.closes = proxy, kwargs, 0
            instances.append(self)

        def handle_request(self, request):
            return httpx.Response(200, json={"route": str(self.proxy.url) if self.proxy else "direct"})

        def close(self):
            self.closes += 1

    monkeypatch.setattr(httpx, "HTTPTransport", RoutingTransport)
    # Only the reference test patches HTTPX internals, so both clients use the
    # same recording network boundary. Production uses public HTTPX APIs only.
    monkeypatch.setattr(httpx_client, "HTTPTransport", RoutingTransport)
    return instances


def install_info(monkeypatch, info, reference=None):
    monkeypatch.setattr(provider_http, "getproxies", lambda: info)
    monkeypatch.setattr(httpx_utils, "getproxies", lambda: reference if reference is not None else info)


def routes(client):
    return {url: client.get(url).json()["route"] for url in URLS}


@pytest.mark.parametrize("bypass", ["", "example.com,localhost,127.0.0.1,::1",
    ".example.com,http://port.test:8080,https://secure.test:444", "all://example.com",
    "192.168.0.0/16", "*", "invalid[host],*"])
def test_legal_environment_keeps_httpx_routing_and_resource_ownership(monkeypatch, routing, bypass):
    info = dict(PROXIES, no=bypass)
    install_info(monkeypatch, info)
    with httpx.Client(timeout=5) as original:
        expected = routes(original)
    with provider_http.provider_client(httpx.Timeout(5)) as current:
        assert routes(current) == expected
    assert all(transport.closes == 1 for transport in routing)
    assert all(transport.options["trust_env"] for transport in routing)


@pytest.mark.parametrize("plain,bracketed", [("::1", "[::1]"),
    ("2001:db8::5", "[2001:db8::5]"), ("all://[::1]:8080", "[::1]:8080"),
    ("::1,localhost,example.com,http://[::1]:8080", "[::1],localhost,example.com,http://[::1]:8080")])
def test_bracketed_ipv6_matches_equivalent_legal_rules(monkeypatch, routing, plain, bracketed):
    info = dict(PROXIES, no=bracketed)
    install_info(monkeypatch, info, dict(PROXIES, no=plain))
    with httpx.Client(timeout=5) as reference:
        expected = routes(reference)
    with provider_http.provider_client(httpx.Timeout(5)) as current:
        assert routes(current) == expected
    assert info["no"] == bracketed


def test_reported_invalid_port_reproduction_is_fixed_without_environment_mutation(monkeypatch, routing):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.test:8080")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.test:8080")
    monkeypatch.setenv("ALL_PROXY", "socks5h://proxy.test:1080")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,[::1]")
    before = dict(os.environ)
    with pytest.raises(httpx.InvalidURL, match="Invalid port"):
        httpx.Client(timeout=5)
    with provider_http.provider_client(httpx.Timeout(5)) as current:
        assert current.get("https://[::1]").json()["route"] == "direct"
        assert current.get("https://outside.test").json()["route"] == "http://proxy.test:8080"
    assert dict(os.environ) == before


def test_scheme_priority_all_proxy_and_authentication_are_preserved(monkeypatch, routing):
    install_info(monkeypatch, {"http": "http://fixture-user:p%40ss@proxy.test:8080",
        "all": "socks5h://socks-user:socks-pass@socks.test:1080", "no": "[::1]"})
    with provider_http.provider_client(httpx.Timeout(5)) as current:
        assert current.get("http://outside.test").json()["route"] == "http://proxy.test:8080"
        assert current.get("https://outside.test").json()["route"] == "socks5h://socks.test:1080"
    assert [t.proxy.raw_auth for t in routing if t.proxy] == [
        (b"fixture-user", b"p@ss"), (b"socks-user", b"socks-pass")]


def test_wildcard_deliberately_bypasses_even_unused_invalid_proxy_settings(monkeypatch, routing):
    install_info(monkeypatch, {"http": "not-a-url:bad-port", "no": "[broken],*"})
    with provider_http.provider_client(httpx.Timeout(5)) as current:
        assert current.get("http://outside.test").json()["route"] == "direct"
    assert len(routing) == 1 and routing[0].proxy is None


@pytest.mark.parametrize("info,setting", [
    ({"http": "http://fixture-user:proxy-fixture-secret@proxy.test:bad"}, "HTTP_PROXY"),
    ({"https": "ftp://fixture-user:proxy-fixture-secret@proxy.test"}, "HTTPS_PROXY"),
    ({"all": "http://"}, "ALL_PROXY"), ({"http": "http://proxy.test:65536"}, "HTTP_PROXY"),
    ({"no": "[proxy-fixture-secret]"}, "NO_PROXY"),
    ({"no": "[::1]bad"}, "NO_PROXY"), ({"no": "http://[::1]:bad"}, "NO_PROXY")])
def test_bad_proxy_configuration_is_actionable_secret_safe_and_not_a_model_error(monkeypatch, routing, info, setting):
    install_info(monkeypatch, info)
    value = normalize_settings({"allow_outbound": True, "base_url": "http://127.0.0.1:3899/v1",
        "api_key_env": "", "extraction_model": "fixture", "writing_model": "fixture"})
    with pytest.raises(ReportError) as failed:
        LLMProvider(value).complete("fixture", "Only JSON", {})
    assert failed.value.code == "provider_proxy_configuration" and failed.value.status == 400
    assert setting in str(failed.value) and "restart" in str(failed.value)
    assert "proxy-fixture-secret" not in "".join(traceback.format_exception(failed.value))
    assert routing == []


def test_custom_transport_keeps_its_existing_proxy_independent_contract(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "invalid:proxy")
    monkeypatch.setenv("NO_PROXY", "[::1]")
    monkeypatch.setattr(provider_http, "getproxies", lambda: pytest.fail("custom transport must not read proxies"))

    class CustomTransport(httpx.MockTransport):
        closes = 0

        def close(self):
            self.closes += 1

    transport = CustomTransport(lambda _: httpx.Response(200, json={"choices": [
        {"finish_reason": "stop", "message": {"content": '{"ok":true}'}}]}))
    value = normalize_settings({"allow_outbound": True, "base_url": "http://127.0.0.1/v1",
        "api_key_env": "", "extraction_model": "fixture", "writing_model": "fixture"})
    assert LLMProvider(value, transport).complete("fixture", "Only JSON", {})["data"] == {"ok": True}
    assert transport.closes == 1


@pytest.mark.parametrize("variable", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_certificate_environment_remains_active_for_direct_and_proxy_transports(monkeypatch, tmp_path, variable):
    install_info(monkeypatch, {"https": "http://proxy.test:8080", "no": "[::1]"})
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    location = certifi.where() if variable == "SSL_CERT_FILE" else str(tmp_path)
    monkeypatch.setenv(variable, location)
    calls = []
    create_context = ssl.create_default_context

    def record_context(*args, **kwargs):
        context = create_context(*args, **kwargs)
        calls.append((kwargs, context))
        return context

    monkeypatch.setattr(ssl, "create_default_context", record_context)
    with provider_http.provider_client(httpx.Timeout(5)):
        pass
    assert len(calls) == 2
    option = "cafile" if variable == "SSL_CERT_FILE" else "capath"
    assert all(kwargs[option] == location and context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        for kwargs, context in calls)


def test_constructor_failure_closes_transports_without_leaking_pools(monkeypatch, routing):
    install_info(monkeypatch, PROXIES)

    def fail_client(**kwargs):
        raise RuntimeError("Synthetic client construction failure")

    monkeypatch.setattr(httpx, "Client", fail_client)
    with pytest.raises(RuntimeError):
        provider_http.provider_client(httpx.Timeout(5))
    assert len(routing) == 4 and all(transport.closes == 1 for transport in routing)


@pytest.mark.parametrize("engine_v2", [False, True])
@pytest.mark.parametrize("two_projects", [False, True])
def test_shared_job_and_native_mcp_keep_configuration_errors_without_automatic_retry(tmp_path, monkeypatch, routing, engine_v2, two_projects):
    service, _, _, _ = seeded(tmp_path, monkeypatch, two_projects=two_projects)
    service.configure_reports(dict(service.reports.settings(), engine_v2=engine_v2))
    install_info(monkeypatch, {"https": "http://fixture-user:proxy-fixture-secret@proxy.test:bad"})
    service.reports.provider_factory = LLMProvider
    with pytest.raises(ReportError) as failed:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert failed.value.code == "provider_proxy_configuration"
    job = service.list_report_jobs()["jobs"][0]
    assert job["state"] == "failed" and job["error"]["code"] == "provider_proxy_configuration"
    # Legacy progress counts attempts; V2 distinguishes reservations from actual sends.
    assert job["progress"]["calls"] == (0 if engine_v2 else 1)
    if engine_v2:
        assert job["progress"]["calls_reserved"] == 1
        with service.store.connection() as conn:
            assert conn.execute("SELECT state FROM report_call_reservations WHERE job_id=?", (job["job_id"],)).fetchone()[0] == "not_sent"
    assert job["progress"]["provider_retries"] == job["progress"]["json_retries"] == 0
    assert "proxy-fixture-secret" not in str(job) and not service.list_reports()["reports"]
    read = DidWhatMCPServer(service)._call_tool("get_report_job", {"job_id": job["job_id"]})
    assert read["error"] == job["error"] and routing == []
