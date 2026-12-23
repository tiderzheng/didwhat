from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.stdio import StdioServerParameters

import didwhat.api as api_module
from didwhat.config import DidWhatConfig
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.mcp_stdio import MAX_BODY, _Input, _Output
from didwhat.models import NormalizedMessage, NormalizedSession
from didwhat.service import DidWhatService


ACCEPT = {"Accept": "application/json, text/event-stream"}


def service(tmp_path, host="127.0.0.1"):
    return DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db", host=host))


def test_static_containment_and_api_mcp_namespaces(tmp_path, monkeypatch):
    dist = tmp_path / "web"; dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>SAFE SPA", encoding="utf-8")
    (tmp_path / "private.txt").write_text("PRIVATE OUTSIDE", encoding="utf-8")
    monkeypatch.setattr(api_module, "_find_web_dist", lambda: dist)
    with TestClient(api_module.create_app(service(tmp_path)), base_url="http://127.0.0.1:3890", headers=ACCEPT) as client:
        assert "SAFE SPA" in client.get("/").text
        for path in ("/..%2Fprivate.txt", "/D:%5Cprivate.txt", "/%5C%5Cserver%5Cshare%5Cfile", "/%00"):
            response = client.get(path)
            assert response.status_code == 404 and "PRIVATE OUTSIDE" not in response.text
        missing = client.get("/api/not-real")
        assert missing.status_code == 404 and missing.headers["content-type"].startswith("application/json")
        assert client.get("/api").status_code == 404
        get_mcp = client.get("/mcp")
        assert get_mcp.status_code == 405 and "SAFE SPA" not in get_mcp.text
        assert client.get("/mcp/not-real").status_code == 405


def test_static_symlink_cannot_escape_root(tmp_path, monkeypatch):
    dist = tmp_path / "web"; dist.mkdir()
    (dist / "index.html").write_text("SAFE SPA", encoding="utf-8")
    private = tmp_path / "private"; private.mkdir()
    (private / "secret.txt").write_text("PRIVATE OUTSIDE", encoding="utf-8")
    if sys.platform == "win32":
        env = dict(os.environ, DIDWHAT_TEST_LINK=str(dist / "linked"), DIDWHAT_TEST_TARGET=str(private))
        subprocess.run(["pwsh", "-NoProfile", "-Command",
            "New-Item -ItemType Junction -Path $env:DIDWHAT_TEST_LINK -Target $env:DIDWHAT_TEST_TARGET -ErrorAction Stop | Out-Null"],
            env=env, check=True, capture_output=True)
    else:
        (dist / "linked").symlink_to(private, target_is_directory=True)
    monkeypatch.setattr(api_module, "_find_web_dist", lambda: dist)
    with TestClient(api_module.create_app(service(tmp_path)), base_url="http://127.0.0.1:3890") as client:
        assert client.get("/linked/secret.txt").status_code == 404


def test_host_origin_and_remote_auth_are_enforced(tmp_path, monkeypatch):
    with TestClient(api_module.create_app(service(tmp_path)), base_url="http://127.0.0.1:3890", headers=ACCEPT) as client:
        assert client.get("/api/health", headers={"Host": "attacker.invalid:3890"}).status_code == 400
        assert client.get("/api/health", headers={"Origin": "https://attacker.invalid"}).status_code == 403
        assert client.post("/mcp", headers={"Origin": "https://attacker.invalid"}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 403
        assert client.get("/api/health", headers={"Origin": "http://localhost:3890"}).status_code == 200
    monkeypatch.delenv("DIDWHAT_HTTP_TOKEN", raising=False)
    with pytest.raises(ValueError, match="requires DIDWHAT_HTTP_TOKEN"):
        api_module.create_app(service(tmp_path / "remote", "0.0.0.0"))
    monkeypatch.setenv("DIDWHAT_HTTP_TOKEN", "synthetic-test-token")
    with TestClient(api_module.create_app(service(tmp_path / "remote", "0.0.0.0")), base_url="http://192.0.2.1:3890") as client:
        assert client.get("/api/health").status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer synthetic-test-token"}).status_code == 200


def test_http_protocol_parse_envelopes_notifications_and_parameter_errors(tmp_path):
    with TestClient(api_module.create_app(service(tmp_path)), base_url="http://127.0.0.1:3890", headers=ACCEPT) as client:
        response = client.post("/mcp", content="{bad", headers={"Content-Type": "application/json"})
        assert response.status_code == 400 and response.json()["error"]["code"] == -32700
        wrong_type = client.post("/mcp", content="not json", headers={"Content-Type": "text/plain"})
        assert wrong_type.status_code == 400 and "Content-Type" in wrong_type.text
        invalid = client.post("/mcp", json={"jsonrpc": "1.0", "id": 1, "method": "ping"})
        assert invalid.status_code == 400 and invalid.json()["error"]["code"] == -32600
        notification = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert notification.status_code == 202 and notification.content == b""
        init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2099-01-01", "capabilities": {}, "clientInfo": {"name": "regression", "version": "1"}}})
        assert init.status_code == 200
        assert init.json()["result"]["protocolVersion"] != "2099-01-01"
        bad_args = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "get_session_detail", "arguments": {"uid": 1}}})
        assert bad_args.json()["error"]["code"] == -32602
        oversized = client.post("/mcp", content=b" " * (MAX_BODY + 1), headers={"Content-Type": "application/json"})
        assert oversized.status_code == 413
        assert client.get("/api/projects", params={"date": "2026-02-31"}).status_code == 400
        assert client.get("/api/projects", params={"search": "x\x00y"}).status_code == 400


