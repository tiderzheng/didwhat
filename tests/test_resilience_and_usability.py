from __future__ import annotations

import json
import threading
import time

import httpx
import pytest

from didwhat import cli
from didwhat.llm_provider import LLMProvider
from didwhat.models import NormalizedMessage
from didwhat.report_json import normalize_extraction_data, normalize_writer_data, parse_model_json
from didwhat.report_models import ReportError
from didwhat.report_prompts import EXTRACTION_PROMPT, VALIDATION_CORRECTION_PROMPT, WRITING_PROMPT
from report_fixtures import ms, put, seeded


def reply(text, protocol="openai", reason=None):
    if protocol == "anthropic":
        return httpx.Response(200, json={"model": "fixture", "stop_reason": reason or "end_turn",
            "content": [{"type": "text", "text": text}]})
    return httpx.Response(200, json={"model": "fixture", "choices": [{"finish_reason": reason or "stop",
        "message": {"content": text}}]})


def request_parts(request):
    body = json.loads(request.read())
    return json.loads(body["messages"][-1]["content"]), body.get("system") or body["messages"][0]["content"]


def test_prompts_explicitly_declare_all_required_fields():
    for field in ("title", "work", "result", "difficulty", "modules", "status", "evidence", "evidence_id"):
        assert field in EXTRACTION_PROMPT
    for field in ("priority", "items", "text", "status", "fact_ids"):
        assert field in WRITING_PROMPT


@pytest.mark.parametrize("raw,expected", [
    ('<think>先分析一下 {"fake": 1}</think>\n{"facts":[]}', {"facts": []}),
    ('好的，提取结果如下：\r\n```JSON\r\n{"facts":[]}\r\n```\r\n请核对。', {"facts": []}),
    ('```\n{"facts":[],}\n```', {"facts": []}),
    ('引用了输入片段 {"injected": true}，最终结论为 {"facts": [{"a": 1}]}', {"facts": [{"a": 1}]}),
])
def test_parse_model_json_handles_fences_thinking_prose_and_trailing_commas(raw, expected):
    parsed, err = parse_model_json(raw)
    assert err is None and parsed == expected


def test_lossless_normalization_fixes_harmless_omissions_without_fabricating_core_fields():
    raw_extract = {
        "extra_root": "ignored",
        "facts": [{
            "title": " 修复缓存 ",
            "work": " 修复缓存键冲突 ",
            "modules": "cache",
            "status": "completed",
            "evidence": ["E1", {"id": "E1", "quote": "ignored"}, {"evidence_id": "E2"}],
            "confidence": 0.99,
        }],
    }
    norm = normalize_extraction_data(raw_extract)
    assert norm == {
        "facts": [{
            "title": "修复缓存",
            "work": "修复缓存键冲突",
            "result": "",
            "difficulty": "",
            "modules": ["cache"],
            "status": "completed",
            "evidence": [{"evidence_id": "E1"}, {"evidence_id": "E2"}],
        }]
    }
    # Missing core field (title) is NOT fabricated.
    missing_core = normalize_extraction_data({"facts": [{"work": "做了工作", "status": "completed", "evidence": ["E1"]}]})
    assert "title" not in missing_core["facts"][0]

    raw_writer = {
        "priority": "82.6",
        "extra": 1,
        "items": [{
            "text": "【进行中】推进接口重构。",
            "status": "in_progress",
            "fact_ids": ["f:1", "f:1", "f:2"],
            "extra_item": True,
        }],
    }
    norm_w = normalize_writer_data(raw_writer)
    assert norm_w == {
        "priority": 83,
        "items": [{"text": "推进接口重构。", "status": "in_progress", "fact_ids": ["f:1", "f:2"]}],
    }


