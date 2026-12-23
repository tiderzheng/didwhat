from __future__ import annotations

import json
import sqlite3

import httpx
import pytest

from didwhat.config import DidWhatConfig
from didwhat.generation import GenerationPipeline
from didwhat.llm_provider import LLMProvider
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage, SourceDescriptor
from didwhat.report_models import ReportError, json_text, normalize_request, normalize_settings, require_provider
from report_fixtures import ms, put, seeded


def test_reading_pages_do_not_limit_model_packets_and_all_501_messages_are_seen(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    timestamp = ms("2026-12-08T10:00:00Z")
    uid, _ = put(service, "large", [NormalizedMessage(n, "assistant", f"Delivered unit {n}", timestamp + n) for n in range(1, 502)], "Large", "large")
    project_id = service.get_session_detail(uid)["project_id"]
    service.configure_reports(dict(service.reports.settings(), input_chars=500000, max_calls=2))
    report = service.generate_report(date="2026-12-08", timezone="UTC", project_ids=[project_id], wait=True)
    extraction = [call for call in supplier.calls if "evidence" in call]
    assert len(extraction) == 1 and len(extraction[0]["evidence"]) == 501
    assert {e["seq"] for e in extraction[0]["evidence"]} == set(range(1, 502))
    assert report["generation"]["calls"] == 2


def test_packet_sizes_include_json_escaping_and_preserve_all_original_fragments(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    settings = dict(service.reports.settings(), input_chars=4000)
    pipeline = GenerationPipeline(service, service.reports.repo, settings, lambda value: None, supplier.provider)
    original = "😀\x00\"\\" * 2500
    row = {"content": original, "content_offset": 7, "continues": False, "evidence_id": "original", "seq": 1}
    packets = pipeline.packets(iter([row]), {"date": "2026-12-08"}, "evidence")
    assert all(len(json_text(packet)) <= 4000 for packet in packets)
    fragments = [fragment for packet in packets for fragment in packet["evidence"]]
    assert "".join(e["content"] for e in fragments) == original
    assert [e["content_offset"] for e in fragments] == [7 + sum(len(p["content"]) for p in fragments[:n]) for n in range(len(fragments))]
    assert not fragments[-1]["continues"]


def test_failed_pre_sync_produces_committed_work_and_does_not_save_a_false_checkpoint(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    service.store.upsert_source_status(SourceDescriptor("broken", "pi", "default", "Pi", "fixture", True), "error", "Read failed")
    monkeypatch.setattr(service, "sync", lambda **kwargs: {"ok": False, "sources": [{"source_key": "broken", "error": "Read failed"}]})
    report = service.generate_report(date="2026-12-08", timezone="UTC", sync_before=True, wait=True)
    assert "Day one" in report["content_md"] and not report["input_complete"]
    job = service.list_report_jobs()["jobs"][0]
    assert job["state"] == "succeeded" and job["progress"]["sync_checkpoint"] is None
    assert job["progress"]["sync_errors"] == ["broken"]


@pytest.mark.parametrize("mode", ["recover", "repeat", "cancel", "budget"])
def test_transient_retry_is_bounded_budgeted_and_cancellable(mode, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    attempts = []
    if mode == "budget":
        service.configure_reports(dict(service.reports.settings(), max_calls=1))
    def handler(request):
        attempts.append(request)
        if mode == "repeat":
            raise httpx.ConnectError("temporary failure", request=request)
        if len(attempts) == 1:
            if mode == "cancel":
                service.cancel_report_job(service.reports._active)
            return httpx.Response(503, headers={"retry-after": "0"})
        return supplier.handle(request)
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    if mode == "recover":
        report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
        assert report["generation"]["provider_retries"] == 1 and report["generation"]["calls"] == 3
        assert len(attempts) == 3
    else:
        with pytest.raises(ReportError) as failure:
            service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
        assert failure.value.code == {"repeat": "provider_connection", "cancel": "cancelled", "budget": "provider_temporary"}[mode]
        assert len(attempts) == (3 if mode == "repeat" else 1) and not service.list_reports()["reports"]


def test_undated_edits_and_sync_status_do_not_make_dated_work_stale(tmp_path, monkeypatch):
    service, _, _, value = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    value.messages.append(NormalizedMessage(4, "assistant", "Untimed context changed"))
    service.store.upsert_session(value, "core", "Core", None)
    service.store.upsert_source_status(SourceDescriptor("broken", "pi", "default", "Pi", "fixture", True), "error", "Later sync failed")
    assert not service.get_report(report["report_id"])["stale"]
    snapshots = service.save_snapshot(report["report_id"], report["revision"])["snapshots"]
    assert not service.get_snapshot(snapshots[0]["snapshot_id"])["stale"]


def test_exclusions_keep_unseen_snapshot_only_projects_and_legacy_replays_work(tmp_path, monkeypatch):
    service, _, core_uid, _ = seeded(tmp_path, monkeypatch)
    outside = ms("2026-12-01T10:00:00Z")
    uid, _ = put(service, "offline", [NormalizedMessage(1, "assistant", "Historical work", outside)], "Offline", "offline")
    offline = service.get_session_detail(uid)["project_id"]
    core = service.get_session_detail(core_uid)["project_id"]
    daily = service.generate_report(date="2026-12-07", timezone="UTC", project_ids=[offline],
        notes=[{"project_id": offline, "text": "完成线下评审。"}], wait=True)
    service.save_snapshot(daily["report_id"], daily["revision"])
    weekly = service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", excluded_project_ids=[core], wait=True)
    assert [p["project_id"] for p in weekly["projects"]] == [offline] and weekly["generation"]["snapshot_hits"] == 1
    request = {"date": "2026-12-08", "timezone": "UTC"}
    first = service.generate_report(**request, work_key="legacy-replay", wait=True)
    replay = service.generate_report(**request, excluded_project_ids=[], work_key="legacy-replay", wait=True)
    assert replay["report_id"] == first["report_id"]


def test_history_filters_precede_limits_and_pages_are_complete_in_native_mcp(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    repo = service.reports.repo
    old = repo.enqueue("generate", normalize_request({"date": "2026-11-30", "timezone": "UTC"}), service.reports.settings())
    with service.store.batch() as conn:
        conn.execute("UPDATE report_jobs SET created_at_ms=1 WHERE job_id=?", (old["job_id"],))
    for _ in range(110):
        repo.enqueue("generate", normalize_request({"date": "2026-12-10", "timezone": "UTC"}), service.reports.settings())
    found = DidWhatMCPServer(service)._call_tool("list_report_jobs", {"date_from": "2026-11-30", "date_to": "2026-11-30", "timezone": "UTC"})
    assert found["total"] == 1 and found["jobs"][0]["job_id"] == old["job_id"]
    ids, offset = [], 0
    while True:
        page = service.list_report_jobs(limit=17, offset=offset)
        ids.extend(j["job_id"] for j in page["jobs"])
        if not page["has_more"]:
            break
        offset = page["next_offset"]
    assert len(ids) == len(set(ids)) == 111


@pytest.mark.parametrize("text", ["[reports\n", 'sources = "ignored"', '[sources]\ndisabled = "pi"', '[server]\nport = "wrong"'])
def test_invalid_config_is_explicit_instead_of_using_defaults(tmp_path, text):
    (tmp_path / "config.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as failure:
        DidWhatConfig.load(data_dir=tmp_path)
    assert str(tmp_path / "config.toml") in str(failure.value)
    assert not (tmp_path / "didwhat.db").exists()


def test_exclusions_filter_the_preview_revision_and_snapshot_registry(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    core = service.get_session_detail(uid)["project_id"]
    preview = service.get_report_evidence(single_date="2026-12-08", timezone="UTC")
    report = service.generate_report(date="2026-12-08", timezone="UTC", excluded_project_ids=[core],
        expected_input_revision=preview["input_revision"], wait=True)
    assert [p["project_name"] for p in report["projects"]] == ["Edge"]
    assert all("Day one" not in json_text(call) for call in supplier.calls)
    weekly = service.generate_report(date_from="2026-12-08", date_to="2026-12-09", timezone="UTC",
        excluded_project_ids=[core], expected_input_revision=preview["input_revision"], wait=True)
    core_daily = service.generate_report(date="2026-12-08", timezone="UTC", project_ids=[core], wait=True)
    service.save_snapshot(core_daily["report_id"], core_daily["revision"])
    assert not service.get_report(weekly["report_id"])["stale"]


def test_exclusion_revision_checks_still_reject_changed_selected_work(tmp_path, monkeypatch):
    service, supplier, uid, _ = seeded(tmp_path, monkeypatch, two_projects=True)
    core = service.get_session_detail(uid)["project_id"]
    preview = service.get_report_evidence(single_date="2026-12-08", timezone="UTC")
    edge = next(p for p in preview["projects"] if p["project_name"] == "Edge")
    service.set_session_included(edge["sessions"][0]["uid"], False)
    with pytest.raises(ReportError) as failure:
        service.generate_report(date="2026-12-08", timezone="UTC", excluded_project_ids=[core],
            expected_input_revision=preview["input_revision"], wait=True)
    assert failure.value.code == "stale_input" and not supplier.calls


@pytest.mark.parametrize("failure", [ValueError("Unreadable current evidence"), sqlite3.OperationalError("Temporary current-evidence read failure")])
def test_saved_drafts_remain_available_when_current_evidence_cannot_be_verified(failure, tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    def check(_):
        raise failure
    monkeypatch.setattr(service.reports, "_check_fresh", check)
    saved = service.get_report(report["report_id"])
    assert saved["content_md"] == report["content_md"] and saved["stale"]
    assert saved["freshness_error"]["code"] == "freshness_unavailable"
    project = saved["projects"][0]
    edited = service.update_report(saved["report_id"], saved["revision"], {project["project_id"]: "Saved historical edit"})
    assert "Saved historical edit" in edited["content_md"] and edited["stale"]
    with pytest.raises(ReportError) as missing:
        service.get_report("missing")
    assert missing.value.code == "report_not_found"
    with service.store.batch() as conn:
        conn.execute("UPDATE reports SET payload_json='not json' WHERE report_id=?", (saved["report_id"],))
    with pytest.raises(json.JSONDecodeError):
        service.get_report(saved["report_id"])


def test_keyboard_interrupt_terminalizes_only_the_local_synchronous_job_and_allows_retry(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    def interrupt():
        raise KeyboardInterrupt()
    supplier.on_request = interrupt
    with pytest.raises(KeyboardInterrupt):
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    stopped = service.list_report_jobs()["jobs"][0]
    assert stopped["state"] == "cancelled" and stopped["error"]["code"] == "cancelled"
    with service.store.connection() as conn:
        assert conn.execute("SELECT count(*) FROM report_runtime_leases").fetchone()[0] == 0
    supplier.on_request = None
    assert service.retry_report_job(stopped["job_id"], wait=True)["projects"]


@pytest.mark.parametrize("base_url", ["http://localhost:8080/v1", "http://192.168.1.10:8000/v1", "http://[fd01::1]:8000/v1"])
def test_trusted_local_suppliers_can_use_http_without_an_unused_key_reference(base_url):
    settings = normalize_settings({"allow_outbound": True, "base_url": base_url, "api_key_env": "",
        "extraction_model": "deepseek", "writing_model": "deepseek"})
    require_provider(settings)


def test_documentation_ip_requires_https_and_an_api_key():
    with pytest.raises(ReportError, match="HTTPS"):
        normalize_settings({"allow_outbound": True, "base_url": "http://192.0.2.46:8000/v1", "api_key_env": "",
            "extraction_model": "deepseek", "writing_model": "deepseek"})
    settings = normalize_settings({"allow_outbound": True, "base_url": "https://192.0.2.46:8000/v1", "api_key_env": "",
        "extraction_model": "deepseek", "writing_model": "deepseek"})
    with pytest.raises(ReportError, match="API key"):
        require_provider(settings)


@pytest.mark.parametrize("protocol,endpoint,base", [("openai", "/chat/completions/", "https://supplier.example/v1"),
    ("anthropic", "/messages/", "https://supplier.example/v1")])
def test_completion_endpoints_normalize_and_wrong_protocols_are_explicit(protocol, endpoint, base):
    assert normalize_settings({"protocol": protocol, "base_url": base + endpoint})["base_url"] == base
    with pytest.raises(ReportError, match="does not match"):
        normalize_settings({"protocol": "anthropic" if protocol == "openai" else "openai", "base_url": base + endpoint})
    with pytest.raises(ReportError, match="HTTPS"):
        normalize_settings({"base_url": "http://supplier.example/v1"})


def test_report_history_and_rewrite_jobs_filter_before_paging(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", source="codex", search="cross-day", wait=True)
    repo = service.reports.repo
    with service.store.batch() as conn:
        conn.execute("UPDATE reports SET created_at_ms=1 WHERE report_id=?", (report["report_id"],))
        for index in range(110):
            payload = dict(report, request=dict(report["request"], source="pi", search=None))
            conn.execute("INSERT INTO reports VALUES(?,?,?,?,?,?,1,?,?)", (f"history-{index}", "daily",
                report["date_from"], report["date_to"], "UTC", json_text(payload), 100 + index, 100 + index))
    filtered = service.list_reports(date_from="2026-12-08", date_to="2026-12-08", timezone="UTC", source="codex", search="cross-day", limit=1)
    assert filtered["total"] == 1 and filtered["reports"][0]["report_id"] == report["report_id"]
    first = service.list_reports(limit=100)
    second = service.list_reports(limit=100, offset=first["next_offset"])
    ids = [r["report_id"] for r in first["reports"] + second["reports"]]
    assert len(ids) == len(set(ids)) == 111 and not second["has_more"]
    rewrite = repo.enqueue("rewrite", {"report_id": report["report_id"], "project_id": report["projects"][0]["project_id"],
        "expected_revision": report["revision"], "instruction": "Clearer"}, service.reports.settings())
    jobs = service.list_report_jobs(date_from="2026-12-08", date_to="2026-12-08", timezone="UTC", source="codex", search="cross-day")
    restored = next(j for j in jobs["jobs"] if j["job_id"] == rewrite["job_id"])
    assert restored["selection"]["date_from"] == report["date_from"] and restored["selection"]["source"] == "codex"
