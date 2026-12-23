from __future__ import annotations

import pytest

from didwhat.generation import GenerationPipeline
from didwhat.report_models import ReportError
from report_fixtures import seeded


class StateModel:
    def __init__(self, status):
        self.status = status
        self.force_completed = False
        self.writing_packets = []

    def complete(self, model, system, packet, **kwargs):
        kwargs.get("check", lambda: None)()
        if "evidence" in packet:
            event = next(e for e in packet["evidence"] if e["role"] == "assistant" and e["scope"] == "period")
            data = {"facts": [{"title": "解析器工作", "work": event["content"][:1000], "result": "", "difficulty": "", "modules": [],
                "status": self.status, "evidence": [{"evidence_id": event["evidence_id"]}]}]}
        else:
            self.writing_packets.append(packet)
            data = {"priority": 80, "items": [{"text": "完成解析器工作。" if self.force_completed else row["work"][:480],
                "status": "completed" if self.force_completed else row["status"], "fact_ids": row["fact_ids"]}
                for row in packet["facts"][:5]]}
        return {"model": model, "usage": {}, "response_id": "state-model", "data": data}


def confirmed_day(tmp_path, monkeypatch, status):
    service, _, _, value = seeded(tmp_path, monkeypatch)
    value.messages[1].content = "解析器工作记录：" + status
    service.store.upsert_session(value, "core", "Core", None)
    model = StateModel(status)
    service.reports.provider_factory = lambda settings: model
    daily = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    snapshot = service.save_snapshot(daily["report_id"], daily["revision"])["snapshots"][0]
    return service, model, daily, snapshot


@pytest.mark.parametrize("status", ["completed", "in_progress", "blocked", "planned"])
def test_weekly_reuse_retains_each_confirmed_item_status(tmp_path, monkeypatch, status):
    service, model, _, snapshot = confirmed_day(tmp_path, monkeypatch, status)
    weekly = service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
    project = weekly["projects"][0]
    assert weekly["generation"]["snapshot_hits"] == 1 and not weekly["stale"]
    assert project["facts"][0]["status"] == status and project["items"][0]["status"] == status
    assert model.writing_packets[-1]["facts"][0]["status"] == status
    ref = project["items"][0]["references"][0]
    assert ref["snapshot_id"] == snapshot["snapshot_id"] and ref["snapshot_revision"] == snapshot["revision"]
    assert ref["quote"] == snapshot["items"][0]["text"] and ref["snapshot_item"] == 0
    for label in ("【进行中】", "【阻塞】", "【计划】"):
        assert project["content_md"].count(label) <= 1


@pytest.mark.parametrize("status", ["in_progress", "blocked", "planned"])
def test_confirmation_does_not_allow_writer_to_complete_unfinished_snapshot(tmp_path, monkeypatch, status):
    service, model, _, _ = confirmed_day(tmp_path, monkeypatch, status)
    model.force_completed = True
    with pytest.raises(ReportError) as failure:
        service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
    assert failure.value.code == "unsupported_report_completion"
    assert len(service.list_reports()["reports"]) == 1


def test_edited_confirmed_markdown_is_preserved_as_user_reported_material(tmp_path, monkeypatch):
    service, model, daily, _ = confirmed_day(tmp_path, monkeypatch, "completed")
    project_id = daily["projects"][0]["project_id"]
    text = "用户确认的措辞：完成接口调优；明日进行线下验证。"
    edited = service.update_report(daily["report_id"], daily["revision"], {project_id: text})
    saved = service.save_snapshot(edited["report_id"], edited["revision"])["snapshots"][0]
    weekly = service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
    assert text in weekly["content_md"]
    manual = next(f for f in weekly["projects"][0]["facts"] if f["fact_id"].endswith(":edit"))
    assert manual["status"] == "user_reported" and manual["references"][0]["quote"] == text
    assert manual["references"][0]["snapshot_revision"] == saved["revision"]


