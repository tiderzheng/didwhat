from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.config import DidWhatConfig
from didwhat.llm_provider import LLMProvider
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage, NormalizedSession, SourceDescriptor
from didwhat.service import DidWhatService
from didwhat.usage_metrics import UsageCollector, normalize_usage, usage_event
from report_fixtures import ms, seeded


@pytest.mark.parametrize("kind,raw,input_tokens,total", [
    ("openai", {"prompt_tokens": 100, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 90}}, 100, 104),
    ("openai", {"input_tokens": 100, "output_tokens": 4, "cached_input_tokens": 90, "total_tokens": 107}, 100, 107),
    ("anthropic", {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 5}, 105, 109),
    ("pi", {"input": 10, "output": 4, "cacheRead": 90, "cacheWrite": 5, "totalTokens": 109}, 105, 109),
    ("opencode", {"input": 10, "output": 4, "cache": {"read": 90, "write": 5}}, 105, 109),
    ("dsh", {"inputTokens": 10, "cacheReadTokens": 90, "cacheWriteTokens": 5, "totalTokens": 109}, 105, 109),
])
def test_usage_normalization_preserves_disjoint_and_inclusive_cache_meanings(kind, raw, input_tokens, total):
    result = normalize_usage(raw, kind)
    assert result["input_tokens"] == input_tokens and result["output_tokens"] == 4
    assert result["total_tokens"] == total and result["cache_read_tokens"] == 90
    assert result["other_tokens"] == total - input_tokens - 4


def test_missing_usage_is_unknown_not_zero_or_estimated():
    assert all(value is None for value in normalize_usage({}).values())
    partial = normalize_usage({"prompt_tokens": 100})
    assert partial["input_tokens"] == 100 and partial["total_tokens"] is None
    assert normalize_usage({"input_tokens": 10, "output_tokens": 2, "cached_input_tokens": 99})["cache_read_tokens"] == 10
    assert usage_event("one", 1, {"modelId": "not-a-model-name"}, {"input_tokens": 10, "output_tokens": 2})["model"] == "未注明模型"


def test_codex_cumulative_notifications_and_response_updates_are_not_double_counted():
    meter = UsageCollector()
    info = {"total_token_usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        "last_token_usage": {"input_tokens": 20, "output_tokens": 2}}
    meter.codex("one", 1, "a", info)
    meter.codex("repeat", 2, "a", info)
    meter.codex("two", 3, "b", {"total_token_usage": {"input_tokens": 150, "output_tokens": 30, "total_tokens": 180}})
    assert len(meter.events) == 2 and sum(event["total_tokens"] for event in meter.events.values()) == 82
    meter.add("two", 3, "b", {"input_tokens": 50, "output_tokens": 12})
    assert len(meter.events) == 2 and meter.events["two"]["total_tokens"] == 62


def add_session(service, native="one", tool="codex", model="qwen", tokens=0, events=None, linked=None, instance="default"):
    first, last = ms("2026-12-08T23:00:00Z"), ms("2026-12-09T00:30:00Z")
    session = NormalizedSession(tool, instance, native, first, last, model=model, tokens_used=tokens,
        title="Synthetic usage", messages=[NormalizedMessage(1, "assistant", "Delivered", first)],
        linked_ids=linked or [], usage_events=events or [])
    uid, _ = service.store.upsert_session(session, "synthetic-core", "Core", None)
    return uid, session


def event(name, timestamp, model="qwen", total=12):
    return usage_event(name, ms(timestamp) if timestamp else None, model,
        {"input_tokens": total - 2, "output_tokens": 2, "cached_input_tokens": 4})


@pytest.fixture
def service(tmp_path):
    return DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "usage.db"))


def test_usage_is_date_timezone_scoped_and_separates_legacy_counters(service):
    add_session(service, tokens=999, events=[event("one", "2026-12-08T23:00:00Z"), event("two", "2026-12-09T00:00:00Z"), event("undated", None, total=20)])
    add_session(service, "legacy", model="old-model", tokens=800)
    shanghai = service.get_model_usage(date="2026-12-09", timezone="Asia/Shanghai")
    assert shanghai["summary"]["total_tokens"] == 24 and shanghai["summary"]["record_count"] == 2
    assert shanghai["unallocated"]["total_tokens"] == 820
    assert shanghai["series"][0]["date"] == "2026-12-09"
    utc = service.get_model_usage(date="2026-12-09", timezone="UTC", model="qwen")
    assert utc["summary"]["total_tokens"] == 12 and utc["unallocated"]["total_tokens"] == 20
    assert utc["summary"]["cache_hit_rate"] == .4


