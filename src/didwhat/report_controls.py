"""Read-only preparation and explicit task control; no separate generation engine."""
from __future__ import annotations

import math

from didwhat.report_input import capture_input, identity_manifest
from didwhat.report_models import ReportError, normalize_request, require_provider
from didwhat.report_prompts import EXTRACTION_PROMPT
from didwhat.report_v2 import fact_unit_key, material_key, project_scope, provider_spec
from didwhat.report_v2_repository import ReportV2Repository
from didwhat.report_versions import indexed_plan
from didwhat.report_destinations import destinations, require_destination_approval, task_slots
from didwhat.report_fact_policy import POLICY_REVISION, compatible_draft
from didwhat.report_decisions import excluded_snapshot_day, human_edited, snapshot_scope_preserved
from didwhat.report_versions import empty_day_manifest


class ReportControls:
    def __init__(self, manager):
        self.manager, self.service = manager, manager.service
        self.repo = ReportV2Repository(manager.repo)

    def _prepare(self, request, include_writing=True):
        settings = self.manager.settings()
        with self.service.store.connection():
            snapshots = self.repo.candidate_snapshots(request)
            groups, manifest = capture_input(self.service, request)
            plan = indexed_plan(self.service, request, groups)
        ext, wrt = provider_spec(settings, "extraction"), provider_spec(settings, "writing")
        projects = []
        lower = upper = 0
        for project in groups.values():
            pid = project["project_id"]
            scope = project_scope(self.service, request, plan, snapshots, project)
            draft_key = material_key("draft", [scope, ext, wrt])
            policy_key = material_key("draft", [scope, ext, wrt, POLICY_REVISION])
            cached = self.repo.material(policy_key) or self.repo.material(material_key("draft_verified", [draft_key, POLICY_REVISION])) or self.repo.material(draft_key)
            selected_snapshots = [s for s in snapshots if self.service.store.canonical_project_id(s["project_id"]) == pid]
            needs_confirmation = any(human_edited(s) and not excluded_snapshot_day(self.service.store, s, plan["days"][pid].get(s["date_from"]), manifest)
                and not snapshot_scope_preserved(s,
                plan["days"][pid].get(s["date_from"], {"manifest": empty_day_manifest(request, pid, s["date_from"])})["manifest"])
                for s in selected_snapshots)
            draft_ready = cached is not None and compatible_draft(cached, selected_snapshots)
            ready = missing = 0
            ready_facts = []
            calls_low = calls_high = 0
            for day, value in plan["days"][pid].items():
                snapshot = next((s for s in snapshots if self.service.store.canonical_project_id(s["project_id"]) == pid
                    and s["date_from"] == day and s["input_manifest"] == value["manifest"]), None)
                if snapshot:
                    from didwhat.generation import snapshot_facts
                    ready_facts.extend(snapshot_facts(snapshot))
                for session in value["sessions"]:
                    unit = plan["units"][pid, day, session["uid"]]
                    key = fact_unit_key(unit, session, pid, day, request, ext)
                    material = None if snapshot else self.repo.material(key)
                    if snapshot or material is not None:
                        ready += 1
                        if material is not None:
                            ready_facts.extend(material["facts"])
                    else:
                        missing += 1
                        usable = max(1, settings["input_chars"] - len(EXTRACTION_PROMPT) - 1800)
                        calls_low += max(1, math.ceil(unit["chars"] / usable))
                        calls_high += max(unit["count"], math.ceil(6 * unit["chars"] / usable)) * 5
            note_or_snapshot = bool(scope["notes"] or scope["snapshots"])
            reportable = bool(plan["days"][pid] or note_or_snapshot)
            known_empty = not missing and bool(ready) and not ready_facts and not note_or_snapshot
            if known_empty:
                reportable = False
            writing = None
            if include_writing and not draft_ready and reportable:
                if not missing and ready_facts and not selected_snapshots and not scope["notes"]:
                    from didwhat.report_writer_v2 import cached_writing_plan
                    writing = cached_writing_plan(self.repo, wrt, project, ready_facts, request, settings["input_chars"])
                    calls_low += writing["estimated_calls"][0]
                    calls_high += writing["estimated_calls"][1]
                else:
                    calls_low += 1
                    calls_high += 5  # Deferred until actual policy-selected facts are ready.
            if needs_confirmation:
                draft_ready = False
            if draft_ready or needs_confirmation:
                calls_low = calls_high = 0
            lower += calls_low
            upper += calls_high
            projects.append({"project_id": pid, "project_name": project["project_name"], "active_days": len(plan["days"][pid]),
                "draft_ready": draft_ready, "fact_units_ready": ready, "fact_units_missing": missing,
                "requires_snapshot_confirmation": needs_confirmation,
                "state": "snapshot_reconfirmation" if needs_confirmation else "draft_ready" if draft_ready else "needs_facts" if missing else "facts_ready" if reportable else "no_facts" if known_empty else "material_gap",
                "input_key": material_key("input", scope), "estimated_calls": [calls_low, calls_high]})
            if writing:
                projects[-1]["writing_plan"] = writing
        return {"selection": request, "engine": 2 if settings["engine_v2"] else 1, "active_project_days": plan["active_project_days"],
            "dated_message_count": plan["dated_message_count"], "projects": projects, "estimated_calls": [lower, upper],
            "estimate_basis": "actual_ready_writer_packets_when_available; otherwise_indexed_characters; item_count_and_retries_may_add_nodes; same_budget",
            "max_calls": settings["max_calls"], "allow_outbound": settings["allow_outbound"], "destinations": {"extraction": ext, "writing": wrt},
            "input_complete": not manifest["source_sync_errors"] and not any(p["incomplete"] or p["undated_count"] for p in manifest["projects"]),
            "source_sync_errors": manifest["source_sync_errors"], "input_revision": sorted(r for p in manifest["projects"] for r in p["inputs"])}

    def preflight(self, raw):
        return self._prepare(normalize_request(raw))

    def _latest_continuation(self, original):
        chain_id = original["progress"].get("chain_id", original["job_id"])
        with self.service.store.connection() as conn:
            row = conn.execute("""SELECT job_id FROM report_jobs WHERE kind=?
                AND COALESCE(json_extract(progress_json,'$.chain_id'),job_id)=?
                AND state IN ('queued','running','succeeded')
                ORDER BY (state='succeeded') DESC,created_at_ms DESC,job_id DESC LIMIT 1""",
                (original["kind"], chain_id)).fetchone()
        return self.manager.repo.job(row[0], internal=True) if row else None

    def resume_preview(self, job_id, *, remember=True):
        original = self.manager.repo.job(job_id, internal=True)
        kind, settings = original["kind"], self.manager.settings()
        if kind == "simplify":
            raise ReportError("invalid_job_state", "简化任务请重新发起简化；已完成的项目会自动复用。", 409)
        if kind == "rewrite":
            report = self.manager.repo.report(original["request"]["report_id"])
            project = next(p for p in report["projects"] if p["project_id"] == original["request"]["project_id"])
            prepared = {"selection": report["request"], "projects": [{"project_id": project["project_id"],
                "project_name": project["project_name"], "can_reuse_completed": False}],
                "max_calls": settings["max_calls"], "allow_outbound": settings["allow_outbound"],
                "destinations": {"writing": provider_spec(settings, "writing")}}
        else:
            request = {k: v for k, v in original["request"].items() if not k.startswith("_")}
            prepared = self._prepare(request, include_writing=kind == "generate")
            prepared["destinations"] = {s: prepared["destinations"][s] for s in task_slots(kind)}
        chain_id = original["progress"].get("chain_id", job_id)
        query = ReportV2Repository(self.manager.repo, "preview")
        for project in prepared["projects"]:
            _, result = query.resume_result(chain_id, project["project_id"], project["input_key"],
                [s for s in query.candidate_snapshots(prepared["selection"]) if self.service.store.canonical_project_id(s["project_id"]) == project["project_id"]]) if kind == "generate" else (None, None)
            if project.get("requires_snapshot_confirmation"):
                result = None
            project["can_reuse_completed"] = result is not None
            if kind == "preprocess":
                project["can_reuse_completed"] = not project["requires_snapshot_confirmation"] and project["fact_units_missing"] == 0
            if result is not None:
                project["actual_models"] = result["project"].get("models")
                project.update(draft_ready=True, state="draft_ready", estimated_calls=[0, 0])
        if kind != "rewrite":
            prepared["estimated_calls"] = [sum(p["estimated_calls"][i] for p in prepared["projects"]) for i in (0, 1)]
        previous = {slot: provider_spec(original["settings"], slot) for slot in task_slots(kind)}
        changed = destinations(original["settings"], kind) != destinations(settings, kind)
        with self.service.store.connection() as conn:
            history, uncertain = conn.execute("""SELECT count(*),COALESCE(sum(r.state IN ('sent','uncertain')),0) FROM report_call_reservations r JOIN report_jobs j ON j.job_id=r.job_id
                WHERE COALESCE(json_extract(j.progress_json,'$.chain_id'),j.job_id)=? AND r.state IN ('sent','finished','uncertain')""", (chain_id,)).fetchone()
            old = conn.execute("""SELECT COALESCE(sum(COALESCE(json_extract(j.progress_json,'$.calls'),0)),0) FROM report_jobs j
                WHERE COALESCE(json_extract(j.progress_json,'$.chain_id'),j.job_id)=? AND NOT EXISTS(SELECT 1 FROM report_call_reservations r WHERE r.job_id=j.job_id)""", (chain_id,)).fetchone()[0]
        prepared.update(job_id=job_id, chain_id=chain_id, can_resume=original["state"] in {"failed", "cancelled", "interrupted"},
            history_calls=history + old, uncertain_calls=uncertain, previous_destinations=previous, destination_confirmation_required=changed)
        completed = self._latest_continuation(original)
        if completed and completed["state"] == "succeeded":
            prepared.update(can_resume=False, completed_job_id=completed["job_id"], completed_report_id=completed["report_id"],
                destination_confirmation_required=False)
        if remember:
            # Backwards-compatible in-process callers can approve the last preview.
            # Cross-process clients round-trip expected_destinations explicitly.
            self.manager._resume_destinations[job_id] = destinations(settings, kind)
        return prepared

    def retry(self, job_id, wait=False, project_ids=None, mode="missing", approve_destination_change=False, expected_destinations=None, *, allow_local_preview=True):
        original = self.manager.repo.job(job_id, internal=True)
        if original["kind"] == "simplify":
            raise ReportError("invalid_job_state", "简化任务请重新发起简化；已完成的项目会自动复用。", 409)
        if original["state"] not in {"failed", "cancelled", "interrupted"}:
            raise ReportError("invalid_job_state", "Only failed, cancelled or interrupted jobs can be retried.", 409)
        if mode not in {"missing", "all"} or type(approve_destination_change) is not bool:
            raise ReportError("invalid_request", "Choose missing or all retry mode and an explicit destination confirmation.")
        settings = self.manager.settings()
        if project_ids is not None and (not isinstance(project_ids, list) or not project_ids
                or any(not isinstance(pid, str) for pid in project_ids) or len(set(project_ids)) != len(project_ids)):
            raise ReportError("invalid_project", "Select distinct current projects to retry.")
        preview = self.resume_preview(job_id, remember=False)
        ids = {p["project_id"] for p in preview["projects"]}
        if project_ids is not None and set(project_ids) - ids:
            raise ReportError("invalid_project", "Select projects within the original task scope.")
        if project_ids is not None and original["kind"] != "rewrite" and not settings["engine_v2"]:
            raise ReportError("unsupported_retry_scope", "旧引擎不支持项目子集重试；省略选择沿用原范围，或启用 V2。")
        if original["kind"] == "preprocess" and not settings["engine_v2"]:
            raise ReportError("engine_v2_disabled", "预处理需要启用 V2；原断点保留。")
        request = dict(original["request"])
        request.pop("_resume_project_ids", None)
        initial = {"retry_of": job_id, "chain_id": original["progress"].get("chain_id", job_id)}
        checkpoint = original["progress"].get("sync_checkpoint")
        if checkpoint:
            initial["sync_checkpoint"] = checkpoint
        if original["kind"] in {"generate", "preprocess"} and settings["engine_v2"]:
            if project_ids is not None:
                request["_resume_project_ids"] = project_ids
            request.update(_resume_of=job_id, _rewrite_all=mode == "all")
            # Explicit continuation approves the current version of the same fixed selection.
            # Original idempotency receipts and queued caller revisions remain unchanged.
            request["expected_input_revision"] = preview["input_revision"] if not request["sync_before"] else None
            initial.update(history_calls=preview["history_calls"], current_max_calls=settings["max_calls"])
        # Serialize replay detection and enqueue, never the model wait. A lost retry
        # response or an old failed-task button must not publish another complete report.
        with self.service.store.batch():
            existing = self._latest_continuation(original)
            if existing:
                if existing["state"] == "succeeded" and mode == "all":
                    raise ReportError("invalid_job_state", "任务链已经完成；整份重写请生成独立新草稿。", 409)
                if existing["state"] != "succeeded" and original["kind"] != "rewrite" and (existing["request"].get("_resume_project_ids") != project_ids
                        or existing["request"].get("_rewrite_all", False) != (mode == "all")):
                    raise ReportError("retry_in_progress", "该任务链已经在继续，请先查看现有继续任务。", 409)
                job = self.manager.repo.job(existing["job_id"])
            else:
                current = self.manager.settings()
                # Approval never silently follows another configuration change.
                require_destination_approval(destinations(original["settings"], original["kind"]),
                    destinations(current, original["kind"]), approve_destination_change,
                    expected_destinations if expected_destinations is not None else
                        self.manager._resume_destinations.get(job_id) if allow_local_preview else None)
                if destinations(settings, original["kind"]) != destinations(current, original["kind"]):
                    raise ReportError("destination_changed", "预检期间去向再次变化；请重新预览。", 409)
                require_provider(settings, data_dir=self.manager._data_dir())
                job = self.manager.repo.enqueue(original["kind"], request, settings, initial_progress=initial)
        if wait:
            return self.manager.wait(job["job_id"])
        if job["state"] == "succeeded":
            return job
        self.manager.start()
        self.manager._wake.set()
        return job

    def pause(self, job_id):
        job = self.manager.repo.job(job_id)
        if job["kind"] == "simplify":
            raise ReportError("invalid_job_state", "简化任务不支持暂停；可取消后重新简化，已完成的项目会复用。", 409)
        with self.service.store.batch() as conn:
            row = conn.execute("SELECT state FROM report_jobs WHERE job_id=?", (job_id,)).fetchone()
            if not row:
                raise ReportError("job_not_found", "Report job not found.", 404)
            if row[0] == "queued":
                conn.execute("UPDATE report_jobs SET state='interrupted',error_code='paused',error_message='已暂停，明确继续后执行。' WHERE job_id=?", (job_id,))
            elif row[0] == "running":
                conn.execute("UPDATE report_jobs SET progress_json=json_set(progress_json,'$.pause_requested',1) WHERE job_id=?", (job_id,))
        return self.manager.repo.job(job_id)

    def diagnostics(self, job_id):
        job = self.manager.repo.job(job_id)
        with self.service.store.connection() as conn:
            stages = [dict(row) for row in conn.execute("""SELECT stage,state,count(*) AS steps,sum(attempts) AS attempts,
                sum(duration_ms) AS total_step_ms,max(duration_ms) AS max_step_ms FROM report_steps WHERE job_id=? GROUP BY stage,state""", (job_id,))]
            calls = [dict(row) for row in conn.execute("SELECT state,count(*) AS count FROM report_call_reservations WHERE job_id=? GROUP BY state", (job_id,))]
        keys = ("calls", "cache_hits", "writing_cache_hits", "summary_cache_hits", "provider_retries", "json_retries", "validation_retries",
            "active_project_days", "first_project_ms", "history_calls", "project_total", "project_current")
        return {"state": job["state"], "error_code": job["error"]["code"] if job["error"] else None,
            "statistics": {k: job["progress"][k] for k in keys if k in job["progress"]}, "stages": stages, "call_receipts": calls,
            "redaction": "no_source_text_prompts_credentials_responses_or_project_names"}

    def preprocessing_status(self):
        from didwhat.report_background import daily_spent
        config = self.manager.settings()["preprocessing"]
        page = self.manager.repo.job_page(100, kind="preprocess")
        actual = daily_spent(self.manager, config, include_reserved=False)
        return {"daily_calls": actual, "daily_reserved": daily_spent(self.manager, config) - actual,
            "daily_max_calls": config["daily_max_calls"], "config": config, **page}

    def mark_stale_projects(self, job_id, error):
        original = self.manager.repo.job(job_id, internal=True)
        prepared = self._prepare(original["request"])
        current = {p["project_id"]: p["input_key"] for p in prepared["projects"]}
        owned = ReportV2Repository(self.manager.repo, job_id, original["owner"])
        with self.service.store.batch() as conn:
            rows = conn.execute("SELECT * FROM report_project_results WHERE job_id=? AND state='written'", (job_id,)).fetchall()
            for row in rows:
                if current.get(row["project_id"]) != row["input_key"]:
                    owned.project_result(dict(row), row["input_key"], "stale", row["result_key"], error)
