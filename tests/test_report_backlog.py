from __future__ import annotations

import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from didwhat.api import create_app
from didwhat.cli import main as cli_main
from didwhat.config import DidWhatConfig
from didwhat.report_mcp import call_report_tool
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService


def make_backlog_service(tmp_path: Path) -> DidWhatService:
    config = DidWhatConfig(db_path=tmp_path / "didwhat.db")
    service = DidWhatService(config)
    service.configure_reports({
        "protocol": "openai",
        "allow_outbound": True,
        "base_url": "https://api.example.com/v1",
        "extraction_model": "glm-flash",
        "writing_model": "glm-flash",
        "credential_source": "environment",
        "api_key_env": "TEST_BACKLOG_API_KEY",
    })
    return service


class StubPlanProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def complete(self, model, system_prompt, payload, *, check=lambda: None):
        check()
        self.calls.append((model, system_prompt, payload))
        data = self.responses.pop(0)
        if callable(data):
            data = data(payload)
        return {"data": data, "model": model, "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200}}


def _seed_generated_report(service: DidWhatService) -> str:
    """Create a saved generated report directly in SQLite for fast backlog import tests."""
    from didwhat.report_models import json_text
    from didwhat.report_repository import now_ms

    report_id = "rep-monday-10"
    projects = [
        {
            "project_id": "proj-a",
            "project_name": "Acme Platform",
            "content_md": "1. 完成动态源采集代理池热重载改造。\n\n2. 排查并修复 PDF 附件签名失效问题。",
            "items": [
                {"text": "完成动态源采集代理池热重载改造。", "status": "completed", "references": []},
                {"text": "排查并修复 PDF 附件签名失效问题。", "status": "completed", "references": []},
            ],
            "edited": False,
        },
        {
            "project_id": "proj-b",
            "project_name": "DidWhat",
            "content_md": "1. 落地 DSH 风格多 API Provider 管理与快速切换。",
            "items": [
                {"text": "落地 DSH 风格多 API Provider 管理与快速切换。", "status": "completed", "references": []},
            ],
            "edited": False,
        },
    ]
    payload = {
        "report_id": report_id,
        "report_type": "daily",
        "date_from": "2026-12-07",
        "date_to": "2026-12-07",
        "timezone": "Asia/Shanghai",
        "style": "balanced",
        "title": "工作日报",
        "content_md": "# 工作日报",
        "projects": projects,
        "project_order": ["proj-a", "proj-b"],
        "warnings": [],
        "stale": {},
    }
    ts = now_ms()
    with service.store.batch() as conn:
        conn.execute(
            """INSERT INTO reports(
                report_id, report_type, date_from, date_to, timezone, payload_json,
                revision, created_at_ms, updated_at_ms
            ) VALUES (?,?,?,?,?,?,?,?,?)""",
            (report_id, "daily", "2026-12-07", "2026-12-07", "Asia/Shanghai",
             json_text(payload), 1, ts, ts),
        )
    return report_id


def test_backlog_import_idempotent_compose_mark_and_delete(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_BACKLOG_API_KEY", "sk-test-backlog")
    service = make_backlog_service(tmp_path)
    report_id = _seed_generated_report(service)

    first = service.import_report_to_backlog(report_id)
    assert first["added_count"] == 3
    assert first["skipped_duplicates"] == 0

    second = service.import_report_to_backlog(report_id)
    assert second["added_count"] == 0
    assert second["skipped_duplicates"] == 3

    manual = service.create_backlog_item(project_name="Acme Platform", text="补充夜间重试监控告警配置。", work_status="in_progress")
    listed = service.list_backlog_items(reported=False)
    assert listed["counts"] == {"total": 4, "pending": 4, "reported": 0}
    assert set(listed["projects"]) == {"Acme Platform", "DidWhat"}

    # Compose Tuesday daily report with 2 items and mark them reported
    picked = [first["items"][0]["item_id"], manual["item_id"]]
    composed = service.compose_backlog_markdown(picked, report_date="2026-12-08", mark_reported=True)
    assert "# 工作日报 · 2026-12-08" in composed["content_md"]
    assert "Acme Platform" in composed["content_md"]
    assert "【进行中】补充夜间重试监控告警配置。" in composed["content_md"]
    assert composed["marked_reported"] == 2

    # Pending should now have 2, reported should have 2
    after = service.list_backlog_items()
    assert after["counts"] == {"total": 4, "pending": 2, "reported": 2}

    # Unmark one, delete one
    service.batch_update_backlog([picked[0]], reported=False)
    assert service.list_backlog_items()["counts"] == {"total": 4, "pending": 3, "reported": 1}

    deleted = service.delete_backlog_items([picked[1]])
    assert deleted["deleted_count"] == 1
    assert service.list_backlog_items()["counts"]["total"] == 3


def test_ai_scientific_spread_planner_validation_retry_and_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_BACKLOG_API_KEY", "sk-test-backlog")
    service = make_backlog_service(tmp_path)
    i1 = service.create_backlog_item(project_name="Acme Platform", text="调研采集链路超时根因。")
    i2 = service.create_backlog_item(project_name="Acme Platform", text="实现动态代理池热重载与健康检查。")
    i3 = service.create_backlog_item(project_name="Acme Platform", text="完成生产压测验证与上线收尾。")
    i4 = service.create_backlog_item(project_name="DidWhat", text="新增日报素材库与 AI 科学均摊功能。")

    # First AI response misses i4 (should trigger automatic 1-shot validation repair retry!)
    def first_bad_response(payload):
        return {
            "daily_plan": [
                {"date": "2026-12-08", "focus": "排查根因", "assignments": [{"item_id": i1["item_id"], "reason": "前置调研"}]},
                {"date": "2026-12-09", "focus": "核心改造", "assignments": [{"item_id": i2["item_id"], "reason": "核心开发"}]},
                {"date": "2026-12-10", "focus": "验证收口", "assignments": [{"item_id": i3["item_id"], "reason": "上线验证"}]},
            ],
            "weekly_recommendation": {
                "headline": "双线交付",
                "strategy_summary": "突出采集链路治理。",
                "themes": [],
                "highlights": [],
                "risks_and_next": [],
            },
        }

    def fixed_response(payload):
        return {
            "daily_plan": [
                {"date": "2026-12-08", "focus": "根因排查与方案设计", "assignments": [
                    {"item_id": i1["item_id"], "reason": "先排查根因，符合研发先后顺序"},
                ]},
                {"date": "2026-12-09", "focus": "双线核心能力开发", "assignments": [
                    {"item_id": i2["item_id"], "reason": "紧接昨日排查结论实施代理池改造"},
                    {"item_id": i4["item_id"], "reason": "均衡当日工作量并推进工具链建设"},
                ]},
                {"date": "2026-12-10", "focus": "压测验证与发布收口", "assignments": [
                    {"item_id": i3["item_id"], "reason": "改造完成后执行压测验证闭环"},
                ]},
            ],
            "weekly_recommendation": {
                "headline": "完成采集链路高可用治理与汇报工具链升级",
                "strategy_summary": "周报建议按两条主线归并，前置呈现代理池改造的复杂度与闭环验证成果。",
                "themes": [{
                    "title": "Acme Platform采集链路稳定性闭环",
                    "project_names": ["Acme Platform"],
                    "item_ids": [i1["item_id"], i2["item_id"], i3["item_id"]],
                    "angle": "串联排查—改造—压测三步，清晰体现工作量与高并发治理难度",
                }],
                "highlights": ["实现热重载代理池并通过生产压测验证"],
                "risks_and_next": ["下周持续观察代理池切换抖动并补齐告警"],
            },
        }

    stub = StubPlanProvider([first_bad_response, fixed_response])
    service.reports.provider_factory = lambda _cfg: stub

    plan = service.plan_backlog_spread(
        target_dates=["2026-12-08", "2026-12-09", "2026-12-10"],
        style="balanced",
        instruction="先调研再开发再验收",
        apply=False,
    )
    assert len(stub.calls) == 2  # automatic validation repair triggered once!
    assert "遗漏未分配" in stub.calls[1][1]
    assert len(plan["daily_plan"]) == 3
    assert "# 工作日报 · 2026-12-09" in plan["daily_plan"][1]["content_md"]
    assert plan["weekly_recommendation"]["headline"] == "完成采集链路高可用治理与汇报工具链升级"
    assert plan["applied"] is False

    # Model usage should also be recorded with stage='plan'
    with service.store.connection() as conn:
        usage_rows = conn.execute("SELECT stage, failed FROM report_model_usage").fetchall()
    assert any(r["stage"] == "plan" for r in usage_rows)

    # Apply the plan to backlog items
    applied = service.apply_backlog_plan(plan["plan_id"])
    assert applied["applied_items"] == 4
    items_by_id = {x["item_id"]: x for x in service.list_backlog_items()["items"]}
    assert items_by_id[i1["item_id"]]["planned_date"] == "2026-12-08"
    assert items_by_id[i2["item_id"]]["planned_date"] == "2026-12-09"
    assert items_by_id[i4["item_id"]]["planned_date"] == "2026-12-09"
    assert items_by_id[i3["item_id"]]["planned_date"] == "2026-12-10"
    assert "代理池" in (items_by_id[i2["item_id"]]["plan_rationale"] or "")


def test_backlog_rest_api_mcp_and_cli(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("TEST_BACKLOG_API_KEY", "sk-test-backlog")
    service = make_backlog_service(tmp_path)
    client = TestClient(create_app(service), base_url="http://127.0.0.1:3890")

    # REST API CRUD + compose
    created = client.post("/api/report-backlog", json={"project_name": "ProjX", "text": "完成接口联调与回归测试。"})
    assert created.status_code == 200
    iid = created.json()["item_id"]

    listed = client.get("/api/report-backlog?reported=false")
    assert listed.status_code == 200
    assert listed.json()["counts"]["pending"] == 1

    patched = client.patch(f"/api/report-backlog/{iid}", json={"reported": True, "reported_date": "2026-12-09"})
    assert patched.status_code == 200
    assert patched.json()["reported"] is True
    assert patched.json()["reported_date"] == "2026-12-09"

    # MCP tools
    mcp_payload = call_report_tool(service, "list_backlog_items", {"reported": True})
    assert mcp_payload["counts"]["reported"] == 1

    # CLI backlog commands
    db_path = str(service.config.db_path)
    assert cli_main(["--db", db_path, "backlog", "add", "--project", "ProjY", "--text", "优化构建脚本。", "--json"]) == 0
    cli_added = json.loads(capsys.readouterr().out)
    assert cli_added["project_name"] == "ProjY"

    assert cli_main(["--db", db_path, "backlog", "list", "--status", "pending", "--json"]) == 0
    cli_list = json.loads(capsys.readouterr().out)
    assert cli_list["counts"]["pending"] == 1

    assert cli_main(["--db", db_path, "backlog", "delete", cli_added["item_id"], "--json"]) == 0
    cli_del = json.loads(capsys.readouterr().out)
    assert cli_del["deleted_count"] == 1