def test_canonical_sources_are_counted_once_and_explicit_source_filters_keep_identity(service):
    values = [event("one", "2026-12-09T00:00:00Z"), event("two", "2026-12-09T00:01:00Z")]
    uid, original = add_session(service, events=values)
    other, _ = add_session(service, "mirror", tool="orca", linked=["codex:one"], events=values)
    assert uid == other
    value = service.get_model_usage(all_time=True)
    assert value["summary"]["total_tokens"] == 24 and value["summary"]["session_count"] == 1
    assert value["models"][0]["sources"] == ["codex"]
    assert service.get_model_usage(all_time=True, source="orca")["summary"]["total_tokens"] == 24
    original.usage_events = values[:1]
    service.store.upsert_session(original, "synthetic-core", "Core", None)
    assert service.get_model_usage(all_time=True, source="codex")["summary"]["total_tokens"] == 12
    assert service.get_model_usage(all_time=True)["models"][0]["sources"] == ["orca"]


def test_same_event_id_in_distinct_sessions_is_not_an_identity_merge(service):
    uid, _ = add_session(service, events=[event("one", "2026-12-09T00:00:00Z")])
    add_session(service, "different", instance="work", events=[event("one", "2026-12-09T00:00:00Z")])
    service.set_session_included(uid, False)
    value = service.get_model_usage(all_time=True)
    assert value["summary"]["total_tokens"] == 24 and value["summary"]["session_count"] == 2
    assert service.get_model_usage(all_time=True, source="codex:work")["summary"]["total_tokens"] == 12


def test_source_usage_replacement_rolls_back_with_its_source_transaction(service):
    _, session = add_session(service, events=[event("one", "2026-12-09T00:00:00Z")])
    session.usage_events = [event("two", "2026-12-09T00:00:00Z", total=100)]
    with pytest.raises(RuntimeError):
        with service.store.batch():
            service.store.upsert_session(session, "synthetic-core", "Core", None)
            raise RuntimeError("Synthetic rollback")
    assert service.get_model_usage(all_time=True)["summary"]["total_tokens"] == 12


def test_incomplete_token_breakdowns_do_not_inflate_the_complete_token_chart(service):
    from didwhat.usage_schema import insert_call
    with service.store.batch() as conn:
        for index, raw in enumerate([{"prompt_tokens": 100}, {"prompt_tokens": 10, "completion_tokens": 2}]):
            insert_call(conn, dict(event_id=str(index), job_id=None, report_id=None,
                timestamp_ms=ms("2026-12-09T00:00:00Z"), model="qwen", actual_model="KCoder", stage="write", project_id=None,
                project_name="Core", failed=0, error_code=None, duration_ms=1, origin="call", **normalize_usage(raw)))
    value = service.get_model_usage(scope="reports", all_time=True)
    assert value["summary"]["input_tokens"] == 110 and value["summary"]["total_tokens"] == 12
    assert value["summary"]["usage_covered_records"] == 1
    assert value["series"][0]["token_parts"] == {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 0, "other_tokens": 0}


def test_historical_collection_is_offered_only_until_supported_sources_are_read(service):
    uid, session = add_session(service, tokens=800)
    with service.store.batch() as conn:
        payload = json.loads(conn.execute("SELECT payload_json FROM session_provenance WHERE session_uid=?", (uid,)).fetchone()[0])
        payload.pop("usage_collected")
        conn.execute("UPDATE session_provenance SET payload_json=? WHERE session_uid=?", (json.dumps(payload), uid))
    assert service.get_model_usage(all_time=True)["unallocated"]["backfill_session_count"] == 1
    service.store.upsert_session(session, "synthetic-core", "Core", None)
    value = service.get_model_usage(all_time=True)
    assert value["unallocated"]["total_tokens"] == 800 and value["unallocated"]["backfill_session_count"] == 0


