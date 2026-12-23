from __future__ import annotations

import base64
import json
import os
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from didwhat.llm_provider import LLMProvider
from didwhat.report_models import ReportError, normalize_settings


@contextmanager
def local_server(route, host="127.0.0.1", status=200):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            self.server.requests.append({"path": self.path, "body": body,
                "proxy_auth": self.headers.get("proxy-authorization")})
            content = json.dumps({"ok": True, "route": route})
            response = {"model": "local-fixture", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": content}]} if self.path.endswith("/messages") else {
                "model": "local-fixture", "choices": [{"finish_reason": "stop", "message": {"content": content}}]}
            encoded = json.dumps(response).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_CONNECT(self):
            self.server.requests.append({"path": self.path, "method": "CONNECT"})
            self.send_response(502)
            self.end_headers()

        def log_message(self, *_):
            pass

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

    try:
        server = Server((host, 0), Handler)
    except OSError:
        if host == "::1":
            pytest.skip("IPv6 loopback is unavailable on this test host")
        raise
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    hostname = f"[{host}]" if ":" in host else host
    try:
        yield server, f"http://{hostname}:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


def proxy_environment(monkeypatch, proxy, bypass):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy)
    monkeypatch.setenv("NO_PROXY", bypass)


def provider(base_url, protocol="openai"):
    return LLMProvider(normalize_settings({"allow_outbound": True, "base_url": base_url + "/v1",
        "protocol": protocol, "api_key_env": "", "extraction_model": "fixture", "writing_model": "fixture",
        "timeout_seconds": 5}))


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_actual_local_model_bypasses_proxy_with_bracketed_ipv6_environment(monkeypatch, host, protocol):
    with local_server("direct", host) as (model, endpoint), local_server("proxy") as (proxy, proxy_url):
        proxy_environment(monkeypatch, proxy_url, "localhost,127.0.0.1,[::1]")
        before = dict(os.environ)
        result = provider(endpoint, protocol).complete("fixture", "Only JSON", {"task": "synthetic"})
        assert result["data"] == {"ok": True, "route": "direct"}
        assert len(model.requests) == 1 and proxy.requests == []
        assert dict(os.environ) == before


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_actual_proxy_auth_forwarding_is_preserved_without_direct_fallback(monkeypatch, protocol):
    with local_server("direct") as (model, endpoint), local_server("proxy") as (proxy, proxy_url):
        authenticated = proxy_url.replace("http://", "http://fixture-user:fixture-password@")
        proxy_environment(monkeypatch, authenticated, "[::1]")
        result = provider(endpoint, protocol).complete("fixture", "Only JSON", {"task": "synthetic"})
        assert result["data"] == {"ok": True, "route": "proxy"} and model.requests == []
        assert len(proxy.requests) == 1 and proxy.requests[0]["path"].startswith(endpoint + "/v1/")
        expected = "Basic " + base64.b64encode(b"fixture-user:fixture-password").decode()
        assert proxy.requests[0]["proxy_auth"] == expected


def test_actual_proxy_failure_never_retries_via_a_reachable_direct_model(monkeypatch):
    with local_server("direct") as (model, endpoint), local_server("proxy", status=502) as (proxy, proxy_url):
        proxy_environment(monkeypatch, proxy_url, "[::1]")
        with pytest.raises(ReportError) as failed:
            provider(endpoint).complete("fixture", "Only JSON", {"task": "synthetic"})
        assert failed.value.code == "provider_temporary"
        assert len(proxy.requests) == 1 and model.requests == []


def test_https_uses_the_existing_http_proxy_connect_tunnel(monkeypatch):
    with local_server("proxy") as (proxy, proxy_url):
        proxy_environment(monkeypatch, proxy_url, "[::1]")
        monkeypatch.setenv("FIXTURE_MODEL_KEY", "synthetic-key")
        value = normalize_settings({"allow_outbound": True, "base_url": "https://model.invalid/v1",
            "api_key_env": "FIXTURE_MODEL_KEY", "extraction_model": "fixture", "writing_model": "fixture",
            "timeout_seconds": 5})
        with pytest.raises(ReportError) as failed:
            LLMProvider(value).complete("fixture", "Only JSON", {"task": "synthetic"})
        assert failed.value.code == "provider_connection"
        assert proxy.requests == [{"path": "model.invalid:443", "method": "CONNECT"}]
