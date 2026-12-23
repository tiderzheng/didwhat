from __future__ import annotations

import json
import re
from datetime import date

from didwhat.generation import STATUS_LABELS, chinese_number
from didwhat.report_models import ReportError


BACKLOG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS report_backlog_items (
    item_id TEXT PRIMARY KEY,
    project_id TEXT,
    project_name TEXT NOT NULL,
    text TEXT NOT NULL,
    work_status TEXT NOT NULL DEFAULT 'completed',
    source_date TEXT,
    source_report_id TEXT,
    source_item_key TEXT UNIQUE,
    reported INTEGER NOT NULL DEFAULT 0,
    reported_date TEXT,
    planned_date TEXT,
    plan_rationale TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    references_json TEXT NOT NULL DEFAULT '[]',
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_backlog_reported ON report_backlog_items(reported, planned_date, created_at_ms DESC);
CREATE INDEX IF NOT EXISTS idx_backlog_project ON report_backlog_items(project_name, reported);

CREATE TABLE IF NOT EXISTS report_backlog_plans (
    plan_id TEXT PRIMARY KEY,
    target_dates_json TEXT NOT NULL,
    item_ids_json TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    applied INTEGER NOT NULL DEFAULT 0,
    created_at_ms INTEGER NOT NULL
);
"""

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_VALID_WORK_STATUSES = {"completed", "in_progress", "blocked", "planned", "reviewed", "user_reported"}
_MD_ITEM_RE = re.compile(r"^(?:\d+\.\s+|[-*]\s+)")

BACKLOG_PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["daily_plan", "weekly_recommendation"],
    "properties": {
        "daily_plan": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["date", "focus", "assignments"],
                "properties": {
                    "date": {"type": "string", "minLength": 10, "maxLength": 10},
                    "focus": {"type": "string", "minLength": 1, "maxLength": 300},
                    "assignments": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["item_id", "reason"],
                            "properties": {
                                "item_id": {"type": "string", "minLength": 1},
                                "reason": {"type": "string", "maxLength": 300},
                            },
                        },
                    },
                },
            },
        },
        "weekly_recommendation": {
            "type": "object",
            "additionalProperties": False,
            "required": ["headline", "themes", "highlights", "risks_and_next", "strategy_summary"],
            "properties": {
                "headline": {"type": "string", "minLength": 1, "maxLength": 300},
                "strategy_summary": {"type": "string", "minLength": 1, "maxLength": 1200},
                "themes": {
                    "type": "array",
                    "maxItems": 10,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["title", "project_names", "item_ids", "angle"],
                        "properties": {
                            "title": {"type": "string", "minLength": 1, "maxLength": 160},
                            "project_names": {"type": "array", "items": {"type": "string", "maxLength": 160}},
                            "item_ids": {"type": "array", "items": {"type": "string"}},
                            "angle": {"type": "string", "minLength": 1, "maxLength": 500},
                        },
                    },
                },
                "highlights": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 400}},
                "risks_and_next": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 400}},
            },
        },
    },
}

BACKLOG_PLAN_PROMPT = """你是资深技术负责人的汇报规划助手。根据输入的工作素材池（items）与目标汇报日期列表（target_dates），请科学规划：
1. 每日日报如何合理均摊这些工作任务（daily_plan）；
2. 本周周报应当如何组织主线、归并主题、突出难点与风险（weekly_recommendation）。

只返回符合以下结构的单个 JSON 对象，不加 Markdown 围栏、思考标签或额外说明：
{"daily_plan":[{"date":"YYYY-MM-DD","focus":"当天汇报主线","assignments":[{"item_id":"原始item_id","reason":"分配到这一天的简短理由"}]}],"weekly_recommendation":{"headline":"一句话周度主线","strategy_summary":"本周周报整体汇报思路与口吻建议","themes":[{"title":"建议归并的交付主题","project_names":["项目名"],"item_ids":["原始item_id"],"angle":"该主题如何讲清工作量与技术难度"}],"highlights":["建议前置突出的亮点或攻坚成果"],"risks_and_next":["未完成项、风险或下周推进建议"]}}

科学均摊与汇报规划原则：
1. 严格遵守因果与研发推进顺序：同一项目内，先调研/定位/设计，再实现/改造/修复，最后测试/验收/上线收口；绝不把后置验证排在前置开发之前。
2. 均衡每日工作量与汇报含金量：尽量把核心攻坚、常规交付和阶段性推进错峰搭配，避免某天堆满高强度交付、另一天过于单薄；同时兼顾“让干过的人知道你干了很多，让没干过的人知道你干的有多难”。
3. 保持项目连贯性：同一项目的关联任务尽量安排在相邻日期或同一天形成推进节奏。
4. 精确覆盖约束：输入 items 中的每一条 item_id 必须且仅能出现在 daily_plan 的某一天中一次（不遗漏、不重复、不虚构 item_id）；daily_plan 必须覆盖全部 target_dates（按日期顺序输出；若任务总数少于天数，允许部分天 assignments 为空并说明聚焦建议）。
5. 事实底线：所有建议均严格基于输入素材，不虚构未完成的交付、上线数据或工时；未完成/阻塞/计划事项在建议中如实保留状态。
6. 全部使用简洁自然的中文。"""


def ensure_backlog_schema(conn) -> None:
    # executescript commits a caller's transaction. Initialization owns all DDL.
    for statement in BACKLOG_SCHEMA_SQL.split(";"):
        if statement.strip():
            conn.execute(statement)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(report_backlog_items)")}
    if "revision" not in columns:
        conn.execute("ALTER TABLE report_backlog_items ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")


def _validate_iso_date(value: str | None, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value.strip()):
        raise ReportError("invalid_date", f"{field} must be in YYYY-MM-DD format.")
    cleaned = value.strip()
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ReportError("invalid_date", f"{field} is not a valid calendar date.") from exc
    return cleaned


def _validate_tags(raw) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 20:
        raise ReportError("invalid_tags", "Provide up to 20 short string tags.")
    result, seen = [], set()
    for tag in raw:
        if not isinstance(tag, str) or "\x00" in tag:
            raise ReportError("invalid_tags", "Tags must be strings.")
        cleaned = tag.strip()[:40]
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def validate_selection(raw, field, maximum=None):
    if not isinstance(raw, list) or not raw or maximum is not None and len(raw) > maximum or any(
        not isinstance(value, str) or not value.strip() or "\x00" in value for value in raw
    ):
        raise ReportError("invalid_selection", f"{field} must be a nonempty list of IDs; omit it only when selecting all is intended.")
    return list(dict.fromkeys(raw))


def require_selection(ids, found, *, field="item_ids"):
    missing = sorted(set(ids) - set(found))
    if missing:
        error = ReportError("backlog_item_not_found" if field == "item_ids" else "invalid_project",
            f"Missing {field}: {', '.join(missing)}. Reload the selection before retrying.", 404 if field == "item_ids" else 400)
        error.missing_ids = missing
        raise error


def _row_to_item(row) -> dict:
    return {
        "item_id": row["item_id"],
        "project_id": row["project_id"],
        "project_name": row["project_name"],
        "text": row["text"],
        "work_status": row["work_status"],
        "source_date": row["source_date"],
        "source_report_id": row["source_report_id"],
        "reported": bool(row["reported"]),
        "reported_date": row["reported_date"],
        "planned_date": row["planned_date"],
        "plan_rationale": row["plan_rationale"],
        "tags": json.loads(row["tags_json"] or "[]"),
        "references": json.loads(row["references_json"] or "[]"),
        "created_at_ms": row["created_at_ms"],
        "updated_at_ms": row["updated_at_ms"],
        "revision": row["revision"],
    }


def compose_items_markdown(items: list[dict], *, title: str | None = None, report_date: str | None = None) -> str:
    """Group backlog items by project into standard DidWhat Markdown."""
    if not items:
        return ""
    header = title.strip() if title and title.strip() else (f"工作日报 · {report_date}" if report_date else "工作日报")
    grouped: dict[str, list[dict]] = {}
    for item in items:
        grouped.setdefault(item["project_name"], []).append(item)
    parts = [f"# {header}"]
    for proj_idx, (project_name, proj_items) in enumerate(grouped.items(), 1):
        lines = []
        for idx, item in enumerate(proj_items, 1):
            text = item["text"].strip()
            label = STATUS_LABELS.get(item.get("work_status", ""), "")
            if label and not text.startswith(label):
                text = label + text
            lines.append(f"{idx}. {text}")
        parts.append(f"## {chinese_number(proj_idx)}、{project_name}")
        parts.append("\n\n".join(lines))
    return "\n\n".join(parts) + "\n"


def _normalize_plan_output(raw: dict, target_dates: list[str]) -> dict:
    if not isinstance(raw, dict):
        return raw
    result = {}
    raw_daily = raw.get("daily_plan")
    if isinstance(raw_daily, list):
        by_date = {}
        for day in raw_daily:
            if not isinstance(day, dict):
                continue
            d = str(day.get("date") or "").strip()
            focus = str(day.get("focus") or "日常工作推进").strip()[:300]
            raw_assign = day.get("assignments")
            assigns = []
            if isinstance(raw_assign, list):
                for a in raw_assign:
                    if isinstance(a, str) and a.strip():
                        assigns.append({"item_id": a.strip(), "reason": ""})
                    elif isinstance(a, dict) and isinstance(a.get("item_id"), str):
                        assigns.append({
                            "item_id": a["item_id"].strip(),
                            "reason": str(a.get("reason") or "").strip()[:300],
                        })
            by_date[d] = {"date": d, "focus": focus or "日常工作推进", "assignments": assigns}
        if by_date and all(d in by_date for d in target_dates):
            result["daily_plan"] = [by_date[d] for d in target_dates]
        else:
            result["daily_plan"] = raw_daily
    else:
        result["daily_plan"] = raw_daily

    raw_weekly = raw.get("weekly_recommendation")
    if isinstance(raw_weekly, dict):
        themes = []
        for th in (raw_weekly.get("themes") if isinstance(raw_weekly.get("themes"), list) else []):
            if not isinstance(th, dict):
                continue
            pnames = [str(x).strip()[:160] for x in (th.get("project_names") or []) if isinstance(x, str) and x.strip()]
            iids = [str(x).strip() for x in (th.get("item_ids") or []) if isinstance(x, str) and x.strip()]
            themes.append({
                "title": str(th.get("title") or "").strip()[:160],
                "project_names": pnames,
                "item_ids": iids,
                "angle": str(th.get("angle") or "").strip()[:500],
            })
        result["weekly_recommendation"] = {
            "headline": str(raw_weekly.get("headline") or "").strip()[:300],
            "strategy_summary": str(raw_weekly.get("strategy_summary") or "").strip()[:1200],
            "themes": themes[:10],
            "highlights": [str(x).strip()[:400] for x in (raw_weekly.get("highlights") or []) if isinstance(x, str) and x.strip()][:8],
            "risks_and_next": [str(x).strip()[:400] for x in (raw_weekly.get("risks_and_next") or []) if isinstance(x, str) and x.strip()][:8],
        }
    else:
        result["weekly_recommendation"] = raw_weekly
    return result



