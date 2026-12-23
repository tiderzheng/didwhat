from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from didwhat.api import create_app
from didwhat.cli import main as cli_main
from didwhat.config import DidWhatConfig
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import FrictionSignals, NormalizedMessage, NormalizedSession
from didwhat.service import DidWhatService


def _seed_service(tmp_path: Path) -> DidWhatService:
    cfg = DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "test.db")
    svc = DidWhatService(cfg)

    day1_ms = int(datetime(2026, 12, 8, 10, 0).timestamp() * 1000)
    day2_ms = int(datetime(2026, 12, 9, 14, 30).timestamp() * 1000)

    s1 = NormalizedSession(
        source_tool="codex",
        instance_name="work-profile",
        native_session_id="sess-day1",
        started_at_ms=day1_ms,
        ended_at_ms=day1_ms + 600_000,
        cwd="/workspace/alpha",
        title="Build ingestion pipeline",
        first_user_prompt="Build ingestion pipeline for alpha",
        turn_count=4,
        tool_call_count=12,
        messages=[
            NormalizedMessage(seq=1, role="user", content="Build ingestion pipeline", timestamp_ms=day1_ms),
            NormalizedMessage(seq=2, role="assistant", content="Implemented parser and tests", timestamp_ms=day1_ms + 300_000),
        ],
        friction=FrictionSignals(tool_error_count=2, highlights=["Timeout on worker slot"]),
    )
    s2 = NormalizedSession(
        source_tool="pi",
        instance_name="default",
        native_session_id="sess-day2",
        started_at_ms=day2_ms,
        ended_at_ms=day2_ms + 900_000,
        cwd="/workspace/beta",
        title="Fix SSL proxy handshake",
        first_user_prompt="Fix SSL proxy handshake issue",
        turn_count=6,
        tool_call_count=8,
        messages=[
            NormalizedMessage(seq=1, role="user", content="Fix SSL proxy handshake", timestamp_ms=day2_ms),
        ],
        friction=FrictionSignals(tool_error_count=1, retry_count=2, highlights=["TLS EOF on relay"]),
    )
    svc.store.upsert_session(s1, "proj:alpha", "alpha", None)
    svc.store.upsert_session(s2, "proj:beta", "beta", None)
    return svc


def test_service_date_filtering_and_rules(tmp_path: Path) -> None:
    svc = _seed_service(tmp_path)

    single = svc.list_projects(single_date="2026-12-09")
    assert single["overview"]["session_count"] == 1
    assert single["projects"][0]["project_name"] == "beta"

    ranged = svc.list_projects(date_from="2026-12-08", date_to="2026-12-09")
    assert ranged["overview"]["project_count"] == 2
    assert ranged["overview"]["session_count"] == 2

    # Map both directories under a single project name via rule
    res = svc.upsert_project_rule("/workspace", "path_prefix", "Unified Platform", priority=10)
    assert res["recomputed_sessions"] == 2

    after = svc.list_projects(date_from="2026-12-08", date_to="2026-12-09")
    assert after["overview"]["project_count"] == 1
    assert after["projects"][0]["project_name"] == "Unified Platform"


def test_mcp_jsonrpc_protocol(tmp_path: Path) -> None:
    svc = _seed_service(tmp_path)
    mcp = DidWhatMCPServer(svc)

    init_resp = mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "didwhat"

    tools_resp = mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"sync_sessions", "list_projects", "query_sessions", "get_session_detail", "upsert_project_rule"} <= tool_names

    call_resp = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_projects", "arguments": {"date_from": "2026-12-08", "date_to": "2026-12-09"}},
        }
    )
    assert call_resp["result"]["isError"] is False
    payload = json.loads(call_resp["result"]["content"][0]["text"])
    assert payload["overview"]["session_count"] == 2


def test_rest_api_and_cli(tmp_path: Path, capsys) -> None:
    svc = _seed_service(tmp_path)
    app = create_app(svc)
    with TestClient(app, base_url="http://127.0.0.1:3890", headers={"Accept": "application/json, text/event-stream"}) as client:
    
        assert client.get("/api/health").status_code == 200
        r = client.get("/api/projects", params={"date": "2026-12-09"})
        assert r.status_code == 200
        body = r.json()
        assert body["overview"]["session_count"] == 1
        uid = body["projects"][0]["sessions"][0]["uid"]
    
        # Detail & toggle included
        assert client.get(f"/api/sessions/{uid}").status_code == 200
        assert client.patch(f"/api/sessions/{uid}", json={"included_in_report": False}).status_code == 200
    
        inc_only = client.get("/api/projects", params={"date": "2026-12-09", "included_only": "true"}).json()
        assert inc_only["overview"]["session_count"] == 0
    
        # HTTP MCP endpoint works identically
        mcp_r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
        assert mcp_r.status_code == 200
        assert len(mcp_r.json()["result"]["tools"]) >= 8

    # CLI JSON output test
    rc = cli_main(["--db", str(tmp_path / "test.db"), "projects", "--from", "2026-12-08", "--to", "2026-12-09", "--json"])
    assert rc == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["overview"]["session_count"] == 2