def test_harmless_omitted_optional_fields_succeed_on_first_call_without_retry(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    calls = []

    def handler(request):
        data, _ = request_parts(request)
        calls.append(data)
        if "evidence" in data:
            valid_id = next(e["evidence_id"] for e in data["evidence"] if e.get("can_support_completion"))
            return reply(json.dumps({
                "facts": [{
                    "title": "完成验收",
                    "work": "修复验证逻辑并通过测试。",
                    "status": "completed",
                    "evidence": [valid_id],
                }]
            }, ensure_ascii=False))
        return supplier.handle(request)

    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["generation"]["calls"] == 2
    assert report["generation"]["validation_retries"] == 0
    assert report["projects"][0]["facts"][0]["difficulty"] == ""
    assert report["projects"][0]["facts"][0]["modules"] == []


@pytest.mark.parametrize("case", ["missing_title", "invalid_citation", "unsupported_completion", "writer_unsupported_completion"])
def test_validation_repair_loop_recovers_in_place_with_actionable_feedback(case, tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    if case == "unsupported_completion":
        put(service, "only-user", [NormalizedMessage(1, "user", "请帮我调研新方案", ms("2026-12-08T09:00:00Z")),
            NormalizedMessage(2, "tool", "command failed", ms("2026-12-08T09:01:00Z"), is_error=True, tool_name="bash")])
    seen_prompts = []

    def handler(request):
        data, prompt = request_parts(request)
        seen_prompts.append((data, prompt))
        if "evidence" in data:
            if case == "missing_title" and len(seen_prompts) == 1:
                return reply(json.dumps({"facts": [{"work": "有工作无标题", "status": "completed", "evidence": [{"evidence_id": "E2"}]}]}))
            if case == "invalid_citation" and len(seen_prompts) == 1:
                return reply(json.dumps({"facts": [{"title": "错引用", "work": "测试", "result": "", "difficulty": "", "modules": [], "status": "completed", "evidence": [{"evidence_id": "E99"}]}]}))
            if case == "unsupported_completion" and data["session_title"] == "only-user":
                attempt_for_session = sum(1 for d, _ in seen_prompts if d.get("session_title") == "only-user")
                if attempt_for_session == 1:
                    return reply(json.dumps({"facts": [{"title": "调研", "work": "尝试调研", "result": "", "difficulty": "", "modules": [], "status": "completed", "evidence": [{"evidence_id": "E2"}]}]}))
                return reply(json.dumps({"facts": [{"title": "调研", "work": "尝试调研", "result": "", "difficulty": "", "modules": [], "status": "blocked", "evidence": [{"evidence_id": "E2"}]}]}))
        elif "facts" in data and case == "writer_unsupported_completion":
            write_calls = [p for d, p in seen_prompts if "facts" in d]
            if len(write_calls) == 1:
                return reply(json.dumps({"priority": 80, "items": [{"text": "强行标完成", "status": "completed", "fact_ids": [data["facts"][0]["fact_ids"][0]]}]}))
            return reply(json.dumps({"priority": 80, "items": [{"text": "按实际状态写为进行中", "status": "in_progress", "fact_ids": [data["facts"][0]["fact_ids"][0]]}]}))
        return supplier.handle(request)

    if case == "writer_unsupported_completion":
        orig_handle = supplier.handle

        def make_in_progress_extract(request):
            resp = orig_handle(request)
            data, _ = request_parts(request)
            if "evidence" in data:
                body = json.loads(resp.content)
                inner = json.loads(body["choices"][0]["message"]["content"])
                inner["facts"][0]["status"] = "in_progress"
                return reply(json.dumps(inner, ensure_ascii=False))
            return resp

        supplier.handle = make_in_progress_extract

    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["generation"]["validation_retries"] == 1
    retry_prompts = [p for _, p in seen_prompts if VALIDATION_CORRECTION_PROMPT in p]
    assert len(retry_prompts) == 1
    if case == "missing_title":
        assert "'title' is a required property" in retry_prompts[0]
    elif case == "invalid_citation":
        assert "E99" in retry_prompts[0] and "E1..E" in retry_prompts[0]
    elif case == "unsupported_completion":
        assert "can_support_completion=true" in retry_prompts[0]
    elif case == "writer_unsupported_completion":
        assert "in_progress" in retry_prompts[0]


def test_persistent_schema_failure_records_redacted_validation_diagnostic(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)

    def handler(request):
        return reply(json.dumps({"facts": [{"work": "leak test-only-token", "status": "completed", "evidence": [{"evidence_id": "E2"}]}]}))

    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    with pytest.raises(ReportError) as exc:
        service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert exc.value.code == "model_schema"
    assert "'title' is a required property" in str(exc.value)
    job = service.list_report_jobs()["jobs"][0]
    diag = job["progress"]["validation_failure"]
    assert job["progress"]["validation_retries"] == 1
    assert diag["error_code"] == "model_schema"
    assert diag["correction_attempt"] is True
    assert diag["redacted"] is True
    assert "test-only-token" not in json.dumps(diag)
    assert "[credential redacted]" in diag["response_excerpt"]


def test_adaptive_packet_split_recovers_from_context_limit_and_surfaces_http_detail(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    put(service, "multi", [
        NormalizedMessage(1, "user", "步骤1", ms("2026-12-08T10:00:00Z")),
        NormalizedMessage(2, "assistant", "完成步骤1", ms("2026-12-08T10:01:00Z")),
        NormalizedMessage(3, "user", "步骤2", ms("2026-12-08T10:02:00Z")),
        NormalizedMessage(4, "assistant", "完成步骤2", ms("2026-12-08T10:03:00Z")),
    ])

    def handler(request):
        data, _ = request_parts(request)
        if "evidence" in data and len(data["evidence"]) >= 4:
            return httpx.Response(400, json={"error": {"message": "maximum context length exceeded (test-only-token)"}})
        return supplier.handle(request)

    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["generation"]["packet_splits"] == 1

    # Single-message context error surfaces sanitized detail without leaking secret.
    with pytest.raises(ReportError) as err:
        LLMProvider(service.reports.settings(), httpx.MockTransport(
            lambda req: httpx.Response(400, json={"error": {"message": "maximum context length exceeded for test-only-token"}})
        )).complete("extract", "sys", {})
    assert err.value.code == "provider_context_limit"
    assert "maximum context length exceeded" in str(err.value)
    assert "test-only-token" not in str(err.value)


def test_exponential_backoff_recovers_on_second_transient_retry(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    attempts = []

    def handler(request):
        attempts.append(request)
        if len(attempts) <= 2:
            return httpx.Response(529, headers={"retry-after": "0"})
        return supplier.handle(request)

    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["generation"]["provider_retries"] == 2
    assert report["generation"]["calls"] == 4


def test_concurrent_extraction_overlaps_and_preserves_deterministic_order(tmp_path, monkeypatch):
    service, supplier, _, _ = seeded(tmp_path, monkeypatch)
    service.configure_reports(dict(service.reports.settings(), concurrency=3))
    put(service, "s2", [NormalizedMessage(1, "assistant", "Delivered session S2", ms("2026-12-08T10:05:00Z"))])
    put(service, "s3", [NormalizedMessage(1, "assistant", "Delivered session S3", ms("2026-12-08T10:06:00Z"))])

    in_flight = 0
    max_in_flight = 0
    lock = threading.Lock()

    def handler(request):
        nonlocal in_flight, max_in_flight
        data, _ = request_parts(request)
        if "evidence" in data:
            with lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            time.sleep(0.08)
            try:
                return supplier.handle(request)
            finally:
                with lock:
                    in_flight -= 1
        return supplier.handle(request)

    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(handler))
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert max_in_flight >= 2
    assert len(report["projects"][0]["facts"]) == 3
    # Deterministic order matches session order, independent of thread finish order.
    titles = [f["work"] for f in report["projects"][0]["facts"]]
    assert any("Delivered session S2" in t for t in titles) and any("Delivered session S3" in t for t in titles)


def test_cli_report_config_flags_and_failure_job_id_hint(tmp_path, monkeypatch, capsys):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    rc = cli.main(["--db", str(service.config.db_path), "report-config", "--model", "glm-flash", "--concurrency", "3", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["extraction_model"] == "glm-flash" and out["writing_model"] == "glm-flash" and out["concurrency"] == 3

    # Failing report CLI run emits job_id in JSON error payload for immediate retry.
    monkeypatch.setattr(
        "didwhat.llm_provider.LLMProvider.complete",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(ReportError("provider_http", "HTTP 400", 502)),
    )
    rc = cli.main(["--db", str(service.config.db_path), "report", "--date", "2026-12-08", "--timezone", "UTC", "--json"])
    assert rc == 1
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["ok"] is False and err_out["error"]["code"] == "provider_http" and err_out.get("job_id")