def test_edited_snapshot_does_not_reintroduce_removed_machine_items(tmp_path, monkeypatch):
    service, model, daily, _ = confirmed_day(tmp_path, monkeypatch, "completed")
    text = "本次仅保留线下沟通计划。"
    project_id = daily["projects"][0]["project_id"]
    edited = service.update_report(daily["report_id"], daily["revision"], {project_id: text})
    service.save_snapshot(edited["report_id"], edited["revision"])
    weekly = service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
    assert [f["work"] for f in model.writing_packets[-1]["facts"]] == [text]
    assert "解析器工作记录" not in weekly["content_md"]
    assert weekly["projects"][0]["facts"][0]["status"] == "user_reported"


def test_edited_plan_cannot_borrow_completion_from_a_removed_old_item(tmp_path, monkeypatch):
    service, model, daily, _ = confirmed_day(tmp_path, monkeypatch, "completed")
    edited = service.update_report(daily["report_id"], daily["revision"], {daily["projects"][0]["project_id"]: "明日开始新的部署计划。"})
    service.save_snapshot(edited["report_id"], edited["revision"])
    model.force_completed = True
    with pytest.raises(ReportError) as failure:
        service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
    assert failure.value.code == "unsupported_report_completion"


@pytest.mark.parametrize("status", ["reviewed", "user_reported"])
def test_reviewed_or_manual_text_is_not_a_structured_completion_proof(tmp_path, monkeypatch, status):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    model = StateModel("completed")
    model.force_completed = True
    pipeline = GenerationPipeline(service, service.reports.repo, service.reports.settings(), lambda value: None, lambda settings: model)
    with pytest.raises(ReportError) as failure:
        pipeline.write_project({"project_id": "a" * 32, "project_name": "Core"},
            [{"fact_id": "manual", "work": "明日开始解析器排查。", "status": status, "references": [{"kind": "manual", "quote": "明日开始"}]}],
            {"date_from": "2026-12-08", "date_to": "2026-12-08", "report_type": "daily", "style": "balanced"})
    assert failure.value.code == "unsupported_report_completion"


def test_legacy_weekly_rewrite_restores_snapshot_item_states(tmp_path, monkeypatch):
    service, model, _, snapshot = confirmed_day(tmp_path, monkeypatch, "completed")
    weekly = service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
    project = weekly["projects"][0]
    prefix = f"snapshot:{snapshot['snapshot_id']}:{snapshot['revision']}"
    reference = {"kind": "snapshot", "snapshot_id": snapshot["snapshot_id"], "snapshot_revision": snapshot["revision"],
        "quote": snapshot["content_md"], "source_uids": snapshot["source_uids"], "date": snapshot["date_from"]}
    project["facts"] = [{"fact_id": prefix, "work": snapshot["content_md"], "status": "reviewed", "references": [reference]}]
    project["items"][0]["fact_ids"] = [prefix]
    weekly["generation"]["writing_prompt"] = "projects-v4"
    legacy = service.reports.repo.update_report(weekly, weekly["revision"])
    model.force_completed = True
    rewritten = service.rewrite_report(legacy["report_id"], project["project_id"], legacy["revision"], wait=True)
    assert rewritten["projects"][0]["facts"][0]["status"] == "completed"
    assert rewritten["projects"][0]["facts"][0]["fact_id"] == prefix + ":item:0"
    assert rewritten["projects"][0]["items"][0]["status"] == "completed"


@pytest.mark.parametrize("length", [481, 2000, 2001])
def test_writer_unicode_limit_does_not_truncate_or_save_a_partial_weekly(tmp_path, monkeypatch, length):
    service, model, daily, _ = confirmed_day(tmp_path, monkeypatch, "completed")
    complete = model.complete

    def oversized(*args, **kwargs):
        result = complete(*args, **kwargs)
        result["data"]["items"][0]["text"] = "😀" * length
        return result

    monkeypatch.setattr(model, "complete", oversized)
    if length <= 2000:
        report = service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
        assert report["projects"][0]["items"][0]["text"] == "😀" * length
    else:
        with pytest.raises(ReportError) as failure:
            service.generate_report(date_from="2026-12-07", date_to="2026-12-08", timezone="UTC", wait=True)
        assert failure.value.code == "model_schema"
        assert len(service.list_reports()["reports"]) == 1
        assert service.get_report(daily["report_id"])["content_md"] == daily["content_md"]