def test_project_rename_uses_live_project_identity_and_filters(service):
    uid, _ = add_session(service, events=[event("one", "2026-12-09T00:00:00Z")])
    project_id = service.get_session_detail(uid)["project_id"]
    from didwhat.usage_schema import insert_call
    with service.store.batch() as conn:
        insert_call(conn, dict(event_id="rename-call", job_id=None, report_id=None,
            timestamp_ms=ms("2026-12-09T00:00:00Z"), model="qwen", actual_model="KCoder", stage="write", project_id=project_id,
            project_name="Core", failed=0, error_code=None, duration_ms=1, origin="call", **normalize_usage({"input_tokens": 10, "output_tokens": 2})))
    service.rename_project("Core", "Renamed Core", project_id)
    value = service.get_model_usage(all_time=True, project_id=project_id)
    assert value["projects"][0]["project_name"] == "Renamed Core" and value["summary"]["total_tokens"] == 12
    assert service.get_model_usage(scope="reports", all_time=True, project_id=project_id)["projects"][0]["project_name"] == "Renamed Core"
    assert service.get_model_usage(all_time=True, project_id="0" * 32)["summary"]["record_count"] == 0


def test_long_history_buckets_monthly_without_losing_records(service):
    values = [event(str(i), f"2026-{month:02d}-09T00:00:00Z") for i, month in enumerate(range(1, 13))]
    add_session(service, events=values)
    value = service.get_model_usage(all_time=True)
    assert value["granularity"] == "month" and len(value["series"]) == 12
    assert sum(row["total_tokens"] for row in value["series"]) == 144


