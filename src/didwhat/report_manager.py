from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import date
from functools import lru_cache

from didwhat.generation import GenerationPipeline, identity_manifest, project_filters, render_report, snapshot_facts
from didwhat.llm_provider import LLMProvider
from didwhat.report_credentials import (
    delete_stored_credential,
    derive_key_ref,
    describe_credential,
    resolve_api_key,
    set_stored_credential,
)
from didwhat.report_models import (
    ReportError,
    local_now,
    normalize_provider_entry,
    normalize_request,
    normalize_settings,
    require_provider,
    resolve_slot_settings,
    synthesize_legacy_provider,
)
from didwhat.report_providers import probe_provider_models
from didwhat.report_repository import ReportRepository
from didwhat.report_freshness import semantic_manifest
from didwhat.report_models import json_text
from didwhat.report_prompts import WRITING_VERSION
from didwhat.report_heartbeat import GenerationHeartbeat
from didwhat.report_recovery import sync_manifest
from didwhat.report_repository import now_ms


TERMINAL_STATES = {"succeeded", "failed", "cancelled", "interrupted"}


class ReportManager:
    """One durable generation/scheduling owner shared by every service entry point."""
    def __init__(self, service):
        self.service = service
        self.repo = ReportRepository(service.store)
        self.provider_factory = LLMProvider
        self.owner = uuid.uuid4().hex
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._guard = threading.Lock()
        self._execution = threading.Lock()
        self._thread = None
        self._active = None
        self._resume_destinations = {}
        self.lease_ttl_ms = 120000  # Live work renews every five seconds; crashed ownership expires within two minutes.
        self._period_cache = lru_cache(maxsize=128)(self._compute_period)

    def _compute_period(self, request_json, identity_json, confirmed, version):
        return json_text(semantic_manifest(self.service, json.loads(request_json), confirmed, version=version))

    def _period(self, request, confirmed=False, version=2):
        identity = identity_manifest(self.service, request)
        identity["snapshot_registry"] = self.repo.snapshot_registry(request)
        return json.loads(self._period_cache(json_text(request), json_text(identity), confirmed, version))

    def _check_fresh(self, report):
        identity = None
        unchanged = False
        if report.get("generation", {}).get("engine") == 2:
            from didwhat.report_fact_policy import POLICY_REVISION, compatible_draft
            if report["generation"].get("policy_revision") != POLICY_REVISION and any(not compatible_draft(
                    {"project": project, "snapshot_inputs": report.get("snapshot_registry", report.get("snapshot_inputs", []))}) for project in report["projects"]):
                raise ReportError("stale_report_policy", "旧稿的人工决定或时间线需重新核验；历史正文仍可阅读和编辑。", 409)
            from didwhat.report_execution import EXECUTION_REVISION
            identity = identity_manifest(self.service, report["request"])
            previous = {p["project_id"]: p["inputs"] for p in report["input_manifest"]["projects"]}
            current = {p["project_id"]: p["inputs"] for p in identity["projects"]}
            # Older V2 drafts must verify execution envelopes before the revision
            # shortcut can authorize reading, confirmation or rewriting.
            unchanged = (report["generation"].get("execution_revision") == EXECUTION_REVISION
                and previous == current and report["input_manifest"].get("source_versions") == identity["source_versions"])
        if not report.get("period_manifest") or not unchanged and self._period(report["request"], version=report["period_manifest"].get("version", 1)) != report["period_manifest"]:
            raise ReportError("stale_input", "Reporting-period evidence or project selection changed; generate a current draft.", 409)
        if self.repo.snapshot_registry(report["request"]) != report.get("snapshot_registry", []):
            raise ReportError("stale_snapshot", "Confirmed daily material changed; regenerate the weekly report.", 409)
        for snapshot_id, revision in report.get("snapshot_inputs", []):
            if self.repo.snapshot(snapshot_id)["revision"] != revision:
                raise ReportError("stale_snapshot", "A confirmed daily snapshot changed; regenerate the weekly report.", 409)
        return identity

    def _check_commit(self, report):
        identity = self._check_fresh(report) or identity_manifest(self.service, report["request"])
        current = {p["project_id"]: p["project_name"] for p in identity["projects"]}
        if any(current.get(p["project_id"]) != p["project_name"] for p in report["input_manifest"]["projects"]):
            raise ReportError("stale_input", "Project display context changed during writing; continue after reviewing the changed project.", 409)

    def _check_simplify_commit(self, report_id, job):
        report = self.repo.report(report_id)
        if report["revision"] != job["request"]["expected_revision"]:
            raise ReportError("revision_conflict", "Report changed while simplifying; reload and retry.", 409)

    def _data_dir(self):
        return getattr(getattr(self.service, "config", None), "data_dir", None)

    def settings(self):
        raw = self.repo.settings()
        return normalize_settings(self.service.config.report_settings if raw is None else raw)

    def _effective_providers_map(self, value: dict) -> tuple[dict, str, str, bool]:
        """Return (providers_map, extraction_provider, writing_provider, is_synthesized)."""
        if value.get("providers"):
            return dict(value["providers"]), value.get("extraction_provider", ""), value.get("writing_provider", ""), False
        legacy = synthesize_legacy_provider(value)
        if not legacy:
            return {}, "", "", False
        pid, entry = legacy
        return {pid: entry}, pid if value.get("extraction_model") else "", pid if value.get("writing_model") else "", True

    def _provider_statuses(self, providers: dict) -> dict:
        data_dir = self._data_dir()
        return {pid: describe_credential(pcfg, data_dir=data_dir) for pid, pcfg in providers.items()}

    def public_settings(self):
        data_dir = self._data_dir()
        try:
            value = self.settings()
            providers_map, ext_pid, wrt_pid, synthesized = self._effective_providers_map(value)
            present = bool(resolve_api_key(resolve_slot_settings(value, "writing"), data_dir=data_dir))
            require_provider(value, data_dir=data_dir)
            return dict(
                value,
                key_present=present,
                ready=True,
                configuration_error=None,
                provider_statuses=self._provider_statuses(providers_map),
                effective_providers=providers_map,
                effective_extraction_provider=ext_pid,
                effective_writing_provider=wrt_pid,
                providers_synthesized=synthesized,
            )
        except ReportError as exc:
            try:
                value = self.settings()
            except ReportError:
                value = normalize_settings({})
            providers_map, ext_pid, wrt_pid, synthesized = self._effective_providers_map(value)
            return dict(
                value,
                key_present=locals().get("present", False),
                ready=False,
                configuration_error=str(exc),
                provider_statuses=self._provider_statuses(providers_map),
                effective_providers=providers_map,
                effective_extraction_provider=ext_pid,
                effective_writing_provider=wrt_pid,
                providers_synthesized=synthesized,
            )

    def list_providers(self):
        value = self.settings()
        providers_map, ext_pid, wrt_pid, synthesized = self._effective_providers_map(value)
        statuses = self._provider_statuses(providers_map)
        items = []
        for pid, pcfg in providers_map.items():
            active_slots = []
            if ext_pid == pid:
                active_slots.append("extraction")
            if wrt_pid == pid:
                active_slots.append("writing")
            items.append(dict(pcfg, id=pid, credential_status=statuses[pid], active_slots=active_slots, is_legacy=synthesized))
        return {
            "providers": items,
            "extraction_provider": ext_pid,
            "extraction_model": value["extraction_model"],
            "writing_provider": wrt_pid,
            "writing_model": value["writing_model"],
            "allow_outbound": value["allow_outbound"],
        }

    def _materialize_providers(self, current: dict) -> dict:
        updated = dict(current)
        if not updated.get("providers"):
            legacy = synthesize_legacy_provider(updated)
            if legacy:
                pid, entry = legacy
                updated["providers"] = {pid: entry}
                if updated.get("extraction_model") and not updated.get("extraction_provider"):
                    updated["extraction_provider"] = pid
                if updated.get("writing_model") and not updated.get("writing_provider"):
                    updated["writing_provider"] = pid
            else:
                updated["providers"] = {}
        else:
            updated["providers"] = dict(updated["providers"])
        return updated

    def upsert_provider(self, provider_id: str, config: dict, *, api_key: str | None = None, clear_api_key: bool = False, set_active: str | None = None):
        data_dir = self._data_dir()
        current = self._materialize_providers(self.settings())
        payload = dict(config)
        if not payload.get("api_key_env") and payload.get("credential_source", "didwhat_credentials") == "didwhat_credentials":
            if api_key is not None and api_key.strip():
                payload["api_key_env"] = derive_key_ref(provider_id)
            elif provider_id in current["providers"] and current["providers"][provider_id].get("api_key_env"):
                payload["api_key_env"] = current["providers"][provider_id]["api_key_env"]
            else:
                payload["api_key_env"] = derive_key_ref(provider_id)
        normalized_entry = normalize_provider_entry(provider_id, payload)
        if api_key is not None and api_key.strip():
            if not normalized_entry["api_key_env"]:
                raise ReportError("invalid_settings", "Specify an api_key_env reference name to store an API key.")
            set_stored_credential(normalized_entry["api_key_env"], api_key, data_dir=data_dir)
        elif clear_api_key and normalized_entry["api_key_env"]:
            delete_stored_credential(normalized_entry["api_key_env"], data_dir=data_dir)

        current["providers"][provider_id] = normalized_entry
        if set_active in ("both", "extraction", "writing"):
            first_model = normalized_entry["models"][0]["id"] if normalized_entry["models"] else ""
            if set_active in ("both", "extraction"):
                current["extraction_provider"] = provider_id
                if first_model:
                    current["extraction_model"] = first_model
            if set_active in ("both", "writing"):
                current["writing_provider"] = provider_id
                if first_model:
                    current["writing_model"] = first_model
        return self.configure(current)

    def delete_provider(self, provider_id: str):
        current = self._materialize_providers(self.settings())
        if provider_id not in current["providers"]:
            raise ReportError("provider_not_found", f"Provider '{provider_id}' does not exist.", 404)
        del current["providers"][provider_id]
        if current.get("extraction_provider") == provider_id:
            current["extraction_provider"] = ""
            current["extraction_model"] = ""
        if current.get("writing_provider") == provider_id:
            current["writing_provider"] = ""
            current["writing_model"] = ""
        return self.configure(current)

    def select_active_models(self, *, extraction_provider: str | None = None, extraction_model: str | None = None,
                             writing_provider: str | None = None, writing_model: str | None = None):
        current = self._materialize_providers(self.settings())
        providers = current["providers"]
        for slot, pid, mid in (
            ("extraction", extraction_provider, extraction_model),
            ("writing", writing_provider, writing_model),
        ):
            if pid is not None:
                if pid and pid not in providers:
                    raise ReportError("provider_not_found", f"Provider '{pid}' does not exist.", 404)
                current[f"{slot}_provider"] = pid
                if mid is None and pid:
                    models = providers[pid].get("models") or []
                    if models and current.get(f"{slot}_model") not in {m["id"] for m in models}:
                        current[f"{slot}_model"] = models[0]["id"]
            if mid is not None:
                current[f"{slot}_model"] = mid.strip()
        return self.configure(current)

    def probe_models(self, request: dict):
        data_dir = self._data_dir()
        provider_id = request.get("provider_id")
        override_key = request.get("api_key")
        if provider_id and not request.get("base_url"):
            current = self._materialize_providers(self.settings())
            if provider_id not in current["providers"]:
                raise ReportError("provider_not_found", f"Provider '{provider_id}' does not exist.", 404)
            cfg = dict(current["providers"][provider_id])
        else:
            cfg = {
                "protocol": request.get("protocol", "openai"),
                "base_url": request.get("base_url", ""),
                "credential_source": request.get("credential_source", "didwhat_credentials"),
                "api_key_env": request.get("api_key_env") or (derive_key_ref(provider_id) if provider_id else ""),
                "dsh_home": request.get("dsh_home", ""),
                "anthropic_version": request.get("anthropic_version", "2023-06-01"),
            }
            if provider_id and not request.get("api_key_env"):
                current = self._materialize_providers(self.settings())
                existing = current["providers"].get(provider_id)
                if existing and existing.get("api_key_env"):
                    cfg["api_key_env"] = existing["api_key_env"]
        models = probe_provider_models(cfg, data_dir=data_dir, override_api_key=override_key)
        return {"models": models}

    def configure(self, raw):
        value = normalize_settings(raw)
        if value["schedule"]["enabled"] or any(value["preprocessing"][n] for n in ("after_sync", "idle", "daily_summary", "weekly_summary", "history_backfill")):
            require_provider(value, data_dir=self._data_dir())
        self.repo.save_settings(value)
        self._preprocess_next_at = 0
        self._wake.set()
        return self.public_settings()

    def test_provider(self, slot="writing", provider_id: str | None = None, model_id: str | None = None):
        data_dir = self._data_dir()
        settings = self.settings()
        if provider_id:
            current = self._materialize_providers(settings)
            if provider_id not in current["providers"]:
                raise ReportError("provider_not_found", f"Provider '{provider_id}' does not exist.", 404)
            provider_cfg = current["providers"][provider_id]
            target_model = (model_id or "").strip() or (provider_cfg["models"][0]["id"] if provider_cfg["models"] else "")
            if not target_model:
                raise ReportError("provider_not_configured", f"Add at least one model to provider '{provider_id}' before testing.")
            slot_settings = dict(settings)
            for key in ("protocol", "base_url", "api_key_env", "credential_source", "dsh_home", "openai_token_parameter", "anthropic_version"):
                slot_settings[key] = provider_cfg[key]
            slot_settings["extraction_model"] = target_model
            slot_settings["writing_model"] = target_model
            slot_settings["providers"] = {}
            slot_settings["extraction_provider"] = ""
            slot_settings["writing_provider"] = ""
            require_provider(slot_settings, data_dir=data_dir)
        else:
            if slot not in ("writing", "extraction"):
                raise ReportError("invalid_request", "Choose writing or extraction model slot.")
            require_provider(settings, data_dir=data_dir)
            slot_settings = resolve_slot_settings(settings, slot)
            target_model = settings[slot + "_model"]
        started_ms, started = now_ms(), time.monotonic()
        result, failure = None, None
        try:
            provider = self.provider_factory(slot_settings)
            if hasattr(provider, "data_dir") and getattr(provider, "data_dir", None) is None:
                provider.data_dir = data_dir
            result = provider.complete(target_model,
                'Return only the JSON object {"ok":true}.', {"task": "DidWhat connectivity test; no private session data"}, output_tokens=256)
        except BaseException as exc:
            failure = exc
            raise
        finally:
            from didwhat.usage_metrics import normalize_usage
            response = result or getattr(failure, "provider_response", {})
            self._record_model_usage(dict(timestamp_ms=started_ms, model=target_model, actual_model=response.get("model"),
                stage="test", project_id=None, project_name="模型连接测试", failed=int(failure is not None),
                error_code=getattr(failure, "code", type(failure).__name__ if failure else None),
                duration_ms=round((time.monotonic() - started) * 1000), origin="call", **normalize_usage(response.get("usage"), slot_settings["protocol"])))
        if result["data"] != {"ok": True}:
            raise ReportError("model_invalid_response", "Connectivity test returned unexpected JSON.", 502)
        return {"ok": True, "requested_model": target_model, "provider_id": provider_id or settings.get(f"{slot}_provider") or None,
            "model": result["model"], "usage": result["usage"]}

    def _record_model_usage(self, values, job_id=None):
        from didwhat.usage_schema import insert_call
        if not isinstance(values["actual_model"], str):
            values["actual_model"] = None
        with self.service.store.batch() as conn:
            insert_call(conn, dict(event_id=uuid.uuid4().hex, job_id=job_id, report_id=None, **values))

    def generate(self, raw, wait=False, work_key=None):
        request = normalize_request(raw)
        if work_key:
            existing = self.repo.replay("generate", request, work_key)
            if existing:
                if wait:
                    return self.wait(existing["job_id"])
                if existing["state"] not in TERMINAL_STATES:
                    self.start(); self._wake.set()
                return existing
        client_request = dict(request)
        settings = self.settings()
        if not settings["engine_v2"] and request["report_type"] not in {"daily", "weekly"}:
            raise ReportError("engine_v2_disabled", "Legacy mode supports daily/weekly reports; enable V2 for longer periods.")
        require_provider(settings, data_dir=self._data_dir())
        current = identity_manifest(self.service, request)
        revisions = sorted(r for p in current["projects"] for r in p["inputs"])
        expected = request["expected_input_revision"]
        if expected is not None:
            selected, excluded = project_filters(self.service, request)
            expected = sorted(r for r in expected if r[2] not in excluded and (selected is None or r[2] in selected))
            if expected != revisions:
                raise ReportError("stale_input", "Selection changed before generation; reload the current evidence.", 409)
        if not request["sync_before"]:
            request["expected_input_revision"] = revisions
        job = self.repo.enqueue("generate", request, settings, work_key, client_request=client_request)
        if wait:
            return self.wait(job["job_id"])
        self.start()
        self._wake.set()
        return job

    def start(self):
        with self._guard:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="didwhat-reports", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        if self._active:
            self.repo.fail(self._active, self.owner, ReportError("interrupted", "Local service stopped; retry explicitly to reuse cached extraction."), "interrupted")
        self.repo.release_lease(self.owner)

    def _loop(self):
        while not self._stop.is_set():
            try:
                from didwhat.report_background import schedule_preprocessing
                schedule_preprocessing(self)
                work = self.repo.has_queued_jobs() or self.repo.has_orphaned_jobs() or self.schedule_due()
                if work and self._run_next():
                    continue
            except ReportError:
                # Invalid optional scheduler settings are shown by public_settings, not used as defaults.
                pass
            self._wake.wait(0.5)
            self._wake.clear()

    def _run_next(self, job_id=None):
        """A manager has one execution path even when its lease owner is shared."""
        if not self._execution.acquire(blocking=False):
            return False
        try:
            if not self.repo.acquire_lease(self.owner, self.lease_ttl_ms):
                return False
            try:
                self.repo.recover_running(self.owner)
                job = self.repo.claim(self.owner, job_id)
                if job is None and job_id is None:
                    self.schedule_once()
                    job = self.repo.claim(self.owner)
                if job is None:
                    return False
                self._execute(job)
                return True
            finally:
                self.repo.release_lease(self.owner)
        finally:
            self._execution.release()

    def wait(self, job_id):
        """CLI waits for its own job; it never takes/cancels an unrelated queued operation."""
        if not self._thread or not self._thread.is_alive():
            self._stop.clear()
        try:
            while True:
                job = self.repo.job(job_id)
                if job["state"] in TERMINAL_STATES:
                    if job["state"] == "succeeded":
                        if job["kind"] == "preprocess":
                            return {"job_id": job_id, "preprocessed": True, "statistics": job["progress"], "report_id": None}
                        return self.get_report(job["report_id"])
                    err = ReportError(job["error"]["code"], job["error"]["message"], 502)
                    err.job_id = job_id
                    raise err
                background = self._thread and self._thread.is_alive()
                runnable = not background and (job["state"] == "queued" or self.repo.has_orphaned_jobs())
                if not runnable or not self._run_next(job_id):
                    time.sleep(0.2)
        except KeyboardInterrupt:
            self.repo.cancel(job_id)
            if not self._thread or not self._thread.is_alive():
                self.repo.fail(job_id, self.owner, ReportError("cancelled", "Generation was cancelled.", 409), "cancelled")
            raise

    def _execute(self, job):
        self._active = job["job_id"]

        def require_active():
            if self._stop.is_set():
                raise ReportError("interrupted", "Local service stopped; retry explicitly.", 409)
            if not self.settings()["allow_outbound"]:
                raise ReportError("outbound_disabled", "Evidence transmission was disabled; generation stopped.", 403)

        def pulse():
            require_active()
            self.repo.heartbeat(job["job_id"], self.owner, self.lease_ttl_ms)

        heartbeat = GenerationHeartbeat(pulse, self.lease_ttl_ms)

        def progress(value):
            heartbeat.check()
            require_active()
            self.repo.progress(job["job_id"], self.owner, value, self.lease_ttl_ms)

        try:
            with heartbeat, self.service.store.reuse_connection():
                progress({"runtime": self.service.get_runtime_info(), "stage": "prepare"})
                report = self._run_job(job, progress)
                heartbeat.check()
                if job["kind"] == "preprocess":
                    self.repo.complete_preprocess(job["job_id"], self.owner, report,
                        lambda: self._check_fresh(dict(report, snapshot_inputs=[])))
                elif job["kind"] == "simplify":
                    self.repo.complete_simplify(job["job_id"], self.owner, report,
                        lambda: self._check_simplify_commit(report, job))
                else:
                    self.repo.complete(job["job_id"], self.owner, report, lambda: self._check_commit(report) if job["kind"] == "generate" else self._check_fresh(report))
        except ReportError as exc:
            if exc.code == "background_yield":
                self.repo.requeue(job["job_id"], self.owner)
                return
            if job["kind"] == "generate" and job["settings"]["engine_v2"] and exc.code in {"stale_input", "stale_snapshot"}:
                from didwhat.report_controls import ReportControls
                ReportControls(self).mark_stale_projects(job["job_id"], exc)
            state = "cancelled" if exc.code == "cancelled" else "interrupted" if exc.code in ("interrupted", "worker_lease_lost", "paused") else "failed"
            self.repo.fail(job["job_id"], self.owner, exc, state)
        except Exception as exc:
            self.repo.fail(job["job_id"], self.owner, ReportError("generation_error", f"Generation stopped with {type(exc).__name__}; inspect local diagnostics and retry explicitly.", 500))
            import logging
            logging.getLogger(__name__).exception("Report generation failed")
        finally:
            self._active = None

    def _run_job(self, job, progress):
        settings = job["settings"]
        require_provider(settings, data_dir=self._data_dir())
        def record_usage(values):
            self._record_model_usage(values, job["job_id"])
        if job["kind"] == "simplify":
            request = job["request"]
            report = self.repo.report(request["report_id"])
            if report["revision"] != request["expected_revision"]:
                raise ReportError("revision_conflict", "Report changed before simplifying; reload and retry.", 409)
            from didwhat.report_simplify import run_simplification
            return run_simplification(self, job, report, settings, progress, record_usage)
        if job["kind"] == "rewrite":
            report = self.repo.report(job["request"]["report_id"])
            if report["revision"] != job["request"]["expected_revision"]:
                raise ReportError("revision_conflict", "Report changed before rewriting; reload and retry.", 409)
            self._check_fresh(report)
            if settings["engine_v2"]:
                from didwhat.report_v2 import V2Pipeline
                from didwhat.report_input import capture_input
                pipeline = V2Pipeline(self.service, self.repo, settings, progress, self.provider_factory, record_usage, job)
                pipeline.request = report["request"]
                pipeline.groups, pipeline.manifest = capture_input(self.service, report["request"])
                pipeline.plan = {"period_manifest": semantic_manifest(self.service, report["request"])}
                pipeline.local.project_id = job["request"]["project_id"]
                pipeline.local.dependencies = []
            else:
                pipeline = GenerationPipeline(self.service, self.repo, settings, progress, self.provider_factory, record_usage)
            project = next(p for p in report["projects"] if p["project_id"] == job["request"]["project_id"])
            with self.service.store.connection() as conn:
                current = conn.execute("SELECT display_name,merged_into FROM projects WHERE project_id=?", (project["project_id"],)).fetchone()
                if current is None or current["merged_into"]:
                    raise ReportError("stale_input", "项目归属已变化；重新选择后再重写。", 409)
                project = dict(project, project_name=current["display_name"])
            facts = []
            for fact in project["facts"]:
                legacy = next((ref for ref in fact["references"] if ref["kind"] == "snapshot" and
                    fact["fact_id"] == f"snapshot:{ref['snapshot_id']}:{ref['snapshot_revision']}"), None)
                facts.extend(snapshot_facts(self.repo.snapshot(legacy["snapshot_id"])) if legacy else [fact])
            from didwhat.report_decisions import human_edited
            if human_edited(project):
                facts.append({"fact_id": f"edit:{report['report_id']}:{report['revision']}:{project['project_id']}",
                    "work": project["content_md"], "status": "user_reported", "references": [{"kind": "manual", "quote": project["content_md"]}]})
            manual = human_edited(project)
            writer_facts = [facts[-1]] if manual else facts
            rewritten = pipeline.write_project(project, writer_facts, report["request"], job["request"]["instruction"])
            if manual:
                rewritten.update(edited=True, facts=facts, manual_decision=project.get("manual_decision") or
                    {"report_id": report["report_id"], "revision": report["revision"], "content_md": project["content_md"]})
            if settings["engine_v2"]:
                rewritten["models"] = dict(project.get("models", {"extraction": {"model": report["generation"]["extraction_model"]}}), writing=pipeline.writing_spec)
            report["projects"] = [rewritten if p["project_id"] == project["project_id"] else p for p in report["projects"]]
            report["generation"].setdefault("rewrites", []).append({"project_id": project["project_id"],
                "instruction": job["request"]["instruction"], **pipeline.stats, "responses": pipeline.responses, "writing_prompt": WRITING_VERSION})
            report["content_md"] = render_report(report)
            return report

        request = dict(job["request"])
        if settings["engine_v2"]:
            from didwhat.report_v2 import V2Pipeline
            pipeline = V2Pipeline(self.service, self.repo, settings, progress, self.provider_factory, record_usage, job)
        else:
            pipeline = GenerationPipeline(self.service, self.repo, settings, progress, self.provider_factory, record_usage)
        if request["sync_before"]:
            checkpoint = job["progress"].get("sync_checkpoint")
            reused = bool(checkpoint and checkpoint["manifest"] == sync_manifest(self.service, request["source"]))
            if reused:
                pipeline.update(stage="prepare", sync_reused=True)
                if request["expected_input_revision"] is None:
                    request["expected_input_revision"] = sorted(r for p in identity_manifest(self.service, request)["projects"] for r in p["inputs"])
            else:
                pipeline.update(stage="sync", sync_reused=False)
                synced = self.service.sync(source_keys=[request["source"]] if request["source"] else None,
                    progress=lambda value: pipeline.update(stage="sync", **value))
                if not synced["ok"]:
                    progress({"sync_checkpoint": None, "sync_errors": [s["source_key"] for s in synced["sources"] if s.get("error")], "stage": "prepare"})
                else:
                    progress({"sync_checkpoint": {"completed_at_ms": now_ms(), "manifest": sync_manifest(self.service, request["source"])}, "stage": "prepare"})
        return pipeline.prepare(request) if job["kind"] == "preprocess" else pipeline.run(request)

    def retry(self, job_id, wait=False, project_ids=None, mode="missing", approve_destination_change=False, expected_destinations=None, *, allow_local_preview=True):
        from didwhat.report_controls import ReportControls
        return ReportControls(self).retry(job_id, wait, project_ids, mode, approve_destination_change, expected_destinations, allow_local_preview=allow_local_preview)

    def get_report(self, report_id):
        report = self.repo.report(report_id)
        try:
            self._check_fresh(report)
            report["stale"] = False
            report.pop("freshness_error", None)
        except ReportError as exc:
            report["stale"] = True
            report["freshness_error"] = {"code": exc.code, "message": str(exc)}
        except (ValueError, sqlite3.Error) as exc:
            report["stale"] = True
            report["freshness_error"] = {"code": "freshness_unavailable",
                "message": f"Current evidence could not be verified ({type(exc).__name__}); the saved draft is available."}
        from didwhat.report_simplify import assemble_simplifications
        report["simplifications"] = assemble_simplifications(report, self.repo.simplifications(report["report_id"]))
        return report

    def update_report(self, report_id, expected_revision, project_contents=None, project_order=None):
        with self.service.store.batch():
            report = self.repo.report(report_id)
            if report["revision"] != expected_revision:
                raise ReportError("revision_conflict", "Report changed; reload before saving.", 409)
            # Manual edits can be retained on a historical/stale draft; they do not refresh its evidence.
            ids = {p["project_id"] for p in report["projects"]}
            contents = project_contents or {}
            if not isinstance(contents, dict) or set(contents) - ids or any(not isinstance(text, str) or not text.strip() or len(text) > 50000 or "\x00" in text for text in contents.values()):
                raise ReportError("invalid_edit", "Use existing project IDs and nonempty Markdown of up to 50,000 characters per project.")
            for project in report["projects"]:
                if project["project_id"] in contents:
                    project["edited"] = project.get("edited", False) or project["content_md"] != contents[project["project_id"]]
                    project["content_md"] = contents[project["project_id"]]
                    if project["edited"]:
                        project["manual_decision"] = {"report_id": report_id, "revision": expected_revision + 1,
                            "content_md": project["content_md"]}
            if project_order is not None:
                if not isinstance(project_order, list) or len(project_order) != len(ids) or set(project_order) != ids:
                    raise ReportError("invalid_project_order", "Include each report project exactly once in project_order.")
                rank = {i: n for n, i in enumerate(project_order)}
                report["projects"].sort(key=lambda p: rank[p["project_id"]])
            report["content_md"] = render_report(report)
            updated = self.repo.update_report(report, expected_revision)
        return self.get_report(updated["report_id"])

    def rewrite(self, report_id, project_id, expected_revision, instruction="", wait=False):
        report = self.get_report(report_id)
        if report["stale"] or report["revision"] != expected_revision:
            raise ReportError("revision_conflict", "Evidence or report changed; reload/regenerate before rewriting.", 409)
        if project_id not in {p["project_id"] for p in report["projects"]}:
            raise ReportError("invalid_project", "Project is not in this report.")
        if not isinstance(instruction, str) or len(instruction) > 2000 or "\x00" in instruction:
            raise ReportError("invalid_instruction", "Rewrite instruction must be text of up to 2,000 characters.")
        settings = self.settings(); require_provider(settings, data_dir=self._data_dir())
        job = self.repo.enqueue("rewrite", {"report_id": report_id, "project_id": project_id, "expected_revision": expected_revision,
            "instruction": instruction.strip() or "更清晰、简洁地表达工作结果和实际难点，保留事实与未完成状态。"}, settings)
        if wait:
            return self.wait(job["job_id"])
        self.start(); self._wake.set()
        return job

    def simplify(self, report_id, expected_revision, level, wait=False):
        from didwhat.report_simplify import level_spec
        level_spec(level)
        report = self.repo.report(report_id)
        if report["revision"] != expected_revision:
            raise ReportError("revision_conflict", "Report changed before simplifying; reload and retry.", 409)
        settings = self.settings(); require_provider(settings, data_dir=self._data_dir())
        job = self.repo.enqueue("simplify", {"report_id": report_id, "expected_revision": expected_revision, "level": level}, settings)
        if wait:
            return self.wait(job["job_id"])
        self.start(); self._wake.set()
        return job

    def save_snapshots(self, report_id, expected_revision, project_ids=None):
        with self.service.store.batch():
            report = self.repo.report(report_id)
            if report["revision"] != expected_revision:
                raise ReportError("revision_conflict", "Report changed; reload before confirming snapshots.", 409)
            if report["report_type"] != "daily":
                raise ReportError("invalid_snapshot", "Confirm a single-day daily report as a daily snapshot.")
            self._check_fresh(report)
            projects = report["projects"]
            if project_ids is not None:
                if not project_ids or set(project_ids) - {p["project_id"] for p in projects} or len(set(project_ids)) != len(project_ids):
                    raise ReportError("invalid_project", "Select distinct projects from this daily report.")
                projects = [p for p in projects if p["project_id"] in project_ids]
            snapshots = [self.repo.save_snapshot(report, p, report["day_manifests"][p["project_id"] + ":" + report["date_from"]]) for p in projects]
        return {"ok": True, "snapshots": snapshots}

    def get_snapshot(self, snapshot_id):
        snapshot = self.repo.snapshot(snapshot_id)
        snapshot["stale"] = not self._snapshot_fresh(snapshot)
        return snapshot

    def _snapshot_fresh(self, snapshot):
        if snapshot["state"] != "confirmed" or not snapshot["input_manifest"]:
            return False
        manifest = snapshot["input_manifest"]
        request = {"date_from": snapshot["date_from"], "date_to": snapshot["date_to"], "timezone": snapshot["timezone"],
            "source": manifest["source"], "search": manifest["search"], "notes": [], "project_ids": [snapshot["project_id"]]}
        try:
            return self._period(request, confirmed=True, version=manifest.get("version", 1)) == manifest
        except ReportError:
            return False

    def list_snapshots(self, date_from=None, date_to=None, project_id=None, timezone=None, limit=50, offset=0):
        for value in (date_from, date_to):
            if value:
                date.fromisoformat(value)
        if date_from and date_to and date_from > date_to:
            raise ReportError("invalid_period", "The start date must not be after the end date.")
        rows, total = self.repo.snapshots(date_from, date_to, project_id, timezone, limit, offset)
        summaries = [{key: row[key] for key in ("snapshot_id", "project_id", "project_name", "date_from", "date_to", "report_type", "timezone", "state", "revision", "confirmed_at_ms", "updated_at_ms")}
            | {"stale": not self._snapshot_fresh(row), "source_uids": row.get("source_uids", [])} for row in rows]
        return {"snapshots": summaries, "total": total, "has_more": offset + len(rows) < total,
            "next_offset": offset + len(rows) if offset + len(rows) < total else None}

    def schedule_due(self, now=None):
        settings = self.settings()
        schedule = settings["schedule"]
        if not schedule["enabled"]:
            return False
        moment = local_now(schedule["timezone"])
        if now is not None:
            moment = now.astimezone(moment.tzinfo)
        key = f"daily:{schedule['timezone']}:{moment.date().isoformat()}"
        return moment.strftime("%H:%M") >= schedule["time"] and self.repo.work_job(key) is None

    def schedule_once(self, now=None):
        settings = self.settings()
        schedule = settings["schedule"]
        if not schedule["enabled"]:
            return {"enabled": False, "due": False, "job": None}
        moment = local_now(schedule["timezone"])
        if now is not None:
            moment = now.astimezone(moment.tzinfo)
        key = f"daily:{schedule['timezone']}:{moment.date().isoformat()}"
        existing = self.repo.work_job(key)
        if existing or moment.strftime("%H:%M") < schedule["time"]:
            return {"enabled": True, "due": False, "job": existing}
        request = normalize_request({"date": moment.date().isoformat(), "timezone": schedule["timezone"], "style": schedule["style"], "sync_before": True})
        job = self.repo.enqueue("generate", request, settings, key)
        return {"enabled": True, "due": True, "job": job}
