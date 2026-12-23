from __future__ import annotations

import pytest

from didwhat.generation import GenerationPipeline
from didwhat.report_models import ReportError
from report_fixtures import seeded


class Writer:
    def complete(self, model, system, packet, **kwargs):
        return {"model": model, "usage": {}, "response_id": "fixture", "data": {"priority": 80,
            "items": [{"text": "完成解析器排查与验证。", "status": "completed",
                "fact_ids": [i for fact in packet["facts"] for i in fact["fact_ids"]]}]}}


def fact(id, status):
    return {"fact_id": id, "work": "解析器排查与验证", "status": status,
        "references": [{"kind": "session", "uid": "a" * 20, "quote": status, "timestamp_ms": 1000 if status == "in_progress" else 2000}]}


def test_final_item_state_is_not_the_union_of_superseded_work_stages(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    pipeline = GenerationPipeline(service, service.reports.repo, service.reports.settings(), lambda value: None, lambda settings: Writer())
    project = {"project_id": "a" * 32, "project_name": "Core"}
    request = {"date_from": "2026-12-08", "date_to": "2026-12-08", "report_type": "daily", "style": "balanced"}
    value = pipeline.write_project(project, [fact("started", "in_progress"), fact("finished", "completed")], request)
    assert value["items"][0]["status"] == "completed" and "【进行中】" not in value["content_md"]
    assert len(value["items"][0]["references"]) == 2


def test_writer_cannot_complete_only_unfinished_facts(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    pipeline = GenerationPipeline(service, service.reports.repo, service.reports.settings(), lambda value: None, lambda settings: Writer())
    project = {"project_id": "a" * 32, "project_name": "Core"}
    request = {"date_from": "2026-12-08", "date_to": "2026-12-08", "report_type": "daily", "style": "balanced"}
    with pytest.raises(ReportError) as failure:
        pipeline.write_project(project, [fact("started", "in_progress")], request)
    assert failure.value.code == "unsupported_report_completion"
