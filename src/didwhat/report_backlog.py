from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import date

from didwhat.generation import STATUS_LABELS, chinese_number
from didwhat.llm_provider import LLMProvider
from didwhat.report_json import collect_schema_errors
from didwhat.report_models import ReportError, json_text, require_provider, resolve_slot_settings
from didwhat.report_prompts import JSON_CORRECTION_PROMPT, VALIDATION_CORRECTION_PROMPT
from didwhat.report_repository import now_ms
from didwhat.model_calls import ModelCallGuard, record_call_usage


from didwhat.report_backlog_schema import (
    BACKLOG_SCHEMA_SQL, BACKLOG_PLAN_SCHEMA, BACKLOG_PLAN_PROMPT, _VALID_WORK_STATUSES, _MD_ITEM_RE,
    ensure_backlog_schema, _validate_iso_date, _validate_tags, _row_to_item, compose_items_markdown, _normalize_plan_output,
    validate_selection, require_selection,
)


class BacklogManager:
    """Persistent daily-reporting material pool & AI scientific spread planner."""

    def __init__(self, service):
        self.service = service

    def _conn(self):
        return self.service.store.connection()

    def _batch(self):
        return self.service.store.batch()

    def list_items(self, *, reported: bool | None = None, project_name: str | None = None,
                   planned_date: str | None = None, search: str | None = None) -> dict:
        where, params = [], []
        if reported is not None:
            where.append("reported = ?")
            params.append(1 if reported else 0)
        if project_name:
            where.append("project_name = ?")
            params.append(project_name.strip())
        if planned_date:
            _validate_iso_date(planned_date, "planned_date")
            where.append("planned_date = ?")
            params.append(planned_date.strip())
        if search and search.strip():
            needle = f"%{search.strip()}%"
            where.append("(text LIKE ? OR project_name LIKE ? OR tags_json LIKE ?)")
            params.extend([needle, needle, needle])
        sql = "SELECT * FROM report_backlog_items" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY reported ASC, CASE WHEN planned_date IS NULL THEN 1 ELSE 0 END ASC, planned_date ASC, source_date DESC, created_at_ms DESC"
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            counts_row = conn.execute(
                "SELECT count(*) AS total, COALESCE(SUM(CASE WHEN reported=0 THEN 1 ELSE 0 END),0) AS pending, "
                "COALESCE(SUM(CASE WHEN reported=1 THEN 1 ELSE 0 END),0) AS reported FROM report_backlog_items"
            ).fetchone()
            projects = [r[0] for r in conn.execute("SELECT DISTINCT project_name FROM report_backlog_items ORDER BY project_name").fetchall()]
            planned_dates = [r[0] for r in conn.execute("SELECT DISTINCT planned_date FROM report_backlog_items WHERE planned_date IS NOT NULL ORDER BY planned_date").fetchall()]
            latest_plan_row = conn.execute("SELECT * FROM report_backlog_plans ORDER BY created_at_ms DESC LIMIT 1").fetchone()
        latest_plan = None
        if latest_plan_row:
            payload = json.loads(latest_plan_row["plan_json"])
            latest_plan = {
                "plan_id": latest_plan_row["plan_id"],
                "target_dates": json.loads(latest_plan_row["target_dates_json"]),
                "item_ids": json.loads(latest_plan_row["item_ids_json"]),
                "applied": bool(latest_plan_row["applied"]),
                "created_at_ms": latest_plan_row["created_at_ms"],
                **payload,
            }
        return {
            "items": [_row_to_item(r) for r in rows],
            "counts": {"total": counts_row["total"], "pending": counts_row["pending"], "reported": counts_row["reported"]},
            "projects": projects,
            "planned_dates": planned_dates,
            "latest_plan": latest_plan,
        }

    def create_item(self, *, project_name: str, text: str, project_id: str | None = None,
                    work_status: str = "completed", source_date: str | None = None,
                    planned_date: str | None = None, tags: list[str] | None = None) -> dict:
        if not isinstance(project_name, str) or not project_name.strip() or len(project_name.strip()) > 200:
            raise ReportError("invalid_request", "project_name must be a nonempty string up to 200 characters.")
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > 4000 or "\x00" in text:
            raise ReportError("invalid_request", "text must be nonempty up to 4,000 characters.")
        if work_status not in _VALID_WORK_STATUSES:
            raise ReportError("invalid_request", f"work_status must be one of {sorted(_VALID_WORK_STATUSES)}.")
        s_date = _validate_iso_date(source_date, "source_date") or date.today().isoformat()
        p_date = _validate_iso_date(planned_date, "planned_date")
        clean_tags = _validate_tags(tags)
        item_id = uuid.uuid4().hex
        ts = now_ms()
        with self._batch() as conn:
            conn.execute(
                """INSERT INTO report_backlog_items(
                    item_id, project_id, project_name, text, work_status, source_date,
                    source_report_id, source_item_key, reported, reported_date, planned_date,
                    plan_rationale, tags_json, references_json, created_at_ms, updated_at_ms
                ) VALUES (?,?,?,?,?,?,?,?,0,NULL,?,NULL,?,'[]',?,?)""",
                (item_id, project_id, project_name.strip(), text.strip(), work_status, s_date,
                 None, None, p_date, json_text(clean_tags), ts, ts),
            )
            row = conn.execute("SELECT * FROM report_backlog_items WHERE item_id=?", (item_id,)).fetchone()
        return _row_to_item(row)

    def import_from_report(self, report_id: str, project_ids: list[str] | None = None) -> dict:
        selected = None if project_ids is None else validate_selection(project_ids, "project_ids")
        report = self.service.reports.repo.report(report_id)
        selected_set = None if selected is None else set(selected)
        if selected is not None:
            require_selection(selected, [p["project_id"] for p in report.get("projects", [])], field="project_ids")
        candidates = []
        source_date = report["date_from"]
        for project in report.get("projects", []):
            if selected_set is not None and project["project_id"] not in selected_set:
                continue
            if project.get("edited") or not project.get("items"):
                raw_blocks = [block.strip() for block in re.split(r"\n\s*\n+", project.get("content_md") or "") if block.strip()]
                for block in raw_blocks:
                    cleaned = _MD_ITEM_RE.sub("", block).strip()
                    if not cleaned:
                        continue
                    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
                    candidates.append({
                        "project_id": project["project_id"],
                        "project_name": project["project_name"],
                        "text": cleaned,
                        "work_status": "user_reported",
                        "source_date": source_date,
                        "source_item_key": f"{report_id}:{project['project_id']}:md:{digest}",
                        "references": [],
                    })
            else:
                for idx, item in enumerate(project.get("items", [])):
                    cleaned = str(item.get("text") or "").strip()
                    if not cleaned:
                        continue
                    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
                    status = item.get("status") if item.get("status") in _VALID_WORK_STATUSES else "completed"
                    candidates.append({
                        "project_id": project["project_id"],
                        "project_name": project["project_name"],
                        "text": cleaned,
                        "work_status": status,
                        "source_date": source_date,
                        "source_item_key": f"{report_id}:{project['project_id']}:{idx}:{digest}",
                        "references": item.get("references", []),
                    })

        for candidate in candidates:
            if len(candidate["text"]) > 4000 or "\x00" in candidate["text"]:
                raise ReportError("invalid_import", f"Project {candidate['project_name']} has a paragraph/item exceeding 4,000 characters or containing NUL; split it in the report before importing. No material was imported.")
        added, skipped = [], 0
        ts = now_ms()
        with self._batch() as conn:
            for cand in candidates:
                exists = conn.execute(
                    "SELECT 1 FROM report_backlog_items WHERE source_item_key=?",
                    (cand["source_item_key"],),
                ).fetchone()
                if exists:
                    skipped += 1
                    continue
                item_id = uuid.uuid4().hex
                conn.execute(
                    """INSERT INTO report_backlog_items(
                        item_id, project_id, project_name, text, work_status, source_date,
                        source_report_id, source_item_key, reported, reported_date, planned_date,
                        plan_rationale, tags_json, references_json, created_at_ms, updated_at_ms
                    ) VALUES (?,?,?,?,?,?,?,?,0,NULL,NULL,NULL,'[]',?,?,?)""",
                    (item_id, cand["project_id"], cand["project_name"], cand["text"], cand["work_status"],
                     cand["source_date"], report_id, cand["source_item_key"],
                     json_text(cand["references"]), ts, ts),
                )
                row = conn.execute("SELECT * FROM report_backlog_items WHERE item_id=?", (item_id,)).fetchone()
                added.append(_row_to_item(row))
        return {"added_count": len(added), "skipped_duplicates": skipped, "items": added}

    def update_item(self, item_id: str, changes: dict) -> dict:
        allowed = {"project_name", "text", "work_status", "reported", "reported_date", "planned_date", "plan_rationale", "tags"}
        if not isinstance(changes, dict) or set(changes) - allowed:
            raise ReportError("invalid_request", "Unknown backlog item update fields.")
        with self._batch() as conn:
            row = conn.execute("SELECT * FROM report_backlog_items WHERE item_id=?", (item_id,)).fetchone()
            if not row:
                raise ReportError("backlog_item_not_found", "Backlog item not found.", 404)
            current = _row_to_item(row)
            if "project_name" in changes:
                pn = changes["project_name"]
                if not isinstance(pn, str) or not pn.strip() or len(pn.strip()) > 200:
                    raise ReportError("invalid_request", "project_name must be nonempty up to 200 chars.")
                current["project_name"] = pn.strip()
            if "text" in changes:
                txt = changes["text"]
                if not isinstance(txt, str) or not txt.strip() or len(txt.strip()) > 4000 or "\x00" in txt:
                    raise ReportError("invalid_request", "text must be nonempty up to 4,000 chars.")
                current["text"] = txt.strip()
            if "work_status" in changes:
                if changes["work_status"] not in _VALID_WORK_STATUSES:
                    raise ReportError("invalid_request", "Invalid work_status.")
                current["work_status"] = changes["work_status"]
            if "reported" in changes:
                if type(changes["reported"]) is not bool:
                    raise ReportError("invalid_request", "reported must be a boolean.")
                current["reported"] = changes["reported"]
                if changes["reported"] and "reported_date" not in changes and not current["reported_date"]:
                    current["reported_date"] = date.today().isoformat()
                elif not changes["reported"] and "reported_date" not in changes:
                    current["reported_date"] = None
            if "reported_date" in changes:
                current["reported_date"] = _validate_iso_date(changes["reported_date"], "reported_date")
            if "planned_date" in changes:
                current["planned_date"] = _validate_iso_date(changes["planned_date"], "planned_date")
            if "plan_rationale" in changes:
                pr = changes["plan_rationale"]
                current["plan_rationale"] = None if pr is None else str(pr).strip()[:300]
            if "tags" in changes:
                current["tags"] = _validate_tags(changes["tags"])
            ts = now_ms()
            conn.execute(
                """UPDATE report_backlog_items SET project_name=?, text=?, work_status=?, reported=?,
                   reported_date=?, planned_date=?, plan_rationale=?, tags_json=?, updated_at_ms=?, revision=revision+1
                   WHERE item_id=?""",
                (current["project_name"], current["text"], current["work_status"], int(current["reported"]),
                 current["reported_date"], current["planned_date"], current["plan_rationale"],
                 json_text(current["tags"]), ts, item_id),
            )
            updated = conn.execute("SELECT * FROM report_backlog_items WHERE item_id=?", (item_id,)).fetchone()
        return _row_to_item(updated)

    def batch_update(self, item_ids: list[str], *, reported: bool | None = None,
                     reported_date: str | None = None, planned_date: str | None = None,
                     clear_planned_date: bool = False) -> dict:
        unique_ids = validate_selection(item_ids, "item_ids", 500)
        if reported is not None and type(reported) is not bool:
            raise ReportError("invalid_request", "reported must be a boolean.")
        r_date = _validate_iso_date(reported_date, "reported_date")
        p_date = _validate_iso_date(planned_date, "planned_date")
        ts = now_ms()
        updated_count = 0
        with self._batch() as conn:
            placeholders = ",".join("?" for _ in unique_ids)
            require_selection(unique_ids, [r[0] for r in conn.execute(f"SELECT item_id FROM report_backlog_items WHERE item_id IN ({placeholders})", unique_ids)])
            for iid in unique_ids:
                sets, params = ["updated_at_ms=?", "revision=revision+1"], [ts]
                if reported is not None:
                    sets.append("reported=?")
                    params.append(int(reported))
                    if reported:
                        sets.append("reported_date=?")
                        params.append(r_date or date.today().isoformat())
                    else:
                        sets.append("reported_date=NULL")
                elif r_date is not None:
                    sets.append("reported_date=?")
                    params.append(r_date)
                if clear_planned_date:
                    sets.append("planned_date=NULL")
                    sets.append("plan_rationale=NULL")
                elif p_date is not None:
                    sets.append("planned_date=?")
                    params.append(p_date)
                params.append(iid)
                updated_count += conn.execute(
                    "UPDATE report_backlog_items SET " + ", ".join(sets) + " WHERE item_id=?",
                    params,
                ).rowcount
        return {"updated_count": updated_count}

    def delete_items(self, item_ids: list[str]) -> dict:
        unique_ids = validate_selection(item_ids, "item_ids", 500)
        with self._batch() as conn:
            placeholders = ",".join("?" for _ in unique_ids)
            require_selection(unique_ids, [r[0] for r in conn.execute(f"SELECT item_id FROM report_backlog_items WHERE item_id IN ({placeholders})", unique_ids)])
            deleted = conn.execute(f"DELETE FROM report_backlog_items WHERE item_id IN ({placeholders})", unique_ids).rowcount
        return {"deleted_count": deleted}

    def compose_markdown(self, item_ids: list[str], *, title: str | None = None,
                         report_date: str | None = None, mark_reported: bool = False) -> dict:
        unique_ids = validate_selection(item_ids, "item_ids", 200)
        r_date = _validate_iso_date(report_date, "report_date") or date.today().isoformat()
        with (self._batch() if mark_reported else self._conn()) as conn:
            placeholders = ",".join("?" for _ in unique_ids)
            rows = conn.execute(f"SELECT * FROM report_backlog_items WHERE item_id IN ({placeholders})", unique_ids).fetchall()
            by_id = {row["item_id"]: _row_to_item(row) for row in rows}
            require_selection(unique_ids, by_id)
            ordered = [by_id[iid] for iid in unique_ids]
            content_md = compose_items_markdown(ordered, title=title, report_date=r_date)
            marked = self.batch_update(unique_ids, reported=True, reported_date=r_date)["updated_count"] if mark_reported else 0
        return {"content_md": content_md, "item_ids": unique_ids, "item_count": len(ordered), "marked_reported": marked, "report_date": r_date}

    def plan_spread(self, *, target_dates: list[str], item_ids: list[str] | None = None,
                    style: str = "balanced", instruction: str = "", apply: bool = False) -> dict:
        if not isinstance(target_dates, list) or not 1 <= len(target_dates) <= 14:
            raise ReportError("invalid_request", "Provide between 1 and 14 target_dates (YYYY-MM-DD).")
        validated_dates = [_validate_iso_date(d, "target_dates") for d in target_dates]
        if any(d is None for d in validated_dates):
            raise ReportError("invalid_date", "Each target date must be a nonempty calendar date.")
        clean_dates = sorted(dict.fromkeys(validated_dates))
        unique_ids = None if item_ids is None else validate_selection(item_ids, "item_ids")
        if style not in ("balanced", "tech", "exec"):
            raise ReportError("invalid_style", "Choose balanced, tech, or exec style.")
        if not isinstance(instruction, str) or len(instruction) > 2000 or "\x00" in instruction:
            raise ReportError("invalid_request", "instruction must be up to 2,000 characters.")

        with self._conn() as conn:
            if unique_ids is not None:
                placeholders = ",".join("?" for _ in unique_ids)
                rows = conn.execute(f"SELECT * FROM report_backlog_items WHERE item_id IN ({placeholders})", unique_ids).fetchall()
                by_id = {r["item_id"]: _row_to_item(r) for r in rows}
                require_selection(unique_ids, by_id)
                items = [by_id[iid] for iid in unique_ids]
            else:
                rows = conn.execute("SELECT * FROM report_backlog_items WHERE reported=0 ORDER BY source_date ASC, created_at_ms ASC").fetchall()
                items = [_row_to_item(r) for r in rows]
        if not items:
            raise ReportError("empty_backlog", "No backlog items available to plan; import or add tasks first.")

        settings = self.service.reports.settings()
        data_dir = self.service.reports._data_dir()
        require_provider(settings, data_dir=data_dir)
        slot_settings = resolve_slot_settings(settings, "writing")
        model = settings["writing_model"]
        call_guard = ModelCallGuard(settings, self.service.reports.settings)
        provider = self.service.reports.provider_factory(slot_settings)
        if hasattr(provider, "data_dir") and getattr(provider, "data_dir", None) is None:
            provider.data_dir = data_dir

        items_by_id = {item["item_id"]: item for item in items}
        expected_ids = set(items_by_id)
        payload = {
            "target_dates": clean_dates,
            "style": style,
            "instruction": instruction.strip(),
            "items": [
                {
                    "item_id": item["item_id"],
                    "project_name": item["project_name"],
                    "text": item["text"],
                    "work_status": item["work_status"],
                    "source_date": item["source_date"],
                    "tags": item["tags"],
                }
                for item in items
            ],
        }

        def validate_plan(raw_data: dict) -> dict:
            norm = _normalize_plan_output(raw_data, clean_dates)
            schema_errors = collect_schema_errors(norm, BACKLOG_PLAN_SCHEMA)
            if schema_errors:
                first = schema_errors[0]
                err = ReportError("model_schema", f"Invalid planning field {first['path']}: {first['message']}", 502)
                err.validation_errors = schema_errors
                raise err
            returned_dates = [d["date"] for d in norm["daily_plan"]]
            if set(returned_dates) != set(clean_dates) or len(returned_dates) != len(clean_dates):
                err = ReportError("model_schema", f"daily_plan dates must exactly match target_dates: {clean_dates}", 502)
                err.repair_hint = f"daily_plan 必须按顺序精确覆盖这些日期：{', '.join(clean_dates)}。"
                raise err
            seen_ids, dupes, unknown = set(), [], []
            for day in norm["daily_plan"]:
                for assign in day["assignments"]:
                    iid = assign["item_id"]
                    if iid not in expected_ids:
                        unknown.append(iid)
                    elif iid in seen_ids:
                        dupes.append(iid)
                    else:
                        seen_ids.add(iid)
            missing = sorted(expected_ids - seen_ids)
            if unknown or dupes or missing:
                parts = []
                if unknown:
                    parts.append(f"未知 item_id: {unknown[:6]}")
                if dupes:
                    parts.append(f"重复分配的 item_id: {dupes[:6]}")
                if missing:
                    parts.append(f"遗漏未分配的 item_id: {missing[:6]}")
                err = ReportError("invalid_plan_assignment", "AI spread plan did not assign each item exactly once (" + "; ".join(parts) + ").", 502)
                err.repair_hint = "；".join(parts) + "。请确保输入的每一条 item_id 恰好分配到某一天一次。"
                raise err
            return norm

        # Call LLM with 1 JSON-format retry + 1 validation retry, recording model usage.
        current_prompt = BACKLOG_PLAN_PROMPT
        json_retried = False
        validation_retried = False
        validated_plan = None
        last_result = None

        for _ in range(3):
            call_guard.begin(payload, system=current_prompt)
            started_ms, started = now_ms(), time.monotonic()
            result, failure = None, None
            try:
                result = provider.complete(model, current_prompt, payload, check=call_guard.check)
            except ReportError as exc:
                failure = exc
                if exc.code == "model_invalid_json" and not json_retried:
                    json_retried = True
                    current_prompt = BACKLOG_PLAN_PROMPT + "\n\n" + JSON_CORRECTION_PROMPT
                    continue
                raise
            except BaseException as exc:
                failure = exc
                raise
            finally:
                record_call_usage(self.service.reports._record_model_usage, result=result, failure=failure, model=model,
                    protocol=slot_settings["protocol"], started_ms=started_ms, started=started,
                    stage="plan", project_id=None, project_name="AI 日报均摊规划")
            last_result = result
            try:
                validated_plan = validate_plan(result["data"])
                break
            except ReportError as exc:
                if validation_retried or exc.code not in {"model_schema", "invalid_plan_assignment"}:
                    raise
                validation_retried = True
                hint = getattr(exc, "repair_hint", str(exc))
                current_prompt = BACKLOG_PLAN_PROMPT + "\n\n" + VALIDATION_CORRECTION_PROMPT + f"\n校验错误：{exc}\n修正提示：{hint}"
                continue

        assert validated_plan is not None and last_result is not None
        # Enrich each day with full item snapshots and ready-to-copy per-day Markdown!
        enriched_days = []
        for day in validated_plan["daily_plan"]:
            day_items = []
            enriched_assignments = []
            for assign in day["assignments"]:
                item = items_by_id[assign["item_id"]]
                day_items.append(item)
                enriched_assignments.append({
                    "item_id": item["item_id"],
                    "project_name": item["project_name"],
                    "text": item["text"],
                    "work_status": item["work_status"],
                    "reason": assign["reason"],
                })
            enriched_days.append({
                "date": day["date"],
                "focus": day["focus"],
                "assignments": enriched_assignments,
                "content_md": compose_items_markdown(day_items, report_date=day["date"]) if day_items else "",
            })

        plan_id = uuid.uuid4().hex
        ts = now_ms()
        plan_payload = {
            "item_revisions": {item["item_id"]: item["revision"] for item in items},
            "daily_plan": enriched_days,
            "weekly_recommendation": validated_plan["weekly_recommendation"],
            "model": last_result.get("model", model),
            "requested_model": model,
            "provider_id": settings.get("writing_provider") or None,
            "usage": last_result.get("usage", {}),
        }
        call_guard.check()
        with self._batch() as conn:
            conn.execute(
                "INSERT INTO report_backlog_plans(plan_id, target_dates_json, item_ids_json, plan_json, applied, created_at_ms) VALUES (?,?,?,?,?,?)",
                (plan_id, json_text(clean_dates), json_text([i["item_id"] for i in items]), json_text(plan_payload), 0, ts),
            )

        out = {
            "plan_id": plan_id,
            "target_dates": clean_dates,
            "item_ids": [i["item_id"] for i in items],
            "applied": False,
            "created_at_ms": ts,
            **plan_payload,
        }
        if apply:
            self.apply_plan(plan_id)
            out["applied"] = True
        return out

    def apply_plan(self, plan_id: str) -> dict:
        ts = now_ms()
        applied_items = 0
        with self._batch() as conn:
            row = conn.execute("SELECT * FROM report_backlog_plans WHERE plan_id=?", (plan_id,)).fetchone()
            if not row:
                raise ReportError("plan_not_found", "Spread plan not found.", 404)
            if row["applied"]:
                return {"ok": True, "plan_id": plan_id, "applied_items": 0, "already_applied": True}
            plan = json.loads(row["plan_json"])
            ids = json.loads(row["item_ids_json"])
            placeholders = ",".join("?" for _ in ids)
            current = {r["item_id"]: r["revision"] for r in conn.execute(
                f"SELECT item_id,revision FROM report_backlog_items WHERE item_id IN ({placeholders})", ids)}
            versions = plan.get("item_revisions", {})
            conflicts = [{"item_id": iid, "reason": "deleted" if iid not in current else "changed" if iid in versions else "unversioned",
                          "expected_revision": versions.get(iid), "current_revision": current.get(iid)}
                         for iid in ids if iid not in current or current[iid] != versions.get(iid)]
            if conflicts:
                error = ReportError("plan_conflict", "素材已修改、删除或规划缺少输入版本，请重新规划：" + ", ".join(c["item_id"] for c in conflicts), 409)
                error.conflicts = conflicts
                raise error
            for day in plan.get("daily_plan", []):
                target_date = day["date"]
                for assign in day.get("assignments", []):
                    applied_items += conn.execute(
                        "UPDATE report_backlog_items SET planned_date=?, plan_rationale=?, updated_at_ms=?, revision=revision+1 WHERE item_id=?",
                        (target_date, assign.get("reason") or "", ts, assign["item_id"]),
                    ).rowcount
            conn.execute("UPDATE report_backlog_plans SET applied=1 WHERE plan_id=?", (plan_id,))
        return {"ok": True, "plan_id": plan_id, "applied_items": applied_items}
