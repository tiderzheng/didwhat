from __future__ import annotations

from datetime import datetime, timezone as dt_timezone

import pytest

from didwhat.generation import render_report, render_report_by_date
from didwhat.report_prompts import (
    SIMPLIFY_PROMPT,
    SIMPLIFY_VERSION,
    WRITING_PROMPT,
    WRITING_VERSION,
)
from didwhat.report_simplify import (
    LEVELS,
    assemble_simplifications,
    render_simplified,
    source_digest,
    spec_digest,
)


def stamp(day, hour=10):
    return int(datetime.fromisoformat(day + f"T{hour:02d}:00:00+00:00").astimezone(dt_timezone.utc).timestamp() * 1000)


def make_report(projects):
    return {"report_type": "weekly", "date_from": "2026-12-21", "date_to": "2026-12-22",
        "timezone": "UTC", "projects": projects}


def project(project_id, name, items, facts=None, edited=False, content_md=None):
    return {"project_id": project_id, "project_name": name, "items": items, "facts": facts or [],
        "edited": edited, "content_md": content_md if content_md is not None else "\n\n".join(
            f"{index}. {item['text']}" for index, item in enumerate(items, 1))}


def test_render_report_defaults_to_project_grouping():
    report = make_report([project("p1", "ProjectA", [{"text": "Task 1", "fact_ids": [], "references": []}])])
    assert render_report(report) == render_report(report, group_by="project")
    assert render_report(report).startswith("# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n## 一、ProjectA")


def test_date_grouping_exact_hierarchy_sorting_and_item_conservation():
    facts_a = [
        {"fact_id": "fa1", "occurred_at_ms": stamp("2026-12-21"), "references": []},
        {"fact_id": "fa2", "occurred_at_ms": stamp("2026-12-22"), "references": []},
        {"fact_id": "fa3", "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-21")}]},
    ]
    items_a = [
        {"text": "Task 1", "fact_ids": ["fa1"], "references": []},
        {"text": "Task 2", "fact_ids": ["fa1", "fa2"], "references": []},
        {"text": "Task 3", "fact_ids": ["fa3"], "references": [{"kind": "manual", "date": "2026-12-21"}]},
        {"text": "Task 4", "fact_ids": [], "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-22")}]},
        {"text": "Task 5", "fact_ids": [], "references": []},
    ]
    items_b = [
        {"text": "Task B1", "fact_ids": [], "references": [{"kind": "snapshot", "date": "2026-12-21"}]},
        {"text": "Task B2", "fact_ids": [], "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-22")}]},
    ]
    report = make_report([project("a", "ProjectA", items_a, facts_a), project("b", "ProjectB", items_b)])
    expected = (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 2026-12-21\n\n"
        "### 一、ProjectA\n\n"
        "1. Task 1\n\n"
        "2. Task 3\n\n"
        "### 二、ProjectB\n\n"
        "1. Task B1\n\n"
        "## 2026-12-22\n\n"
        "### 一、ProjectA\n\n"
        "1. Task 2\n\n"
        "2. Task 4\n\n"
        "### 二、ProjectB\n\n"
        "1. Task B2\n\n"
        "## 未注明日期\n\n"
        "### 一、ProjectA\n\n"
        "1. Task 5\n"
    )
    rendered = render_report(report, group_by="date")
    assert rendered == render_report_by_date(report) == expected
    assert [rendered.index("## 2026-12-21"), rendered.index("## 2026-12-22"),
        rendered.index("## 未注明日期")] == sorted([rendered.index("## 2026-12-21"),
            rendered.index("## 2026-12-22"), rendered.index("## 未注明日期")])
    project_rendered = render_report(report, group_by="project")
    assert sum(1 for item in items_a + items_b if item["text"] in rendered) == len(items_a) + len(items_b)
    for item in items_a + items_b:
        assert rendered.count(item["text"]) == 1
        assert project_rendered.count(item["text"]) == 1


