"""Read-only simplification tiers derived independently from a report's detailed text."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from didwhat.report_models import ReportError, json_text
from didwhat.report_prompts import SIMPLIFY_PROMPT, SIMPLIFY_SCHEMA, SIMPLIFY_VERSION

STATUS_LABELS = ("【阻塞】", "【进行中】", "【计划】")
NUMBER_PATTERN = re.compile(r"\d+(?:\.\d+)*(?:%|％)?")
NUMBERED_ITEM = re.compile(r"(?m)^\s*\d+[.、)]\s+\S")
UNDATED = "未注明日期"


def _local_date(timestamp_ms, timezone):
    if timestamp_ms is None:
        return None
    try:
        stamp = float(timestamp_ms) / 1000.0
        if timezone in (None, "", "local"):
            return datetime.fromtimestamp(stamp).astimezone().date().isoformat()
        try:
            zone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            return datetime.fromtimestamp(stamp).astimezone().date().isoformat()
        return datetime.fromtimestamp(stamp, zone).date().isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _reference_dates(references, timezone):
    dates = set()
    for ref in references or []:
        if not isinstance(ref, dict):
            continue
        if ref.get("date"):
            trimmed = str(ref["date"]).strip()
            if trimmed:
                dates.add(trimmed)
        if ref.get("timestamp_ms"):
            value = _local_date(ref["timestamp_ms"], timezone)
            if value:
                dates.add(value)
    return dates


def _fact_dates(fact, timezone):
    dates = set()
    occurred = fact.get("occurred_at_ms")
    if occurred:
        value = _local_date(occurred, timezone)
        if value:
            dates.add(value)
    dates.update(_reference_dates(fact.get("references"), timezone))
    return dates


def _item_dates(item, fact_dates, timezone):
    dates = set()
    for fact_id in item.get("fact_ids") or []:
        value = fact_dates.get(fact_id)
        if isinstance(value, str):
            dates.add(value)
        elif value:
            dates.update(value)
    dates.update(_reference_dates(item.get("references"), timezone))
    return dates


def _project_latest_date(project, fact_dates, timezone):
    dates = set()
    for fact in project.get("facts") or []:
        if isinstance(fact, dict):
            dates.update(_fact_dates(fact, timezone))
    for item in project.get("items") or []:
        if isinstance(item, dict):
            dates.update(_item_dates(item, fact_dates, timezone))
    dates.update(_reference_dates(project.get("references"), timezone))
    return max(dates) if dates else None


def render_report_by_date(report) -> str:
    from didwhat.generation import chinese_number
    from didwhat.report_dates import REPORT_LABELS
    timezone = report.get("timezone", "local")
    buckets = {}
    for project in report["projects"]:
        project_name = project.get("project_name", "")
        items = project.get("items") or []
        content_md = project.get("content_md") or ""
        fact_dates = {fact["fact_id"]: _fact_dates(fact, timezone)
            for fact in project.get("facts") or [] if isinstance(fact, dict) and fact.get("fact_id") is not None}
        if not project.get("edited") and items:
            by_day = {}
            for item in items:
                dates = _item_dates(item, fact_dates, timezone)
                day = max(dates) if dates else UNDATED
                by_day.setdefault(day, []).append(item.get("text", ""))
            for day, texts in by_day.items():
                buckets.setdefault(day, []).append((project_name, texts))
        elif project.get("edited") or content_md.strip():
            latest = _project_latest_date(project, fact_dates, timezone) or report.get("date_to") or UNDATED
            buckets.setdefault(latest, []).append((project_name, content_md))
    period = report["date_from"] if report["date_from"] == report["date_to"] else report["date_from"] + " ～ " + report["date_to"]
    parts = [f"# {REPORT_LABELS[report['report_type']]} · {period}"]
    for day in sorted(buckets, key=lambda value: (value == UNDATED, value)):
        parts.append(f"## {day}")
        for index, (project_name, content) in enumerate(buckets[day], 1):
            parts.append(f"### {chinese_number(index)}、{project_name}")
            if isinstance(content, list):
                if content:
                    parts.append("\n\n".join(f"{number}. {text}" for number, text in enumerate(content, 1)))
            elif content:
                parts.append(content)
    return "\n\n".join(parts) + "\n"

LEVELS = {
    1: {"name": "精简", "max_ratio": 0.72, "min_cap": 48, "hard_cap": None,
        "guidance": "目标约为原文的45%–65%。使用规整的 `1. 2. 3. 4.` 编号列表，每项一个独立任务，禁止用分号（`；`）把多个不同任务拼接在同一项里；保留项目内全部主要工作主题、结论、关键数字和难点；合并重复过程，删除工具调用流水、临时路径和进程号、重复解释、客套与铺垫、价值很低的零散操作。"},
    2: {"name": "要点", "max_ratio": 0.45, "min_cap": 36, "hard_cap": None,
        "guidance": "目标约为原文的25%–40%。使用规整的 `1. 2. 3. 4.` 编号列表，每项一个独立任务，禁止用分号（`；`）把多个不同任务拼接在同一项里；保留做了哪些事、覆盖范围、关键数字、核心难点和未完成状态；删去过程细节和次要实现。"},
    3: {"name": "极简", "max_ratio": 0.28, "min_cap": 28, "hard_cap": None,
        "guidance": "目标约为原文的12%–24%。每个项目最多2个短句，突出工作量概括与最硬的1–2个难点或结果；异常状态必须保留；不再写过程细节。"},
    4: {"name": "一句话", "max_ratio": 0.15, "min_cap": 22, "hard_cap": 110,
        "guidance": "目标不超过原文的10%（也不超过硬上限）。每个项目只写一句紧凑的话，同时点出做了什么、覆盖范围和最难或最关键的一点；原文中的【阻塞】【进行中】【计划】必须保留；不再罗列次要事项。"},
}


def level_spec(level):
    if type(level) is not int or level not in LEVELS:
        raise ReportError("invalid_level", "Choose a simplification level from 1 to 4.")
    return LEVELS[level]


def spec_digest():
    payload = [SIMPLIFY_VERSION, SIMPLIFY_PROMPT, SIMPLIFY_SCHEMA, LEVELS]
    return hashlib.sha256(json_text(payload).encode("utf-8")).hexdigest()


def source_text(project):
    return str(project.get("content_md") or "").strip()


def source_digest(project):
    value = [project.get("project_id"), project.get("project_name"), source_text(project)]
    return hashlib.sha256(json_text(value).encode("utf-8")).hexdigest()


def work_count(project):
    source = source_text(project)
    numbered = NUMBERED_ITEM.findall(source)
    if numbered:
        return len(numbered)
    from didwhat.report_decisions import human_edited
    if not human_edited(project):
        items = project.get("items") or []
        if items:
            return len(items)
    return 0


def work_anchor(project):
    count = work_count(project)
    return f"（详细版共 {count} 项工作）\n\n" if count else ""


def level_cap(level, original_chars, previous_chars=None):
    spec = level_spec(level)
    cap = max(spec["min_cap"], int(original_chars * spec["max_ratio"]))
    if spec["hard_cap"]:
        cap = min(cap, spec["hard_cap"])
    if previous_chars is not None:
        cap = min(cap, previous_chars - 1)
    if original_chars > 1:
        cap = min(cap, original_chars - 1)
    return max(1, min(max(original_chars, 1), cap))


def _numbers(text):
    return {match.replace("％", "%") for match in NUMBER_PATTERN.findall(text)}


def _invalid(message, hint=""):
    error = ReportError("simplify_validation", message, 502)
    error.validation_errors = [{"path": "text", "validator": "simplify", "message": message}]
    error.repair_hint = hint
    return error


def validate_simplification(raw, original_content, budget):
    from didwhat.generation import validate_model
    validate_model(raw, SIMPLIFY_SCHEMA, "simplify")
    text = raw["text"].replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise _invalid("简化正文不能为空。", "输出一个非空的 text 字符串。")
    if len(text) > budget:
        raise _invalid(f"简化正文 {len(text)} 字，超过本档上限 {budget} 字。",
            "严格压缩到 max_chars 以内，同时保留工作量和难度信息。")
    invented = sorted(_numbers(text) - _numbers(original_content))
    if invented:
        raise _invalid("简化正文出现原文没有的数字：" + "、".join(invented),
            "只能保留原文已有的数字、百分比和版本号，不能新造。")
    for label in STATUS_LABELS:
        if label in original_content and label not in text:
            raise _invalid(f"简化正文丢失了状态标签 {label}。",
                "原文出现的【阻塞】【进行中】【计划】必须原样保留。")
    return {"text": text}


def _budget_for(level, project, previous_chars=None):
    source = source_text(project)
    original_chars = len(source)
    if not source:
        raise ReportError("empty_project", "The project has no detailed text to simplify.", 409)
    anchor = work_anchor(project) if level >= 2 else ""
    cap = level_cap(level, original_chars, previous_chars)
    if anchor and len(anchor) + 12 > cap:
        anchor = ""
    return anchor, cap, max(1, cap - len(anchor))


def simplify_input(report, project, level, previous_chars=None):
    spec = level_spec(level)
    source = source_text(project)
    anchor, cap, budget = _budget_for(level, project, previous_chars)
    prompt = (SIMPLIFY_PROMPT
        + f"\n\n本次档位：第 {level} 档「{spec['name']}」。{spec['guidance']}"
        + f"\nmax_chars={budget}（original_content 共 {len(source)} 字）。text 必须严格不超过 max_chars 字。"
        + "\n只输出符合 schema 的 JSON：{\"text\":\"这一档的简化正文\"}。")
    data = {
        "schema": SIMPLIFY_SCHEMA, "project_id": project["project_id"], "project_name": project["project_name"],
        "report_type": report.get("report_type"), "date_from": report.get("date_from"), "date_to": report.get("date_to"),
        "simplify_level": level, "level_name": spec["name"], "original_chars": len(source),
        "max_chars": budget, "original_content": source,
    }
    return prompt, data, budget, anchor


def render_simplified(report, selected, group_by="project"):
    from didwhat.generation import render_report
    projects = []
    for project in report["projects"]:
        row = selected[project["project_id"]]
        meta = json.loads(row["meta_json"]) if isinstance(row["meta_json"], str) else row["meta_json"]
        projects.append(dict(project, content_md=(meta.get("anchor", "") + row["text"]).strip(), edited=True))
    return render_report(dict(report, projects=projects), group_by=group_by)


def assemble_simplifications(report, rows):
    expected = spec_digest()
    levels = []
    original_chars = len(report.get("content_md") or "")
    projects = report.get("projects") or []
    for level in sorted(LEVELS):
        selected, complete = {}, bool(projects)
        for project in projects:
            row = rows.get(level, {}).get(project["project_id"])
            if not row or row["spec_digest"] != expected or row["source_digest"] != source_digest(project):
                complete = False
                break
            selected[project["project_id"]] = row
        if not complete:
            continue
        content_md = render_simplified(report, selected)
        levels.append({
            "level": level, "name": level_spec(level)["name"], "content_md": content_md,
            "content_by_date_md": render_simplified(report, selected, group_by="date"),
            "chars": len(content_md), "original_chars": original_chars,
            "terminal": level == 4, "created_at_ms": max(int(row["created_at_ms"]) for row in selected.values()),
        })
    return {"levels": levels}


def run_simplification(manager, job, report, settings, progress, record_usage):
    from didwhat.generation import GenerationPipeline
    request = job["request"]
    level = request["level"]
    level_spec(level)
    expected_spec = spec_digest()
    report_id = report["report_id"]
    projects = report.get("projects") or []
    pipeline = GenerationPipeline(manager.service, manager.repo, settings, progress, manager.provider_factory, record_usage)
    pipeline.stats["simplify_cache_hits"] = 0
    pipeline.update(stage="simplify", project_total=len(projects), project_current=0,
        simplify_level=level, simplify_name=level_spec(level)["name"])
    for index, project in enumerate(projects):
        project_id = project["project_id"]
        source = source_text(project)
        digest = source_digest(project)
        pipeline.update(stage="simplify", project_name=project["project_name"], project_id=project_id,
            project_current=index, project_total=len(projects))
        cached = manager.repo.simplification(report_id, level, project_id)
        if cached and cached["source_digest"] == digest and cached["spec_digest"] == expected_spec:
            pipeline.stats["simplify_cache_hits"] += 1
            pipeline.update(stage="simplify", project_current=index + 1)
            continue
        previous_chars = None
        if level > 1:
            previous = manager.repo.simplification(report_id, level - 1, project_id)
            if previous and previous["source_digest"] == digest and previous["spec_digest"] == expected_spec:
                previous_meta = json.loads(previous["meta_json"])
                previous_chars = len(previous_meta.get("anchor", "") + previous["text"])
        prompt, data, budget, anchor = simplify_input(report, project, level, previous_chars)

        def validate(raw, original=source, limit=budget):
            return validate_simplification(raw, original, limit)

        output = pipeline.call(settings["writing_model"], prompt, data,
            packet_key=f"simplify:{level}:{project_id}", validator=validate, slot="writing")
        meta = {"anchor": anchor, "model": settings["writing_model"], "prompt_version": SIMPLIFY_VERSION,
            "max_chars": budget, "original_chars": len(source)}
        manager.repo.save_simplification(report_id, level, project_id, expected_spec, digest, output["text"], meta)
        pipeline.update(stage="simplify", project_current=index + 1)
    return report_id
