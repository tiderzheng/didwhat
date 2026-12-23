from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.generation import render_report
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.report_mcp import call_report_tool
from didwhat.report_models import ReportError
from report_fixtures import seeded


def _generate_multi_project_report(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    report = service.generate_report(
        wait=True,
        date_from="2026-12-08",
        date_to="2026-12-09",
        timezone="UTC",
    )
    return service, report


def _mcp_call(server, name, arguments):
    response = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert response is not None
    return response


def test_rest_cli_mcp_grouping_parity_and_content_md_contract(tmp_path, monkeypatch, capsys):
    service, report = _generate_multi_project_report(tmp_path, monkeypatch)
    report_id = report["report_id"]
    stored_content_md = service.get_report(report_id)["content_md"]
    assert stored_content_md == render_report(report, group_by="project")
    assert "Core" in stored_content_md and "Edge" in stored_content_md

    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        default_view = client.get(f"/api/reports/{report_id}")
        project_view = client.get(f"/api/reports/{report_id}", params={"group_by": "project"})
        date_view = client.get(f"/api/reports/{report_id}", params={"group_by": "date"})

        assert default_view.status_code == 200
        assert project_view.status_code == 200
        assert date_view.status_code == 200

        project = project_view.json()
        dated = date_view.json()
        assert default_view.json()["group_by"] == "project"
        assert project["group_by"] == "project"
        assert dated["group_by"] == "date"
        assert project["content_md"] == stored_content_md == dated["content_md"]
        assert project["view_content_md"] == stored_content_md
        assert project["content_by_date_md"] == dated["content_by_date_md"]
        assert dated["view_content_md"] == dated["content_by_date_md"]
        assert "## 2026-12-08" in dated["view_content_md"]
        assert "## 一、Core" in stored_content_md
        assert dated["view_content_md"] != stored_content_md

        invalid = client.get(f"/api/reports/{report_id}", params={"group_by": "week"})
        assert invalid.status_code == 400
        assert invalid.json()["detail"] == {
            "code": "invalid_group_by",
            "message": "group_by must be 'project' or 'date'.",
        }

    monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
    db_args = ["--db", str(service.config.db_path)]

    assert cli.main(db_args + ["reports", "--show", report_id, "--json"]) == 0
    cli_project = json.loads(capsys.readouterr().out)
    assert cli_project["group_by"] == "project"
    assert cli_project["content_md"] == stored_content_md
    assert cli_project["view_content_md"] == stored_content_md
    assert cli_project["content_by_date_md"] == project["content_by_date_md"]

    assert cli.main(db_args + ["reports", "--show", report_id, "--group-by", "date", "--json"]) == 0
    cli_dated = json.loads(capsys.readouterr().out)
    assert cli_dated["group_by"] == "date"
    assert cli_dated["content_md"] == stored_content_md
    assert cli_dated["view_content_md"] == dated["view_content_md"]
    assert cli_dated["content_by_date_md"] == dated["content_by_date_md"]

    assert cli.main(db_args + ["reports", "--show", report_id, "--group-by", "date"]) == 0
    plain_out = capsys.readouterr().out
    assert plain_out == dated["view_content_md"] + "\n"

    assert cli.main(db_args + ["report", "--from", "2026-12-08", "--to", "2026-12-09",
                               "--timezone", "UTC", "--group-by", "date", "--json"]) == 0
    cli_generated = json.loads(capsys.readouterr().out)
    assert cli_generated["group_by"] == "date"
    assert cli_generated["content_md"] == render_report(cli_generated, group_by="project")
    assert cli_generated["content_by_date_md"] == render_report(cli_generated, group_by="date")
    assert cli_generated["view_content_md"] == cli_generated["content_by_date_md"]

    for argv in (
        ["report", "--date", "2026-12-08", "--group-by", "week"],
        ["reports", "--show", report_id, "--group-by", "week"],
    ):
        with pytest.raises(SystemExit) as excinfo:
            cli.main(db_args + argv)
        assert excinfo.value.code == 2

    server = DidWhatMCPServer(service)
    tools = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    get_report_schema = next(tool["inputSchema"] for tool in tools if tool["name"] == "get_report")
    assert get_report_schema["properties"]["group_by"] == {"type": "string", "enum": ["project", "date"]}

    for group_by, rest_value in (("project", project), ("date", dated)):
        arguments = {"report_id": report_id}
        if group_by != "project":
            arguments["group_by"] = group_by
        response = _mcp_call(server, "get_report", arguments)
        assert not response["result"]["isError"]
        payload = json.loads(response["result"]["content"][0]["text"])
        assert payload["group_by"] == group_by
        assert payload["content_md"] == stored_content_md
        assert payload["view_content_md"] == rest_value["view_content_md"]
        assert payload["content_by_date_md"] == rest_value["content_by_date_md"]

    with pytest.raises(ReportError) as excinfo:
        call_report_tool(service, "get_report", {"report_id": report_id, "group_by": "week"})
    assert excinfo.value.code == "invalid_group_by"

    invalid_mcp = _mcp_call(server, "get_report", {"report_id": report_id, "group_by": "week"})
    if "result" in invalid_mcp:
        assert invalid_mcp["result"]["isError"]
    else:
        assert invalid_mcp["error"]["code"] == -32602

    assert service.get_report(report_id)["content_md"] == stored_content_md


def test_grouping_reads_do_not_change_edit_and_snapshot_contracts(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    report = service.generate_report(wait=True, date="2026-12-08", timezone="UTC")
    report_id = report["report_id"]
    stored_content_md = service.get_report(report_id)["content_md"]

    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        dated = client.get(f"/api/reports/{report_id}", params={"group_by": "date"})
        assert dated.status_code == 200 and dated.json()["content_md"] == stored_content_md
        core_id = next(project["project_id"] for project in dated.json()["projects"] if project["project_name"] == "Core")
        edited = client.patch(
            f"/api/reports/{report_id}",
            json={"expected_revision": dated.json()["revision"], "project_contents": {core_id: "已核对：按项目编辑。"}},
        )
        assert edited.status_code == 200
        edited_payload = edited.json()
        assert "group_by" not in edited_payload
        assert "已核对：按项目编辑。" in edited_payload["content_md"]
        assert "## 一、Core" in edited_payload["content_md"]
        assert client.get(f"/api/reports/{report_id}", params={"group_by": "date"}).json()["content_md"] == edited_payload["content_md"]
        saved = client.post(
            f"/api/reports/{report_id}/snapshots",
            json={"expected_revision": edited_payload["revision"]},
        )
        assert saved.status_code == 200 and saved.json()["snapshots"][0]["state"] == "confirmed"