def test_edited_project_keeps_verbatim_content_and_undated_is_last():
    edited_md = "用户手动改稿：保留原样\n\n- 自定义条目"
    edited = project("edited", "EditedProject", [
        {"text": "旧自动文本", "fact_ids": [], "references": []},
    ], facts=[
        {"fact_id": "fe1", "occurred_at_ms": stamp("2026-12-21"), "references": []},
        {"fact_id": "fe2", "references": [{"kind": "snapshot", "date": "2026-12-22"}]},
    ], edited=True, content_md=edited_md)
    undated = project("undated", "UndatedProject", [
        {"text": "无日期任务", "fact_ids": [], "references": []},
    ])
    report = make_report([undated, edited])
    rendered = render_report(report, group_by="date")
    assert rendered == (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 2026-12-22\n\n"
        "### 一、EditedProject\n\n"
        + edited_md + "\n\n"
        "## 未注明日期\n\n"
        "### 一、UndatedProject\n\n"
        "1. 无日期任务\n"
    )
    assert "旧自动文本" not in rendered
    assert rendered.index("## 2026-12-22") < rendered.index("## 未注明日期")


def test_invalid_group_by_raises_value_error():
    report = make_report([])
    with pytest.raises(ValueError):
        render_report(report, group_by="week")


def test_prompt_versions_and_numbered_list_rules():
    assert WRITING_VERSION == "projects-v10"
    assert SIMPLIFY_VERSION == "simplify-v2"
    writing_rule = (
        "每条 `text` 只表达一个独立任务/交付主题，禁止用分号（`；`）把多个不同任务拼接在同一条里；"
        "有多项独立工作时必须拆成多条独立的 `items`，以便程序渲染为规整的 `1. 2. 3. 4.` 编号列表。"
    )
    assert writing_rule in WRITING_PROMPT
    assert "或编号列表" not in SIMPLIFY_PROMPT
    assert "`1. 2. 3. 4.` 编号列表" in SIMPLIFY_PROMPT
    assert "分号（`；`）" in SIMPLIFY_PROMPT
    assert "第 3–4 档（极简/一句话）用紧凑短句表达" in SIMPLIFY_PROMPT
    for level in (1, 2):
        guidance = LEVELS[level]["guidance"]
        assert "`1. 2. 3. 4.` 编号列表" in guidance
        assert "每项一个独立任务" in guidance
        assert "分号（`；`）" in guidance
    for level in (3, 4):
        assert "编号列表" not in LEVELS[level]["guidance"]
    assert "短句" in LEVELS[3]["guidance"]
    assert "一句紧凑的话" in LEVELS[4]["guidance"]


def test_render_simplified_date_grouping_uses_simplified_text():
    report = make_report([
        project("a", "ProjectA", [
            {"text": "原始任务一", "fact_ids": [], "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-21")}]},
            {"text": "原始任务二", "fact_ids": [], "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-22")}]},
        ]),
    ])
    selected = {
        "a": {"text": "1. 简化任务一\n\n2. 简化任务二", "meta_json": '{"anchor": ""}'},
    }
    by_project = render_simplified(report, selected)
    assert by_project == render_simplified(report, selected, group_by="project")
    assert "1. 简化任务一\n\n2. 简化任务二" in by_project
    by_date = render_simplified(report, selected, group_by="date")
    assert by_date.startswith("# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n## 2026-12-22")
    assert "### 一、ProjectA" in by_date
    assert "1. 简化任务一\n\n2. 简化任务二" in by_date
    assert "原始任务一" not in by_date and "原始任务二" not in by_date


def test_date_grouping_uses_fact_session_reference_without_occurred_at():
    facts = [
        {"fact_id": "f1", "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-21")}]},
    ]
    items = [{"text": "Task from session", "fact_ids": ["f1"], "references": []}]
    report = make_report([project("p", "ProjectA", items, facts)])
    rendered = render_report(report, group_by="date")
    assert rendered == (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 2026-12-21\n\n"
        "### 一、ProjectA\n\n"
        "1. Task from session\n"
    )


def test_fact_dates_combine_occurred_and_references_and_trim_dates():
    facts = [
        {"fact_id": "f1", "occurred_at_ms": stamp("2026-12-21"),
            "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-22")}]},
        {"fact_id": "f2", "occurred_at_ms": stamp("2026-12-21"),
            "references": [{"kind": "manual", "date": " 2026-12-22 "}, {"kind": "manual", "date": "   "}]},
    ]
    items = [
        {"text": "Task coexist", "fact_ids": ["f1"], "references": []},
        {"text": "Task trimmed", "fact_ids": ["f2"], "references": []},
        {"text": "Task whitespace", "fact_ids": [], "references": [{"kind": "manual", "date": "   "}]},
    ]
    report = make_report([project("p", "ProjectA", items, facts)])
    rendered = render_report(report, group_by="date")
    assert rendered == (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 2026-12-22\n\n"
        "### 一、ProjectA\n\n"
        "1. Task coexist\n\n"
        "2. Task trimmed\n\n"
        "## 未注明日期\n\n"
        "### 一、ProjectA\n\n"
        "1. Task whitespace\n"
    )


