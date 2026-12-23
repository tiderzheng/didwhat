from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage, NormalizedSession
from report_fixtures import seeded
from test_review_regressions import DAY, TS, make_planner


@pytest.mark.parametrize("entry", ["cli", "mcp", "rest"])
def test_entrypoints_send_only_the_exact_selected_instance(entry, tmp_path, monkeypatch, capsys):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    native = "11111111-2222-3333-4444-555555555555"
    for name, text in [("work", "EXPECTED"), ("home", "OUT_OF_SCOPE_LONGER")]:
        service.store.upsert_session(NormalizedSession("codex", name, native, TS, TS, title=text,
            messages=[NormalizedMessage(1, "assistant", text, TS)]), "core", "Core", None)
    selection = {"date": DAY, "timezone": "UTC", "source": "codex:work"}
    if entry == "cli":
        monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
        assert cli.main(["report", "--date", DAY, "--timezone", "UTC", "--source", "codex:work", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
    elif entry == "mcp":
        report = DidWhatMCPServer(service)._call_tool("generate_report", dict(selection, wait=True))
    else:
        monkeypatch.setattr(service.reports, "start", lambda: None)
        client = TestClient(create_app(service), base_url="http://127.0.0.1:3890")
        created = client.post("/api/reports/generate", json=selection)
        assert created.status_code == 202
        report = service.reports.wait(created.json()["job_id"])
    assert "EXPECTED" in report["content_md"]
    assert [e["content"] for c in supplier.calls for e in c.get("evidence", [])] == ["EXPECTED"]


@pytest.mark.parametrize("entry", ["cli", "mcp", "rest"])
def test_omitted_backlog_selection_keeps_default_all_and_empty_never_sends(entry, tmp_path, monkeypatch, capsys):
    service, planner = make_planner(tmp_path, monkeypatch)
    service.create_backlog_item("Other", "second")
    if entry == "cli":
        monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
        assert cli.main(["backlog", "plan", "--date", DAY, "--item-id", "", "--json"]) == 1
        assert not json.loads(capsys.readouterr().out)["ok"] and not planner.calls
        assert cli.main(["backlog", "plan", "--date", DAY, "--json"]) == 0
        plan = json.loads(capsys.readouterr().out)
    elif entry == "mcp":
        server = DidWhatMCPServer(service)
        response = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "plan_backlog_spread", "arguments": {"target_dates": [DAY], "item_ids": []}}})
        assert response["error"]["code"] == -32602 and not planner.calls
        plan = server._call_tool("plan_backlog_spread", {"target_dates": [DAY]})
        applied = server._call_tool("apply_backlog_plan", {"plan_id": plan["plan_id"]})
        assert applied["applied_items"] == 2
    else:
        client = TestClient(create_app(service), base_url="http://127.0.0.1:3890")
        invalid = client.post("/api/report-backlog/plan", json={"target_dates": [DAY], "item_ids": []})
        assert invalid.status_code in {400, 422} and not planner.calls
        created = client.post("/api/report-backlog/plan", json={"target_dates": [DAY]})
        assert created.status_code == 200
        plan = created.json()
    assert len(plan["item_ids"]) == 2 and len(planner.calls) == 1
    assert {item["item_id"] for item in planner.calls[0]["items"]} == set(plan["item_ids"])


def test_rest_conflict_returns_changed_items_without_partial_application(tmp_path, monkeypatch):
    service, _ = make_planner(tmp_path, monkeypatch)
    plan = service.plan_backlog_spread([DAY])
    iid = plan["item_ids"][0]
    service.update_backlog_item(iid, {"text": "manual"})
    client = TestClient(create_app(service), base_url="http://127.0.0.1:3890")
    failed = client.post(f"/api/report-backlog/plans/{plan['plan_id']}/apply")
    assert failed.status_code == 409
    assert failed.json()["detail"]["code"] == "plan_conflict"
    assert failed.json()["detail"]["conflicts"][0]["item_id"] == iid
    assert service.list_backlog_items()["items"][0]["planned_date"] is None


def test_rest_import_empty_and_missing_projects_never_write(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date=DAY, timezone="UTC", wait=True)
    client = TestClient(create_app(service), base_url="http://127.0.0.1:3890")
    for selected in [[], [report["projects"][0]["project_id"], "missing"]]:
        result = client.post("/api/report-backlog/import-report", json={"report_id": report["report_id"], "project_ids": selected})
        assert result.status_code == 400 and service.list_backlog_items()["counts"]["total"] == 0
