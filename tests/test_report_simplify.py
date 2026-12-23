from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from didwhat import cli
from didwhat.api import create_app
from didwhat.llm_provider import LLMProvider
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from report_fixtures import ms, seeded

CORE_DETAIL = (
    "1. 定位解析器在 v2.4.1 下的并发崩溃：复现 320ms 超时窗口，对照 3 个版本的堆栈与锁竞争记录，"
    "修复根因后将重试队列改为单写者模型，完成 12 组回归验证并覆盖 4 个核心模块。\n\n"
    "2. 【阻塞】等待上游签名服务升级：当前重试 3 次仍返回验签失败，已整理 2 个可复现步骤、失败抓包与对照日志，"
    "通知 2 位负责人并约定升级窗口后继续联调。\n\n"
    "3. 重构导入链路并补齐健壮性：拆分 5 个处理阶段，补充 6 个边界用例和 8 个异常恢复用例，"
    "通过全部校验并输出 18 页迁移说明，覆盖 3 个历史格式。"
)
EDGE_DETAIL = (
    "1. 完成跨源会话归并校验：比对 24 组样本并修复 3 处时间边界问题，补充 9 个回归用例，"
    "覆盖 2 种目录结构与 3 种编码格式，并回归历史导入流程。\n\n"
    "2. 优化增量同步性能：将批处理窗口调整为 5 批并减少 40% 的重复扫描，通过 2 组压测并输出性能对比记录，"
    "补充 3 条运维告警说明。\n\n"
    "3. 整理发布说明并完成 6 项检查清单，补充 4 个常见问题、3 个排障步骤与完整回滚方案。\n\n"
    "4. 【进行中】试点迁移方案评审，还有 2 个团队待确认，预计本周内收集完毕并更新实施计划。"
)
CANDIDATES = {
    "Core": {
        1: "完成解析器并发崩溃修复（v2.4.1，320ms 超时根因）与导入链路重构，覆盖核心模块、回归验证、边界与异常用例并输出迁移说明；【阻塞】上游签名服务升级等待中，已整理复现步骤并通知负责人。",
        2: "完成解析器并发崩溃修复与导入链路重构，覆盖回归验证、边界用例和迁移说明；【阻塞】上游签名服务待升级，已整理复现步骤。",
        3: "修复解析器并发崩溃并完成导入链路重构与回归验证；【阻塞】上游签名服务待升级。",
        4: "修复并发崩溃与导入重构；【阻塞】签名待升级。",
    },
    "Edge": {
        1: "完成跨源会话归并校验（24 组样本）与增量同步性能优化（减少 40% 重复扫描），补充回归用例、压测记录、发布说明与回滚方案；【进行中】试点迁移方案评审待确认。",
        2: "完成跨源归并校验与同步性能优化，补齐回归用例和发布说明；【进行中】迁移方案评审待确认。",
        3: "完成归并校验与同步优化并补齐回归验证；【进行中】迁移方案评审待确认。",
        4: "【进行中】迁移待确认，同步已优化。",
    },
}


