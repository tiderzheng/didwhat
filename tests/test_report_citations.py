from __future__ import annotations

import pytest

from didwhat.generation import GenerationPipeline
from didwhat.report_models import ReportError
from didwhat.report_text import terminal_text
from report_fixtures import seeded


class FixedModel:
    def __init__(self):
        self.packet = None

    def complete(self, model, system, packet, **kwargs):
        self.packet = packet
        return {"model": model, "usage": {}, "response_id": "fixture", "data": {"facts": [{
            "title": "验证解析器", "work": "Parser validation passed", "result": "验证通过", "difficulty": "",
            "modules": ["parser"], "status": "completed", "evidence": [{"evidence_id": "E1"}],
        }]}}


def packet(content, role="tool", is_error=False, event="tool_result"):
    return {"evidence": [{"evidence_id": "source:42", "uid": "a" * 20, "source_id": "source", "seq": 42,
        "role": role, "timestamp_ms": 1000, "scope": "period", "is_error": is_error,
        "tool_name": "pytest", "event": event, "can_support_completion": role != "user" and not is_error and event != "tool_call",
        "content": content, "content_offset": 123, "continues": False}]}


def test_model_selects_ids_while_backend_keeps_exact_ansi_unicode_source_offsets(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    model = FixedModel()
    pipeline = GenerationPipeline(service, service.reports.repo, service.reports.settings(), lambda value: None, lambda settings: model)
    original = '😀 prelude\x00\n' * 100 + '\x1b[32mParser validation passed\x1b[0m\n原文 "引号" 与 \\路径'
    value = packet(original)
    facts = pipeline.facts_from_packet(value, "fixture-key", {"source": {"tool": "codex", "raw_ref": "synthetic/log.jsonl"}})
    sent = model.packet["evidence"][0]
    assert sent["evidence_id"] == "E1" and sent["content"] == terminal_text(original)[0]
    assert "\x1b" not in sent["content"] and "😀" in sent["content"] and "\x00" in sent["content"]
    reference = facts[0]["references"][0]
    offset = reference["quote_offset"] - value["evidence"][0]["content_offset"]
    assert original[offset:offset + len(reference["raw_quote"])] == reference["raw_quote"]
    assert terminal_text(reference["raw_quote"])[0] == reference["quote"]
    assert "Parser validation passed" in reference["quote"]
    assert reference["evidence_id"] == "source:42" and reference["raw_ref"] == "synthetic/log.jsonl"
    assert reference["normalization"] == "terminal_ansi" and reference["quote_origin"] == "source_excerpt"


@pytest.mark.parametrize("role,is_error,event", [("user", False, ""), ("tool", True, "tool_result"), ("tool", False, "tool_call")])
def test_id_citation_does_not_weaken_completion_evidence(role, is_error, event, tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    model = FixedModel()
    pipeline = GenerationPipeline(service, service.reports.repo, service.reports.settings(), lambda value: None, lambda settings: model)
    with pytest.raises(ReportError) as failure:
        pipeline.facts_from_packet(packet("[assistant] Parser validation passed", role, is_error, event), "fixture-key", {"source": {"tool": "codex"}})
    assert failure.value.code == "unsupported_completion"


@pytest.mark.parametrize("timestamp", [None, 0])
def test_undated_citation_cannot_support_a_period_fact(timestamp, tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    model = FixedModel()
    pipeline = GenerationPipeline(service, service.reports.repo, service.reports.settings(), lambda value: None, lambda settings: model)
    value = packet("Parser validation passed")
    value["evidence"][0].update(timestamp_ms=timestamp, scope="undated_context", can_support_completion=False)
    with pytest.raises(ReportError) as failure:
        pipeline.facts_from_packet(value, "fixture-key", {"source": {"tool": "agy"}})
    assert failure.value.code == "undated_fact"