def test_multi_field_session_patch_is_atomic_on_project_failure(tmp_path):
    svc = service(tmp_path)
    uid = svc.store.upsert_session(NormalizedSession("pi", "default", "work", 1, 2, title="Work"), "p", "P", None)[0]
    with svc.store.batch() as conn:
        for key in ("other-a", "other-b"):
            from didwhat.schema import ensure_project
            ensure_project(conn, key, "Ambiguous")
    with TestClient(api_module.create_app(svc), base_url="http://127.0.0.1:3890") as client:
        response = client.patch(f"/api/sessions/{uid}", json={"included_in_report": False, "project_name": "Ambiguous"})
        assert response.status_code == 400
        assert svc.get_session_detail(uid)["included_in_report"]


@pytest.mark.parametrize("wire", [b"[]\n", b"{bad\n", b"Content-Length: nope\r\n\r\n", f"Content-Length: {MAX_BODY + 1}\r\n\r\n".encode(),
    b"Content-Length: " + b"9" * 5000 + b"\r\n\r\n",
    b'{"id":' + b"9" * 5000 + b'}\n',
    b'{"jsonrpc":"1.0","id":1,"method":"ping"}\n'])
def test_bounded_stdio_bridge_recovers_after_bad_input(wire):
    valid = b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
    output_wire = io.BytesIO()
    reader = _Input(io.BytesIO(wire + valid), _Output(output_wire))
    assert json.loads(reader.readline())["id"] == 2
    assert b'"error"' in output_wire.getvalue()
    assert reader.readline() == ""


def test_in_process_helper_keeps_rpc_errors_separate_from_tool_failures(tmp_path):
    server = DidWhatMCPServer(service(tmp_path))
    assert server.handle_message({"jsonrpc": "2.0", "method": "ping"}) is None
    invalid = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "notifications/initialized"})
    assert invalid["error"]["code"] == -32600
    bad_args = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "get_session_detail", "arguments": {"uid": 5}}})
    assert bad_args["error"]["code"] == -32602
    missing = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "get_session_detail", "arguments": {"uid": "abcdef"}}})
    assert missing["result"]["isError"]


def test_real_sdk_stdio_client_negotiates_and_calls_tools(tmp_path):
    svc = service(tmp_path)
    svc.store.upsert_session(NormalizedSession("pi", "default", "work", 1796785200000, 1796785200001,
        title="Verified work", messages=[NormalizedMessage(1, "assistant", "Delivered feature", 1796785200000)]), "p", "Project", None)
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, DIDWHAT_HOME=str(tmp_path), PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(root / "src"))
    params = StdioServerParameters(command=sys.executable, args=["-m", "didwhat.cli", "--db", str(svc.config.db_path), "mcp"], env=env, cwd=root)

    async def exercise():
        async with Client(params, read_timeout_seconds=10) as client:
            assert client.protocol_version
            tools = await client.list_tools()
            assert "get_report_evidence" in {tool.name for tool in tools.tools}
            result = await client.call_tool("list_projects", {"date": "2026-12-09"})
            assert not result.is_error
            assert json.loads(result.content[0].text)["overview"]["session_count"] == 1
            evidence = await client.call_tool("get_report_evidence", {"date": "2026-12-09", "timezone": "UTC"})
            assert json.loads(evidence.content[0].text)["total_message_count"] == 1
    asyncio.run(exercise())