class SimplifyMock:
    def __init__(self):
        self.calls = []
        self.responder = None

    def default_result(self, data):
        return {"text": CANDIDATES[data["project_name"]][data["simplify_level"]]}

    def handle(self, request):
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        if "simplify_level" in data:
            self.calls.append(data)
            result = self.responder(data) if self.responder else self.default_result(data)
        else:
            result = {"ok": True}
        text = json.dumps(result, ensure_ascii=False)
        return httpx.Response(200, json={"id": "simplify-response", "model": body["model"],
            "choices": [{"finish_reason": "stop", "message": {"content": text}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 10}})


def use_mock(service, mock):
    service.reports.provider_factory = lambda settings: LLMProvider(settings, httpx.MockTransport(mock.handle))


def detailed_report(tmp_path, monkeypatch, two_projects=True):
    service, _, _, _ = seeded(tmp_path, monkeypatch, two_projects=two_projects)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    assert report["simplifications"] == {"levels": []}
    projects = {p["project_name"]: p for p in report["projects"]}
    contents = {projects["Core"]["project_id"]: CORE_DETAIL}
    if two_projects:
        contents[projects["Edge"]["project_id"]] = EDGE_DETAIL
    updated = service.update_report(report["report_id"], report["revision"], contents)
    mock = SimplifyMock()
    use_mock(service, mock)
    return service, mock, updated


def test_simplify_builds_four_tiers_from_original_and_keeps_original(tmp_path, monkeypatch):
    service, mock, updated = detailed_report(tmp_path, monkeypatch)
    report_id, revision, original = updated["report_id"], updated["revision"], updated["content_md"]
    result = updated
    for level in range(1, 5):
        result = service.simplify_report(report_id, revision, level, wait=True)
        assert result["revision"] == revision and result["content_md"] == original
        assert [item["level"] for item in result["simplifications"]["levels"]] == list(range(1, level + 1))
    assert len(mock.calls) == 8
    for call in mock.calls:
        expected = CORE_DETAIL if call["project_name"] == "Core" else EDGE_DETAIL
        assert call["original_content"] == expected
        assert call["max_chars"] > 0 and call["simplify_level"] in (1, 2, 3, 4)
    levels = result["simplifications"]["levels"]
    chars = [item["chars"] for item in levels]
    assert chars == sorted(chars, reverse=True) and len(set(chars)) == 4
    assert [item["name"] for item in levels] == ["精简", "要点", "极简", "一句话"]
    assert [item["terminal"] for item in levels] == [False, False, False, True]
    for item in levels:
        assert "Core" in item["content_md"] and "Edge" in item["content_md"]
        assert "【阻塞】" in item["content_md"] and "【进行中】" in item["content_md"]
        if item["level"] >= 2:
            assert "（详细版共 3 项工作）" in item["content_md"]
            assert "（详细版共 4 项工作）" in item["content_md"]
    stale_view = service.get_report(report_id)
    assert stale_view["revision"] == revision and stale_view["content_md"] == original


def test_simplify_caches_per_project_and_invalidates_only_edited_text(tmp_path, monkeypatch):
    service, mock, updated = detailed_report(tmp_path, monkeypatch)
    report_id, revision = updated["report_id"], updated["revision"]
    for level in range(1, 5):
        service.simplify_report(report_id, revision, level, wait=True)
    assert len(mock.calls) == 8
    cached = service.simplify_report(report_id, revision, 4, wait=True)
    assert len(mock.calls) == 8 and len(cached["simplifications"]["levels"]) == 4
    # Reordering projects does not change any project digest: every tier stays reusable.
    core, edge = updated["projects"]
    reordered = service.update_report(report_id, revision, None, [edge["project_id"], core["project_id"]])
    assert len(reordered["simplifications"]["levels"]) == 4 and len(mock.calls) == 8
    assert reordered["simplifications"]["levels"][0]["content_md"].index("Edge") < reordered["simplifications"]["levels"][0]["content_md"].index("Core")
    # Editing one project only hides/recomputes that project's tiers.
    edited_edge = EDGE_DETAIL.replace("完成跨源会话归并校验", "完成跨源会话归并与增量校验")
    edited = service.update_report(report_id, reordered["revision"], {edge["project_id"]: edited_edge})
    assert edited["simplifications"] == {"levels": []}
    result = service.simplify_report(report_id, edited["revision"], 1, wait=True)
    assert len(mock.calls) == 9
    assert mock.calls[-1]["project_name"] == "Edge" and mock.calls[-1]["original_content"] == edited_edge
    assert [item["level"] for item in result["simplifications"]["levels"]] == [1]
    assert "〔" not in result["content_md"] and result["content_md"] == edited["content_md"]


def test_simplify_validation_correction_retries_and_rejects_bad_outputs(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    project = report["projects"][0]
    report = service.update_report(report["report_id"], report["revision"], {project["project_id"]: CORE_DETAIL})
    mock = SimplifyMock()
    use_mock(service, mock)
    state = {"first": True}

    def once_bad(data):
        if state["first"]:
            state["first"] = False
            return {"text": data["original_content"]}
        return mock.default_result(data)

    mock.responder = once_bad
    result = service.simplify_report(report["report_id"], report["revision"], 1, wait=True)
    assert result["simplifications"]["levels"][0]["level"] == 1
    assert len(mock.calls) == 2
    job = service.list_report_jobs()["jobs"][0]
    assert job["kind"] == "simplify" and job["state"] == "succeeded" and job["progress"]["validation_retries"] == 1
    mock.responder = lambda data: {"text": "新增 999 项成果"}
    with pytest.raises(ReportError) as failure:
        service.simplify_report(report["report_id"], report["revision"], 2, wait=True)
    assert failure.value.code == "simplify_validation"
    assert len(mock.calls) == 4
    assert [item["level"] for item in service.get_report(report["report_id"])["simplifications"]["levels"]] == [1]
    mock.responder = lambda data: {"text": "完成修复，覆盖核心模块。"}
    with pytest.raises(ReportError) as failure:
        service.simplify_report(report["report_id"], report["revision"], 2, wait=True)
    assert failure.value.code == "simplify_validation"  # lost the required 【阻塞】 label


def test_simplify_partial_failure_reuses_finished_projects(tmp_path, monkeypatch):
    service, mock, updated = detailed_report(tmp_path, monkeypatch)
    report_id, revision = updated["report_id"], updated["revision"]
    target = updated["projects"][1]["project_name"]
    fixed = {"ok": False}

    def responder(data):
        if data["project_name"] == target and not fixed["ok"]:
            return {"text": "新增 999 项成果"}
        if data["project_name"] == target:
            return mock.default_result(data)
        return mock.default_result(data)

    mock.responder = responder
    with pytest.raises(ReportError) as failure:
        service.simplify_report(report_id, revision, 1, wait=True)
    assert failure.value.code == "simplify_validation"
    assert len(mock.calls) == 3  # first project saved; failing project consumed its correction retry
    fixed["ok"] = True
    result = service.simplify_report(report_id, revision, 1, wait=True)
    assert len(mock.calls) == 4
    assert [item["level"] for item in result["simplifications"]["levels"]] == [1]
    assert "Core" in result["simplifications"]["levels"][0]["content_md"]
    assert "Edge" in result["simplifications"]["levels"][0]["content_md"]


def test_simplify_allows_stale_historical_report_and_rejects_bad_state(tmp_path, monkeypatch):
    service, _, uid, value = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    project = report["projects"][0]
    report = service.update_report(report["report_id"], report["revision"], {project["project_id"]: CORE_DETAIL})
    mock = SimplifyMock()
    use_mock(service, mock)
    value.messages[1].content = "Changed parser delivered and validated"
    service.store.upsert_session(value, "core", "Core", None)
    assert service.get_report(report["report_id"])["stale"]
    result = service.simplify_report(report["report_id"], report["revision"], 1, wait=True)
    assert result["stale"] and result["simplifications"]["levels"][0]["level"] == 1
    with pytest.raises(ReportError) as failure:
        service.simplify_report(report["report_id"], report["revision"] + 5, 1, wait=True)
    assert failure.value.code == "revision_conflict"
    with pytest.raises(ReportError) as failure:
        service.simplify_report(report["report_id"], report["revision"], 5, wait=True)
    assert failure.value.code == "invalid_level"
    service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
    with pytest.raises(ReportError) as failure:
        service.simplify_report(report["report_id"], report["revision"], 1, wait=True)
    assert failure.value.code == "outbound_disabled"


def test_simplify_rest_entrypoint_and_validation(tmp_path, monkeypatch):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    project = report["projects"][0]
    report = service.update_report(report["report_id"], report["revision"], {project["project_id"]: CORE_DETAIL})
    mock = SimplifyMock()
    use_mock(service, mock)
    with TestClient(create_app(service), base_url="http://127.0.0.1:3890") as client:
        assert client.post(f"/api/reports/{report['report_id']}/simplify", json={"expected_revision": report["revision"], "level": 5}).status_code == 422
        assert client.post(f"/api/reports/{report['report_id']}/simplify", json={"expected_revision": report["revision"] + 4, "level": 1}).status_code == 409
        created = client.post(f"/api/reports/{report['report_id']}/simplify", json={"expected_revision": report["revision"], "level": 1})
        assert created.status_code == 202 and created.json()["kind"] == "simplify"
        job_id = created.json()["job_id"]
        for _ in range(150):
            job = client.get("/api/report-jobs/" + job_id).json()
            if job["state"] in ("succeeded", "failed"):
                break
            time.sleep(0.02)
        assert job["state"] == "succeeded", job
        fetched = client.get("/api/reports/" + report["report_id"]).json()
        assert fetched["revision"] == report["revision"] and fetched["content_md"] == report["content_md"]
        assert [item["level"] for item in fetched["simplifications"]["levels"]] == [1]
        assert "【阻塞】" in fetched["simplifications"]["levels"][0]["content_md"]
        retried = client.post("/api/report-jobs/" + job_id + "/retry", json={})
        assert retried.status_code == 409


def test_simplify_cli_and_mcp_entrypoints(tmp_path, monkeypatch, capsys):
    service, _, _, _ = seeded(tmp_path, monkeypatch)
    report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
    project = report["projects"][0]
    report = service.update_report(report["report_id"], report["revision"], {project["project_id"]: CORE_DETAIL})
    mock = SimplifyMock()
    use_mock(service, mock)
    monkeypatch.setattr(cli, "DidWhatService", lambda config: service)
    assert cli.main(["--db", str(service.config.db_path), "simplify-report", report["report_id"],
        "--revision", str(report["revision"]), "--level", "1", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert [item["level"] for item in printed["simplifications"]["levels"]] == [1]
    server = DidWhatMCPServer(service)
    result = server._call_tool("simplify_report", {"report_id": report["report_id"], "expected_revision": report["revision"], "level": 2, "wait": True})
    assert [item["level"] for item in result["simplifications"]["levels"]] == [1, 2]
    assert result["revision"] == report["revision"] and result["content_md"] == report["content_md"]
