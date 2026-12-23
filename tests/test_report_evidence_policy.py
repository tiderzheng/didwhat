from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage, NormalizedSession
from didwhat.report_models import ReportError
from report_fixtures import ms, seeded


PERIOD = {"date_from": "2026-11-30", "date_to": "2026-12-06", "timezone": "Asia/Shanghai"}
ACTIVITY = ms("2026-12-02T02:00:00Z")


def put(service, project, native, tool, messages, incomplete=False):
    value = NormalizedSession(tool, "default", native, ACTIVITY, ACTIVITY + 1, title=native,
        messages=messages, meta={"evidence_incomplete": incomplete})
    if tool == "agy":
        value.meta.update(extraction="protobuf_wire_heuristic", date_precision="file-mtime")
    return service.store.upsert_session(value, project, project, None)[0]


def test_weekly_skips_515_undated_messages_and_localizes_four_missing_transcripts(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    for name, dated, undated in (("chat-ui", 78, 467), ("doc-review", 758, 42), ("alice", 0, 6)):
        if dated:
            put(service, name, name + "-dated", "codex", [
                NormalizedMessage(i, "assistant", f"{name} delivery {i} validated", ACTIVITY + i) for i in range(1, dated + 1)])
        put(service, name, name + "-undated", "agy", [
            NormalizedMessage(i, "assistant", "UNDATED_NOT_A_WEEKLY_ACHIEVEMENT", 0 if i == 1 else None)
            for i in range(1, undated + 1)])
    affected = {}
    for name, tool in (("collector", "dsh"), ("test", "dsh"), ("notes-app", "pi"), ("demo-learning", "dsh")):
        affected[name] = put(service, name, name + "-missing", tool, [], incomplete=True)
    put(service, "collector", "collector-valid", "dsh", [NormalizedMessage(1, "assistant", "Collector endpoint validated", ACTIVITY)])

    before = service.get_report_evidence(**PERIOD, max_chars=500)
    assert before["source_sync_errors"] == {} and not before["input_complete"]
    assert before["undated_message_count"] == 515 and len(before["evidence_issues"]) == 7
    assert sum(issue["evidence_incomplete"] for issue in before["evidence_issues"]) == 4
    report = service.generate_report(**PERIOD, wait=True)
    assert not report["input_complete"] and not report["stale"]
    assert report["generation"]["snapshot_hits"] == 0
    assert report["evidence_issues"] == before["evidence_issues"]
    assert {p["project_name"] for p in report["projects"]} == {"chat-ui", "doc-review", "collector"}
    events = [event for call in supplier.calls for event in call.get("evidence", [])]
    assert len(events) == 837 and all(event["scope"] == "period" and event["timestamp_ms"] for event in events)
    assert "UNDATED_NOT_A_WEEKLY_ACHIEVEMENT" not in json.dumps(supplier.calls)
    assert "素材待核对" not in report["content_md"]
    assert all(ref["scope"] == "period" for project in report["projects"] for fact in project["facts"] for ref in fact["references"])
    assert service.get_report_evidence(**PERIOD, max_chars=500)["total_message_count"] == before["total_message_count"]

    project_id = service.get_session_detail(affected["notes-app"])["project_id"]
    noted = service.generate_report(**PERIOD, project_ids=[project_id],
        notes=[{"project_id": project_id, "text": "2026-12-02：主持方案评审，修订待复核。"}], wait=True)
    assert noted["projects"][0]["facts"][0]["status"] == "user_reported"
    assert noted["projects"][0]["items"][0]["references"][0]["kind"] == "manual"
    assert len(noted["evidence_issues"]) == 1 and noted["evidence_issues"][0]["uid"] == affected["notes-app"]


@pytest.mark.parametrize("tool,messages,incomplete", [
    ("agy", [NormalizedMessage(1, "assistant", "Undated completed claim")], False),
    ("dsh", [], True),
])
def test_unknown_only_material_still_requires_real_evidence_or_a_note(tool, messages, incomplete, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    uid = put(service, "Unknown", "unknown-only", tool, messages, incomplete)
    project_id = service.get_session_detail(uid)["project_id"]
    with pytest.raises(ReportError) as failure:
        service.generate_report(**PERIOD, project_ids=[project_id], wait=True)
    assert failure.value.code == "no_reportable_evidence" and not supplier.calls


def test_incomplete_transcript_cannot_turn_a_tool_call_into_completion(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    put(service, "Incomplete", "tool-call-only", "dsh", [
        NormalizedMessage(1, "tool", "Run deployment", ACTIVITY, meta={"event": "tool_call"})], incomplete=True)
    with pytest.raises(ReportError) as failure:
        service.generate_report(**PERIOD, wait=True)
    assert failure.value.code == "unsupported_completion"


@pytest.mark.parametrize("entrypoint", ["cli", "mcp", "rest"])
def test_native_entrypoints_generate_with_coverage_gaps_by_default(entrypoint, tmp_path, monkeypatch, capsys):
    service, _, _, value = seeded(tmp_path, monkeypatch)
    value.messages.append(NormalizedMessage(4, "assistant", "UNSUPPORTED_UNDATED_DELIVERY"))
    value.meta["evidence_incomplete"] = True
    service.store.upsert_session(value, "core", "Core", None)
    selection = {"date": "2026-12-08", "timezone": "UTC"}
    if entrypoint == "cli":
        monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
        assert cli.main(["--db", str(service.config.db_path), "report", "--date", selection["date"], "--timezone", "UTC", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
    elif entrypoint == "mcp":
        report = DidWhatMCPServer(service)._call_tool("generate_report", dict(selection, wait=True))
    else:
        with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
            created = client.post("/api/reports/generate", json=selection)
            assert created.status_code == 202
            for _ in range(100):
                job = client.get("/api/report-jobs/" + created.json()["job_id"]).json()
                if job["state"] in {"succeeded", "failed"}:
                    break
                time.sleep(0.02)
            assert job["state"] == "succeeded", job
            report = client.get("/api/reports/" + job["report_id"]).json()
    assert not report["input_complete"] and report["evidence_issues"][0]["evidence_incomplete"]
    assert "Day one" in report["content_md"] and "UNSUPPORTED_UNDATED" not in report["content_md"]
    assert "素材待核对" not in report["content_md"]


def test_plain_cli_keeps_coverage_notices_out_of_report_stdout(tmp_path, monkeypatch, capsys):
    service, _, _, value = seeded(tmp_path, monkeypatch)
    value.messages.append(NormalizedMessage(4, "assistant", "UNSUPPORTED_UNDATED_DELIVERY"))
    service.store.upsert_session(value, "core", "Core", None)
    monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
    assert cli.main(["--db", str(service.config.db_path), "report", "--date", "2026-12-08", "--timezone", "UTC"]) == 0
    captured = capsys.readouterr()
    assert "Day one" in captured.out and "素材待核对" not in captured.out
    assert "未注明活动日期" in captured.err and "evidence_issues" in captured.err
