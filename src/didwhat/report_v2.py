"""Scope-first project execution with durable, independently resumable checkpoints."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import hashlib
import json
import threading

from didwhat.generation import GenerationPipeline, render_report, snapshot_facts, validate_model
from didwhat.report_json import normalize_writer_data
from didwhat.report_freshness import legacy_semantic_manifest
from didwhat.report_input import capture_input, identity_manifest
from didwhat.report_models import ReportError, json_text
from didwhat.report_execution import EXECUTION_REVISION
from didwhat.report_decisions import excluded_snapshot_day, human_edited, superseded, snapshot_scope_preserved
from didwhat.report_fact_policy import POLICY_REVISION, compatible_draft
from didwhat.report_prompts import EXTRACTION_VERSION, WRITING_VERSION, WRITING_PROMPT, WRITER_SCHEMA
from didwhat.report_v2_repository import ReportV2Repository
from didwhat.report_versions import empty_day_manifest, indexed_plan
from didwhat.reporting import evidence_issues


def material_key(kind, value):
    return kind + ":" + hashlib.sha256(json_text(value).encode("utf-8")).hexdigest()


def provider_spec(settings, slot):
    from didwhat.report_models import resolve_slot_settings
    resolved = resolve_slot_settings(settings, slot)
    return {"protocol": resolved["protocol"], "base_url": resolved["base_url"], "model": settings[slot + "_model"],
        "prompt": EXTRACTION_VERSION if slot == "extraction" else WRITING_VERSION,
        "semantics": "dated-v2" if slot == "extraction" else "coverage-v2"}


def project_scope(service, request, plan, snapshots, project):
    pid = project["project_id"]
    return {"period": {k: request.get(k) for k in ("date_from", "date_to", "timezone", "source", "search", "report_type", "style")},
        "project_id": pid, "project_name": project["project_name"],
        "evidence": next(p for p in plan["period_manifest"]["projects"] if p["project_id"] == pid),
        "snapshots": [[s["snapshot_id"], s["revision"]] for s in snapshots if service.store.canonical_project_id(s["project_id"]) == pid],
        "notes": [n["text"] for n in request["notes"] if service.store.canonical_project_id(n["project_id"]) == pid]}


def fact_unit_key(unit, session, project_id, day, request, spec):
    return material_key("facts", [unit, session["uid"], session["title"], project_id, day,
        request["timezone"], spec])


def global_error(error):
    return error.code in {"call_budget", "outbound_disabled", "cancelled", "interrupted", "worker_lease_lost", "paused",
        "missing_api_key", "invalid_api_key", "provider_proxy_configuration", "destination_changed", "background_yield",
        "preprocessing_disabled", "preprocessing_scope_changed", "preprocessing_window"} or error.code == "provider_http" and getattr(error, "http_status", None) in {401, 403}


class V2Pipeline(GenerationPipeline):
    include_evidence_versions = True

    def __init__(self, service, repo, settings, progress, factory, usage_recorder, job):
        self.job = job
        owned = ReportV2Repository(repo, job["job_id"], job["owner"])
        self.local = threading.local()
        self.stop_dispatch = threading.Event()
        self.errors = []
        self.warnings = []
        self.review_issues = []
        self.day_manifests = {}
        self.snapshot_inputs = []
        self.extraction_spec = provider_spec(settings, "extraction")
        self.writing_spec = provider_spec(settings, "writing")
        self.dispatch_limit = settings.get("concurrency", 1)

        def usage(values):
            number = getattr(self.local, "call_number", None)
            if number is not None:
                owned.finish_call(number, uncertain=values.get("error_code") in {"interrupted", "cancelled", "worker_lease_lost"})
            usage_recorder(values)

        super().__init__(service, owned, settings, progress, factory, usage)
        self.stats.update(writing_cache_hits=0, summary_cache_hits=0, fact_units=0, fact_unit_hits=0, active_project_days=0)
        self.stats["period_summary_hits"] = 0
        self.stats["rate_limit_concurrency_reductions"] = 0
        self.call_guard.reserve = self.reserve_call
        self.call_guard.on_send = self.sent_call
        self.call_guard.progress = self.check_owned
        # A preempted background task is requeued as the same job, never with a fresh budget.
        if job["kind"] == "preprocess":
            with self.service.store.connection() as conn:
                self.call_guard.calls = conn.execute("SELECT COALESCE(max(call_number),0) FROM report_call_reservations WHERE job_id=?", (job["job_id"],)).fetchone()[0]
            self.stats["calls"] = self.call_guard.calls

    def check_owned(self):
        with self.service.store.connection() as conn:
            row = self.repo.owned(conn)
            self.local.ownership_progress = json.loads(row["progress_json"])

    def update(self, **changes):
        with self._lock:
            if changes.get("provider_http_status") == 429 and self.dispatch_limit > 1:
                self.dispatch_limit = max(1, self.dispatch_limit // 2)
                self.stats["rate_limit_concurrency_reductions"] += 1
            self.state.update(changes)
            value = dict(self.state, **self.stats)
            if value.get("stage") != "sync" and value == getattr(self, "_published_progress", None):
                return
            self.progress(value)
            self._published_progress = value

    def reserve_call(self, number, data, size):
        self.check_dispatch()
        self.check_retry_selection()
        self.local.call_number = number
        self.local.request_chars = size
        slot = "writing" if "facts" in data else "extraction"
        self.local.call_slot = slot
        self.repo.reserve_call(number, getattr(self.local, "project_id", None),
            getattr(self.local, "writer_stage", "write") if slot == "writing" else "extract", self.settings[slot + "_model"])

    def sent_call(self, number):
        current = self.service.reports.settings()
        self.call_guard.before_send(number, self.local.request_chars, self.local.call_slot, current=current)
        self.check_dispatch(at_boundary=False)
        self.check_retry_selection()
        self.repo.sent_call(number)

    def check_dispatch(self, at_boundary=True):
        if not hasattr(self.local, "ownership_progress"):
            self.check_owned()
        if at_boundary and self.local.ownership_progress.get("pause_requested"):
            raise ReportError("paused", "已暂停，已验证成果保留；明确继续后只补做缺失步骤。", 409)
        if self.stop_dispatch.is_set():
            raise self.errors[0]
        if self.request.get("_background"):
            from didwhat.report_background import check_background
            check_background(self.service.reports, self.request, include_budget=at_boundary)
        if at_boundary and self.job["kind"] == "preprocess":
            with self.service.store.connection() as conn:
                if conn.execute("SELECT 1 FROM report_jobs WHERE state='queued' AND kind!='preprocess' LIMIT 1").fetchone():
                    raise ReportError("background_yield", "已在包边界让出资源，优先处理交互报告。", 409)
        project_id = getattr(self.local, "project_id", None)
        if project_id is None:
            return
        expected = next(p for p in self.manifest["projects"] if p["project_id"] == project_id)
        original = self.groups[project_id]
        uids = [r[0] for r in expected["inputs"]]
        source_ids = [source["source_id"] for session in original["sessions"] for source in session["sources"]]
        with self.service.store.connection() as conn:
            values = conn.execute("""SELECT pr.display_name,pr.merged_into,s.uid,s.evidence_revision,s.project_id,s.included_in_report,
                (SELECT count(*) FROM session_provenance p WHERE p.session_uid=s.uid AND p.source_id IN (SELECT value FROM json_each(?))) AS sources,
                EXISTS(SELECT 1 FROM report_source_revisions v WHERE v.source_id IN (SELECT value FROM json_each(?))
                    AND (v.source_id,v.revision) NOT IN (SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?))) AS changed_source
                FROM projects pr LEFT JOIN sessions s ON s.uid IN (SELECT value FROM json_each(?)) WHERE pr.project_id=?""",
                (json_text(source_ids), json_text(source_ids), json_text(self.manifest["source_versions"]), json_text(uids), project_id)).fetchall()
        rows = [r for r in values if r["uid"] is not None]
        by_uid = {s["uid"]: len(s["sources"]) for s in original["sessions"]}
        if not values or values[0]["merged_into"] or values[0]["display_name"] != expected["project_name"] or any(
            not r["included_in_report"] or r["project_id"] != project_id or r["sources"] != by_uid[r["uid"]] for r in rows) or len(rows) != len(uids):
            raise ReportError("stale_input", "所选项目或归属已变化，请核对后继续。", 409)
        if values[0]["changed_source"] or sorted([r["uid"], r["evidence_revision"], r["project_id"]] for r in rows) != expected["inputs"]:
            scoped = dict(self.request, project_ids=[project_id], excluded_project_ids=[], notes=[])
            groups, _ = capture_input(self.service, scoped)
            current_period = indexed_plan(self.service, scoped, groups)["period_manifest"]
            original = dict(self.plan["period_manifest"], projects=[p for p in self.plan["period_manifest"]["projects"] if p["project_id"] == project_id])
            if current_period != original:
                raise ReportError("stale_input", "所选证据已变化；当前包不能继续发送，请核对后继续。", 409)

    def check_retry_selection(self):
        selected = self.request.get("_resume_project_ids")
        if selected is not None and getattr(self.local, "project_id", None) not in selected:
            raise ReportError("project_not_retried", "本次未选择此缺失项目；其余成果仍可查看。", 409)

    def check_snapshot_scope(self):
        issue = next((i for i in self.review_issues if i["code"] == "snapshot_scope_changed"
            and i["project_id"] == self.local.project_id), None)
        if issue:
            self.check_retry_selection()
            raise ReportError("snapshot_scope_changed", issue["date"] +
                " 的人工快照含已退出当前范围的来源，不能安全拆分发送；请按当前会话生成并重新确认当日日报。当前会话和历史改稿仍可查看。", 409)

    def packets(self, rows, base, field):
        packets = super().packets(rows, base, field)
        self.local.writer_stage = "merge" if len(packets) > 1 else "write"
        return packets

    def split_writer(self, model, prompt, data, validator, slot):
        from didwhat.report_writer_v2 import split_and_merge
        return split_and_merge(self, model, prompt, data, validator, slot)

    def call(self, model, prompt, data, *, packet_key=None, validator=None, slot="extraction"):
        data = dict(data, project_id=getattr(self.local, "project_id", None))
        if slot != "writing":
            return super().call(model, prompt, data, packet_key=packet_key, validator=validator, slot=slot)
        scope = {k: self.request.get(k) for k in ("date_from", "date_to", "timezone", "source", "search")}
        from didwhat.report_writer_v2 import WRITER_REVISION, summary_identity
        stable = self.local.stable_fact_ids
        key, reverse = summary_identity(self, data, prompt)
        stage = getattr(self.local, "writer_stage", "write")
        cached = self.repo.material(key)
        if cached is not None:
            restored = dict(cached["output"], items=[dict(i, fact_ids=[reverse[s] for s in i["fact_ids"]]) for i in cached["output"]["items"]])
            result = validator(restored) if validator else restored
            with self._lock:
                self.stats["summary_cache_hits"] += 1
            self.repo.finish_step(key, stage, key, self.local.project_id, key, reused=True)
            self.local.summary_keys.append(key)
            return result
        self.repo.begin_step(key, stage, key, self.local.project_id)
        try:
            if key in self.local.active_splits or len(self.local.active_splits) >= 16:
                self.repo.save_material(key + ":stalled", "split_plan", self.local.project_id, self.request,
                    scope, self.writing_spec, {"reason": "non_reducing_split"})
                raise ReportError("input_budget", "供应商持续超限，归并重复进入同一包。已保留成功子包，请调整模型限制后继续。")
            split_key = key + ":split"
            split = self.repo.material(split_key) is not None and not self.repo.material(key + ":stalled")
            if not split:
                try:
                    result = super().call(model, prompt, data, packet_key=key, validator=validator, slot=slot)
                except ReportError as error:
                    output_limit = error.code == "provider_incomplete" and (getattr(error, "json_diagnostic", None) or {}).get("stop_reason") in {"length", "max_tokens"}
                    if not (error.code == "provider_context_limit" or output_limit) or len(data["facts"]) <= 1:
                        raise
                    with self._lock:
                        self.stats["packet_splits"] += 1
                    self.repo.save_material(split_key, "split_plan", self.local.project_id, self.request,
                        scope, self.writing_spec, {"reason": error.code, "split": "halves", "strategy": "reference_tree_v2"})
                    split = True
            if split:
                self.local.active_splits.add(key)
                try:
                    result = self.split_writer(model, prompt, data, validator, slot)
                finally:
                    self.local.active_splits.remove(key)
            raw = result[0] if validator else result
            retained = dict(raw, items=[dict(i, fact_ids=[stable[h] for h in i["fact_ids"]]) for i in raw["items"]])
            with self.service.store.batch():
                self.repo.save_material(key, "summary", self.local.project_id, self.request,
                    scope, self.writing_spec,
                    {"output": retained, "writer_revision": WRITER_REVISION}, getattr(self.local, "dependencies", []) + getattr(self.local, "summary_keys", []))
                self.repo.finish_step(key, stage, key, self.local.project_id, key)
            self.local.summary_keys.append(key)
            return result
        except ReportError as error:
            self.repo.finish_step(key, stage, key, self.local.project_id, error=error)
            raise

    def _extract_packet(self, packet, base, sources, fingerprint):
        mandatory = "required_spans_v2" in fingerprint
        key = material_key("packet", [packet, sources, self.extraction_spec] + (["required_spans_v2"] if mandatory else []))
        self.local.packet_keys.append(key)
        if mandatory:
            cached = self.repo.material(key)
            if cached is not None:
                self.repo.finish_step(key, "extract", key, self.local.project_id, key, reused=True)
                return cached["facts"]
        self.repo.begin_step(key, "extract", key, self.local.project_id)
        try:
            result = super()._extract_packet(packet, base, sources, fingerprint)
            if mandatory:
                from didwhat.report_fact_refinement import require_coverage
                require_coverage(result, [(e["source_id"], e["seq"], e["content_version"],
                    e["content_offset"], len(e["content"])) for e in packet["evidence"]])
            with self.service.store.batch():
                self.repo.save_material(key, "packet", self.local.project_id, self.request, {}, self.extraction_spec, {"facts": result},
                    [material_key("evidence", [e["source_id"], e["seq"], e.get("content_version")]) for e in packet["evidence"]])
                self.repo.finish_step(key, "extract", key, self.local.project_id, key)
            return result
        except ReportError as error:
            self.repo.finish_step(key, "extract", key, self.local.project_id, error=error)
            raise

    def extract_session(self, project, session, day, request, *, allow_parallel=False):
        unit = self.plan["units"][project["project_id"], day, session["uid"]]
        context = dict(project, project_name=project["project_id"])
        key = fact_unit_key(unit, session, project["project_id"], day, request, self.extraction_spec)
        with self._lock:
            self.stats["fact_units"] += 1
        cached = self.repo.material(key)
        if cached is not None:
            with self._lock:
                self.stats["cache_hits"] += cached["packet_count"]
                self.stats["fact_unit_hits"] += 1
            self.repo.finish_step(key, "facts", key, project["project_id"], key, reused=True)
            self.local.dependencies.append(key)
            return cached["facts"]
        self.repo.begin_step(key, "facts", key, project["project_id"])
        self.local.packet_keys = []
        result = super().extract_session(context, session, day, request, allow_parallel=False)
        packets = list(self.local.packet_keys)
        with self.service.store.batch():
            self.repo.save_material(key, "facts", project["project_id"], dict(request, date_from=day, date_to=day),
                unit, self.extraction_spec, {"facts": result, "packet_count": len(packets)}, packets)
            self.repo.finish_step(key, "facts", key, project["project_id"], key)
        self.local.dependencies.append(key)
        return result

    def _extract_day_sessions(self, project, sessions, day_text, request):
        from didwhat.report_v2_extraction import extract_sessions
        return extract_sessions(self, project, sessions, day_text, request)

    def write_project(self, project, facts, request, instruction=""):
        from didwhat.report_writer_v2 import synthesize
        return synthesize(self, project, facts, request, instruction)

    def validate_writer_item(self, item, facts):
        from didwhat.report_fact_policy import validate_current_completion
        validate_current_completion(item, facts, self.local.writer_all_facts if self.local.writer_stage == "write" else facts)

    def validate_writer_coverage(self, output, allowed):
        used = {i for item in output["items"] for i in item["fact_ids"]}
        if allowed - used:
            error = ReportError("unaccounted_facts", "Writer omitted input facts without accounting for them; merge their IDs into supported items.", 502)
            error.repair_hint = "未被引用或归并的 fact_ids：" + ", ".join(sorted(allowed - used))
            raise error

    def project_scope(self, project):
        return project_scope(self.service, self.request, self.plan, self.snapshots, project)

    def matching_snapshot(self, project, day, value, snapshots):
        snapshot = next((s for s in snapshots if s["input_manifest"] == value["manifest"]), None)
        legacy = [s for s in snapshots if (s["input_manifest"] or {}).get("version") == 1]
        if snapshot is None and legacy:
            scoped = dict(self.request, date_from=day, date_to=day, project_ids=[project["project_id"]], notes=[], excluded_project_ids=[])
            old = legacy_semantic_manifest(self.service, scoped, True, groups={project["project_id"]: dict(project, sessions=value["sessions"])})
            snapshot = next((s for s in legacy if s["input_manifest"] == old), None)
        return snapshot

    def _facts_for_days(self, project, days, candidates):
        pid, facts = project["project_id"], []
        for day, value in sorted(days.items()):
            sessions, manifest = value["sessions"], value["manifest"]
            with self._lock:
                self.day_manifests[pid + ":" + day] = manifest
            snapshots = [s for s in candidates if s["date_from"] == day]
            snapshot = self.matching_snapshot(project, day, value, snapshots)
            if snapshot:
                facts.extend(snapshot_facts(snapshot))
                self.local.dependencies.append(f"snapshot:{snapshot['snapshot_id']}:{snapshot['revision']}")
                with self._lock:
                    self.stats["snapshot_hits"] += 1
                    self.snapshot_inputs.append([snapshot["snapshot_id"], snapshot["revision"]])
                    self.state["session_current"] += len(sessions)
                self.update()
            else:
                current = self._extract_day_sessions(project, sessions, day, self.request)
                for previous in snapshots:
                    manual = [f for f in previous["facts"] if f["fact_id"].startswith("manual:")]
                    if human_edited(previous):
                        facts.extend(snapshot_facts(previous))
                        with self._lock:
                            self.snapshot_inputs.append([previous["snapshot_id"], previous["revision"]])
                        old_refs = [ref for f in previous["facts"] for ref in f["references"] if ref["kind"] == "session"]
                        retained = []
                        for fact in current:
                            fresh = [ref for ref in fact["references"] if not any(superseded(ref, old) for old in old_refs)]
                            if not fresh:
                                self.local.decisions.append({"fact_id": fact["fact_id"], "reason": "superseded_by_confirmed_edit",
                                    "snapshot_id": previous["snapshot_id"], "snapshot_revision": previous["revision"], "date": day})
                            elif len(fresh) != len(fact["references"]):
                                from didwhat.report_fact_refinement import refine_new_references
                                retained.extend(refine_new_references(self, project, day, fact, fresh, previous))
                            else:
                                retained.append(fact)
                        current = retained
                        continue
                    for fact in manual:
                        if fact["fact_id"] not in {f["fact_id"] for f in facts}:
                            facts.append(dict(fact, references=[dict(ref, snapshot_id=previous["snapshot_id"], snapshot_revision=previous["revision"]) for ref in fact["references"]]))
                    if manual:
                        with self._lock:
                            self.snapshot_inputs.append([previous["snapshot_id"], previous["revision"]])
                facts.extend(current)
        return facts

    def _project_facts(self, project):
        from didwhat.report_summaries import SummaryCache, weekly_buckets
        pid, facts = project["project_id"], []
        days = self.plan["days"][pid]
        candidates = [s for s in self.snapshots if self.service.store.canonical_project_id(s["project_id"]) == pid
            and s["snapshot_id"] not in self.skipped_snapshots]
        for snapshot in candidates:
            day = snapshot["date_from"]
            days.setdefault(day, {"sessions": [], "manifest": empty_day_manifest(self.request, pid, day)})
        if self.request["date_from"] == self.request["date_to"]:
            day = self.request["date_from"]
            days.setdefault(day, {"sessions": [], "manifest": empty_day_manifest(self.request, pid, day)})
        summaries = SummaryCache(self)
        for bucket in weekly_buckets(days):
            key, scope, units = summaries.identity(project, bucket, candidates)
            current = summaries.load(key, project, bucket)
            if current is None:
                current = self._facts_for_days(project, bucket, candidates)
                summaries.save(key, scope, units, project, bucket, current, candidates)
            facts.extend(current)
        for note in self.request["notes"]:
            if self.service.store.canonical_project_id(note["project_id"]) == pid:
                key = material_key("manual", [pid, self.request["date_from"], self.request["date_to"], note["text"]])
                facts.append({"fact_id": key, "title": "离线工作备注", "work": note["text"], "result": "", "difficulty": "", "modules": [], "status": "user_reported",
                    "references": [{"kind": "manual", "evidence_id": key, "quote": note["text"], "date_from": self.request["date_from"], "date_to": self.request["date_to"]}]})
        return list({f["fact_id"]: f for f in facts}.values())

    def _process_project(self, project):
        pid = project["project_id"]
        self.local.project_id = pid
        self.local.dependencies = []
        self.local.decisions = []
        scope = self.project_scope(project)
        input_key = material_key("input", scope)
        draft_key = material_key("draft", [scope, self.extraction_spec, self.writing_spec])
        policy_key = material_key("draft", [scope, self.extraction_spec, self.writing_spec, POLICY_REVISION])
        candidates = [s for s in self.snapshots if self.service.store.canonical_project_id(s["project_id"]) == pid]
        selected = self.request.get("_resume_project_ids")
        rewrite_requested = self.request.get("_rewrite_all") and (selected is None or pid in selected)
        try:
            self.check_dispatch()
            self.check_snapshot_scope()
            cached, cached_key = None, draft_key
            if self.request.get("_resume_of") and not rewrite_requested:
                cached_key, cached = self.repo.resume_result(self.job["progress"].get("chain_id", self.job["job_id"]), pid, input_key, candidates)
            if cached is None:
                cached, cached_key = self.repo.material(policy_key), policy_key
            if cached is None:
                previous = self.repo.material(material_key("draft_verified", [draft_key, POLICY_REVISION])) or self.repo.material(draft_key)
                if previous is not None and compatible_draft(previous, candidates):
                    cached = previous
                    cached_key = material_key("draft_verified", [draft_key, POLICY_REVISION]) if previous.get("origin_key") else draft_key
            draft_key = policy_key
            if cached is not None and not rewrite_requested:
                from didwhat.report_writer_v2 import refresh_cached_groups
                result, histories = refresh_cached_groups(self, cached["project"], self.request)
                if cached.get("policy_revision") != POLICY_REVISION or histories:
                    verified = material_key("draft_verified", [cached_key, POLICY_REVISION])
                    self.repo.save_material(verified, "draft", pid, self.request, scope,
                        {"policy_revision": POLICY_REVISION, "origin": cached_key},
                        dict(cached, project=result, policy_revision=POLICY_REVISION, origin_key=cached_key), [cached_key] + histories)
                    cached_key = verified
                with self._lock:
                    self.stats["writing_cache_hits"] += 1
                    self.stats["cache_hits"] += cached["extraction_packets"]
                    self.stats["snapshot_hits"] += len(cached["snapshot_inputs"])
                    self.day_manifests.update(cached["day_manifests"])
                    self.snapshot_inputs.extend(cached["snapshot_inputs"])
                with self.service.store.batch():
                    self.repo.finish_step(draft_key, "project", input_key, pid, cached_key, reused=True)
                    self.repo.project_result(project, input_key, "written", cached_key)
                self.update()
                return result
            self.check_retry_selection()
            self.repo.begin_step(draft_key, "project", input_key, pid)
            facts = self._project_facts(project)
            if not facts:
                state = "material_gap" if project["evidence_incomplete"] or project["undated_message_count"] else "no_facts"
                self.repo.project_result(project, input_key, state)
                self.repo.finish_step(draft_key, "project", input_key, pid)
                self.update()
                return None
            result = self.write_project(project, facts, self.request)
            result["fact_decisions"] = self.local.decisions
            result["review_issues"] = [i for i in self.review_issues if i["project_id"] == pid]
            result["models"] = {"extraction": self.extraction_spec, "writing": self.writing_spec}
            result["fact_coverage"] = [{"fact_id": f["fact_id"], "reason": "referenced_or_merged" if any(f["fact_id"] in i["fact_ids"] for i in result["items"]) else "not_referenced"} for f in facts]
            with self._lock:
                manifests = {key: value for key, value in self.day_manifests.items() if key.startswith(pid + ":")}
                snapshot_ids = {s["snapshot_id"] for s in self.snapshots if self.service.store.canonical_project_id(s["project_id"]) == pid}
                inputs = [s for s in self.snapshot_inputs if s[0] in snapshot_ids]
            packets = sum(self.repo.material(dep)["packet_count"] for dep in self.local.dependencies if dep.startswith("period:"))
            with self.service.store.batch():
                self.repo.save_material(draft_key, "draft", pid, self.request, scope, self.writing_spec,
                    {"project": result, "extraction_packets": packets, "day_manifests": manifests, "snapshot_inputs": inputs,
                        "policy_revision": POLICY_REVISION}, self.local.dependencies + self.local.summary_keys)
                self.repo.finish_step(draft_key, "project", input_key, pid, draft_key)
                self.repo.project_result(project, input_key, "written", draft_key)
            self.update()
            return result
        except ReportError as error:
            with self._lock:
                if global_error(error):
                    self.errors.insert(0, error)
                    self.stop_dispatch.set()
                else:
                    self.errors.append(error)
            if error.code not in {"cancelled", "worker_lease_lost", "interrupted"}:
                self.repo.project_result(project, input_key, "failed", error=error)
                self.repo.finish_step(draft_key, "project", input_key, pid, error=error)
            return None

    def initialize(self, request):
        self.request = request
        with self.service.store.connection() as conn:
            self.snapshots = self.repo.candidate_snapshots(request)
            self.registry = sorted([[s["snapshot_id"], s["revision"]] for s in self.snapshots])
            groups, self.manifest = capture_input(self.service, request)
            self.groups = groups
            revisions = {r[0]: r for p in self.manifest["projects"] for r in p["inputs"]}
            for project in groups.values():
                for session in project["sessions"]:
                    session["expected_revision"] = revisions[session["uid"]]
            self.plan = indexed_plan(self.service, request, groups)
            if self.plan["execution_corrections"]:
                from didwhat.report_input import source_versions
                self.manifest["source_versions"] = source_versions(conn, request,
                    [r[0] for p in self.manifest["projects"] for r in p["inputs"]])
        # Recheck confirmation state from the captured index even on draft/summary hits.
        # These are project/date/revision issues, not cached task-wide warning strings.
        self.skipped_snapshots = set()
        for snapshot in self.snapshots:
            pid, day = self.service.store.canonical_project_id(snapshot["project_id"]), snapshot["date_from"]
            value = self.plan["days"][pid].get(day, {"sessions": [], "manifest": empty_day_manifest(request, pid, day)})
            if not human_edited(snapshot):
                continue
            if excluded_snapshot_day(self.service.store, snapshot, value, self.manifest):
                self.skipped_snapshots.add(snapshot["snapshot_id"])
                self.review_issues.append({"code": "snapshot_empty_day_skipped", "project_id": pid, "date": day,
                    "snapshot_id": snapshot["snapshot_id"], "snapshot_revision": snapshot["revision"]})
                self.warnings.append(f"{day} 的 {groups[pid]['project_name']} 已无纳入会话，本次跳过旧人工快照，历史改稿保留。")
                continue
            preserved = snapshot_scope_preserved(snapshot, value["manifest"])
            if not preserved or self.matching_snapshot(groups[pid], day, value, [snapshot]) is None:
                self.review_issues.append({"code": "manual_snapshot_reconfirmation" if preserved else "snapshot_scope_changed", "project_id": pid, "date": day,
                    "snapshot_id": snapshot["snapshot_id"], "snapshot_revision": snapshot["revision"]})
                self.warnings.append(day + (" 的手动快照内容需重新确认，已保留历史版本" if preserved else
                    " 的人工快照范围已收缩，需按当前会话重新确认；历史改稿不发送"))
        expected = request.get("expected_input_revision")
        if expected is not None and sorted(r for p in self.manifest["projects"] for r in p["inputs"]) != sorted(expected):
            raise ReportError("stale_input", "Selection changed while queued; reload before generating.", 409)
        self.repo.initialize_projects(groups.values())
        self.single_project = len(groups) == 1
        self.stats["active_project_days"] = self.plan["active_project_days"]
        self.update(stage="prepare", session_total=sum(len(value["sessions"]) for days in self.plan["days"].values() for value in days.values()))
        order = {self.service.store.canonical_project_id(i): n for n, i in enumerate(request["project_order"])}
        if set(order) - set(groups):
            raise ReportError("invalid_project_order", "Project order contains a project outside this report.")
        return groups, order

    def prepare_project(self, project):
        self.local.project_id = project["project_id"]
        self.local.dependencies = []
        self.local.decisions = []
        scope = self.project_scope(project)
        key = material_key("prepare", [scope, self.extraction_spec, POLICY_REVISION])
        try:
            self.check_dispatch()
            self.check_snapshot_scope()
            if self.repo.material(key) is not None:
                self.repo.finish_step(key, "prepare", key, project["project_id"], key, reused=True)
                self.repo.project_result(project, key, "prepared", key)
                return
            self.check_retry_selection()
            self.repo.begin_step(key, "prepare", key, project["project_id"])
            self._project_facts(project)
            with self.service.store.batch():
                self.repo.save_material(key, "prepared", project["project_id"], self.request, scope, self.extraction_spec,
                    {"prepared": True}, self.local.dependencies)
                self.repo.finish_step(key, "prepare", key, project["project_id"], key)
                self.repo.project_result(project, key, "prepared", key)
            self.update(stage="prepare")
        except ReportError as error:
            self.errors.append(error)
            self.repo.project_result(project, key, "failed", error=error)
            if global_error(error):
                self.stop_dispatch.set()

    def prepare(self, request):
        groups, _ = self.initialize(request)
        self.run_projects(groups, self.prepare_project)
        if self.errors:
            raise self.errors[0]
        return {"preprocessed": True, "request": request, "period_manifest": self.plan["period_manifest"],
            "snapshot_registry": sorted([[s["snapshot_id"], s["revision"]] for s in self.snapshots]), "statistics": self.stats}

    def run_projects(self, groups, process):
        output, candidates = [], iter(groups.values())
        concurrency = 1 if self.single_project else self.settings.get("concurrency", 1)
        if concurrency == 1:
            for project in candidates:
                result = process(project)
                if result:
                    output.append(result)
                if self.stop_dispatch.is_set():
                    break
        else:
            with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="didwhat-project") as pool:
                pending = {}
                def run_project(project):
                    with self.service.store.reuse_connection():
                        return process(project)
                def fill():
                    while len(pending) < min(concurrency, self.dispatch_limit) and not self.stop_dispatch.is_set():
                        project = next(candidates, None)
                        if project is None:
                            break
                        pending[pool.submit(run_project, project)] = project
                fill()
                while pending:
                    completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in completed:
                        pending.pop(future)
                        result = future.result()
                        if result:
                            output.append(result)
                    fill()
        return output

    def run(self, request):
        groups, order = self.initialize(request)
        output = self.run_projects(groups, self._process_project)
        if self.errors:
            raise self.errors[0]
        self.local.project_id = None
        self.check_dispatch()
        if not output:
            raise ReportError("no_reportable_evidence", "No dated reportable facts were found; add an offline project note or select other work.")
        output.sort(key=lambda p: (order.get(p["project_id"], len(order)), -p["priority"], p["project_name"], p["project_id"]))
        incomplete = bool(self.manifest["source_sync_errors"]) or any(p["incomplete"] or p["undated_count"] for p in self.manifest["projects"])
        if self.manifest["source_sync_errors"]:
            self.warnings.append("生成时部分来源同步未完成，已按已提交证据成稿：" + ", ".join(self.manifest["source_sync_errors"]))
        undated = sum(p["undated_count"] for p in self.manifest["projects"])
        if undated:
            self.warnings.append(f"已跳过 {undated} 条未注明活动日期的材料，原文保留供核对")
        if any(p["incomplete"] for p in self.manifest["projects"]):
            self.warnings.append("部分会话原文不完整，已列入待补充素材")
        public_request = {key: value for key, value in request.items() if not key.startswith("_")}
        report = {key: request[key] for key in ("report_type", "date_from", "date_to", "timezone", "style")}
        report.update(request=public_request, input_manifest=self.manifest, period_manifest=self.plan["period_manifest"], day_manifests=self.day_manifests,
            projects=output, input_complete=not incomplete, warnings=list(dict.fromkeys(self.warnings)), evidence_issues=evidence_issues(groups.values()),
            review_issues=self.review_issues,
            snapshot_inputs=sorted({tuple(s) for s in self.snapshot_inputs}), snapshot_registry=self.registry,
            project_outcomes=self.repo.project_outcomes(self.job["job_id"]),
            generation={"engine": 2, "extraction_prompt": EXTRACTION_VERSION, "writing_prompt": WRITING_VERSION,
                "execution_revision": EXECUTION_REVISION,
                "policy_revision": POLICY_REVISION,
                "protocol": self.settings["protocol"], "extraction_model": self.settings["extraction_model"], "writing_model": self.settings["writing_model"],
                **self.stats, "responses": self.responses})
        report["content_md"] = render_report(report)
        self.update(stage="save")
        return report