def test_new_report_ledger_counts_attempts_not_cached_extraction_and_uses_call_date(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    value = service.get_model_usage(scope="reports", all_time=True)
    assert value["summary"]["record_count"] == 2 and value["summary"]["total_tokens"] == 30
    assert value["summary"]["failed_count"] == 0 and value["legacy_report_records"] == 0
    assert {row["stage"]: row["record_count"] for row in value["stages"]} == {"extract": 1, "write": 1}
    assert service.get_model_usage(scope="reports", date="2026-12-08", timezone="UTC")["summary"]["record_count"] == 0


def test_connection_tests_are_recorded_as_self_calls_without_a_report_job(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    assert service.test_report_provider()["ok"]
    value = service.get_model_usage(scope="reports", all_time=True)
    assert value["summary"]["record_count"] == 1 and value["summary"]["total_tokens"] == 15
    assert value["stages"][0]["stage"] == "test" and not service.list_report_jobs()["jobs"]


def test_old_failed_job_budget_counts_remain_separate_from_dated_call_records(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    from didwhat.report_models import normalize_request
    job = service.reports.repo.enqueue("generate", normalize_request({"date": "2026-12-08"}),
        dict(service.reports.settings(), extraction_model="qwen", writing_model="qwen"))
    with service.store.batch() as conn:
        conn.execute("UPDATE report_jobs SET state='failed',progress_json=? WHERE job_id=?", ('{"calls":80}', job["job_id"]))
    value = service.get_model_usage(scope="reports", all_time=True, model="qwen")
    assert value["historical_job_attempts"] == 80 and value["summary"]["record_count"] == 0
    assert service.get_model_usage(scope="reports", all_time=True, model="other")["historical_job_attempts"] == 0


def test_failed_json_response_usage_is_retained_and_format_retry_is_counted(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    calls = []
    def handle(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, json={"model": "KCoder", "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                "choices": [{"finish_reason": "stop", "message": {"content": '{"facts":['}}]})
        return supplier.handle(request)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handle))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    value = service.get_model_usage(scope="reports", all_time=True)
    assert report["generation"]["json_retries"] == 1
    assert value["summary"]["record_count"] == 3 and value["summary"]["total_tokens"] == 37
    assert value["summary"]["failed_count"] == 1 and value["summary"]["usage_covered_records"] == 3
    assert "KCoder" in next(row for row in value["models"] if row["model"] == "extract")["actual_models"]


def test_v3_migration_backfills_known_successful_reports_once(tmp_path, monkeypatch):
    service, _, uid, _ = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    service.rewrite_report(report["report_id"], report["projects"][0]["project_id"], report["revision"], "More concise", wait=True)
    service.set_session_included(uid, False)
    with service.store.batch() as conn:
        conn.execute("DROP TABLE source_model_usage")
        conn.execute("DROP TABLE report_model_usage")
        conn.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    migrated = DidWhatService(service.config)
    value = migrated.get_model_usage(scope="reports", all_time=True)
    assert value["summary"]["total_tokens"] == 30 and value["legacy_report_records"] == 2
    assert value["unallocated_report_usage"]["record_count"] == 1
    assert value["unallocated_report_usage"]["total_tokens"] == 15
    assert migrated.get_report(report["report_id"])["revision"] == 2
    assert not migrated.get_session_detail(uid)["included_in_report"]
    assert DidWhatService(service.config).get_model_usage(scope="reports", all_time=True)["summary"]["record_count"] == 2
    with migrated.store.connection() as conn:
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_api_cli_and_mcp_statistics_do_not_require_model_configuration(service, monkeypatch, capsys):
    add_session(service, events=[event("one", "2026-12-09T00:00:00Z")])
    service.reports.provider_factory = lambda *_: pytest.fail("statistics must not call a model")
    with TestClient(create_app(service), base_url="http://127.0.0.1") as client:
        value = client.get("/api/model-usage?date=2026-12-09&timezone=UTC").json()
        assert value["summary"]["total_tokens"] == 12
        assert client.get("/api/model-usage?date_from=2026-12-09").status_code == 400
    assert DidWhatMCPServer(service)._call_tool("get_model_usage", {"all_time": True})["summary"]["total_tokens"] == 12
    monkeypatch.setattr(cli, "DidWhatService", lambda _: service)
    assert cli.main(["usage", "--all", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["total_tokens"] == 12


def test_codex_and_claude_parsers_capture_usage_before_text_filtering(tmp_path):
    from didwhat.adapters.codex import _parse_codex_jsonl
    from didwhat.adapters.claude import ClaudeAdapter
    path = tmp_path / "codex.jsonl"
    rows = [{"type": "session_meta", "timestamp": "2026-12-08T10:00:00Z", "payload": {"id": "one"}},
        {"type": "turn_context", "payload": {"model": "first"}},
        {"type": "event_msg", "timestamp": "2026-12-08T10:00:01Z", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": 10, "output_tokens": 2}, "total_token_usage": {"input_tokens": 100, "output_tokens": 20}}}}]
    path.write_text("\n".join(json.dumps(row) for row in rows + [rows[-1]]), encoding="utf-8")
    parsed = _parse_codex_jsonl(path, "default")
    assert len(parsed.usage_events) == 1 and parsed.usage_events[0]["model"] == "first"
    claude = tmp_path / "claude.jsonl"
    rows = [{"type": "assistant", "timestamp": "2026-12-08T10:00:00Z", "message": {
        "id": "msg-one", "model": "sonnet", "usage": {"input_tokens": 10, "output_tokens": value}, "content": []}} for value in (2, 5)]
    claude.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    adapter = ClaudeAdapter(SourceDescriptor("claude", "claude", "default", "Claude", str(tmp_path), True))
    parsed = adapter._parse_file(claude, claude.stat())
    assert len(parsed.usage_events) == 1 and parsed.usage_events[0]["total_tokens"] == 15


def test_dsh_usage_is_disjoint_and_fork_parent_usage_is_excluded(tmp_path):
    from didwhat.adapters.dsh import DshAdapter
    path = tmp_path / "dsh.jsonl"
    rows = [{"type": "session", "version": 4, "id": "one", "isSeeded": True},
        {"type": "request/context", "data": {"model": "qwen"}},
        {"type": "assistant/message", "seq": 1, "time": 1000, "data": {"usage": {"inputTokens": 900, "outputTokens": 1}}},
        {"type": "session/end-seed", "data": {"inherited": True}},
        {"type": "assistant/attempt", "seq": 2, "time": 2000, "data": {"stream": [{"type": "chunk", "chunk": {
            "type": "usage", "usage": {"inputTokens": 10, "cacheReadTokens": 90, "cacheWriteTokens": 5, "totalTokens": 109}}}]}}]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    adapter = DshAdapter(SourceDescriptor("dsh", "dsh", "default", "DSH", str(tmp_path), True))
    parsed = adapter._parse_zstd_fallback(path, "one", path.stat())
    assert len(parsed.usage_events) == 1
    assert parsed.usage_events[0]["total_tokens"] == 109 and parsed.usage_events[0]["failed"]