def test_zero_timestamps_are_treated_as_undated():
    facts = [
        {"fact_id": "f0", "occurred_at_ms": 0,
            "references": [{"kind": "session", "timestamp_ms": 0}]},
    ]
    items = [
        {"text": "Occurred zero", "fact_ids": ["f0"], "references": []},
        {"text": "Reference zero", "fact_ids": [], "references": [{"kind": "session", "timestamp_ms": 0}]},
    ]
    report = make_report([project("p", "ProjectA", items, facts)])
    rendered = render_report(report, group_by="date")
    assert rendered == (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 未注明日期\n\n"
        "### 一、ProjectA\n\n"
        "1. Occurred zero\n\n"
        "2. Reference zero\n"
    )
    assert "1970" not in rendered


def test_duplicate_project_id_keeps_names_and_items_separate():
    first = project("dup", "ProjectA", [
        {"text": "Task A", "fact_ids": [], "references": [{"kind": "manual", "date": "2026-12-21"}]},
    ])
    second = project("dup", "ProjectB", [
        {"text": "Task B", "fact_ids": [], "references": [{"kind": "manual", "date": "2026-12-21"}]},
    ])
    report = make_report([first, second])
    rendered = render_report(report, group_by="date")
    assert rendered == (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 2026-12-21\n\n"
        "### 一、ProjectA\n\n"
        "1. Task A\n\n"
        "### 二、ProjectB\n\n"
        "1. Task B\n"
    )


def test_empty_edited_project_has_no_trailing_blank_line_and_empty_unedited_is_skipped():
    report = make_report([
        project("empty", "EmptyEdited", [], edited=True, content_md=""),
        project("skip", "Skipped", [], edited=False, content_md="   \n\t "),
    ])
    rendered = render_report(report, group_by="date")
    assert rendered == (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 2026-12-22\n\n"
        "### 一、EmptyEdited\n"
    )
    assert not rendered.endswith("\n\n\n")
    assert "Skipped" not in rendered
    assert "## 未注明日期" not in rendered


def test_edited_project_uses_project_references_for_date_and_timestamp():
    date_edited = project("date", "DateEdited", [], edited=True, content_md="日期引用稿")
    date_edited["references"] = [{"kind": "manual", "date": "2026-12-21"}]
    timestamp_edited = project("stamp", "TimestampEdited", [], edited=True, content_md="时间戳引用稿")
    timestamp_edited["references"] = [{"kind": "session", "timestamp_ms": stamp("2026-12-21")}]
    report = make_report([date_edited, timestamp_edited])
    rendered = render_report(report, group_by="date")
    assert rendered == (
        "# 工作周报 · 2026-12-21 ～ 2026-12-22\n\n"
        "## 2026-12-21\n\n"
        "### 一、DateEdited\n\n"
        "日期引用稿\n\n"
        "### 二、TimestampEdited\n\n"
        "时间戳引用稿\n"
    )
    assert "## 2026-12-22" not in rendered


def test_assemble_simplifications_includes_date_grouped_content():
    report = make_report([
        project("a", "ProjectA", [
            {"text": "原始任务一", "fact_ids": [],
                "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-21")}]},
            {"text": "原始任务二", "fact_ids": [],
                "references": [{"kind": "session", "timestamp_ms": stamp("2026-12-22")}]},
        ]),
    ])
    row = {
        "text": "1. 简化任务一\n\n2. 简化任务二",
        "meta_json": '{"anchor": ""}',
        "spec_digest": spec_digest(),
        "source_digest": source_digest(report["projects"][0]),
        "created_at_ms": 123,
    }
    result = assemble_simplifications(report, {1: {"a": row}})
    assert len(result["levels"]) == 1
    level = result["levels"][0]
    selected = {"a": row}
    assert level["content_md"] == render_simplified(report, selected)
    assert level["content_by_date_md"] == render_simplified(report, selected, group_by="date")
    assert level["chars"] == len(level["content_md"])
    assert "## 2026-12-22" in level["content_by_date_md"]
