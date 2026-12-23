from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, Field

from didwhat.report_models import ReportError


class StrictRequest(BaseModel):
    model_config = {"extra": "forbid"}


class GenerateRequest(StrictRequest):
    date: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    preset: str | None = None
    timezone: str = "local"
    report_type: Literal["daily", "weekly", "monthly", "quarterly", "yearly"] | None = None
    style: Literal["balanced", "tech", "exec"] = "balanced"
    project_ids: list[str] | None = None
    excluded_project_ids: list[str] | None = None
    project_order: list[str] | None = None
    source: str | None = None
    search: str | None = None
    notes: list[dict[str, str]] | None = None
    allow_incomplete: bool = Field(default=False, description="Compatibility flag; coverage gaps no longer block dated evidence.")
    sync_before: bool = False
    expected_input_revision: list[list[Any]] | None = None


class SettingsRequest(StrictRequest):
    settings: dict[str, Any]


class TestRequest(StrictRequest):
    slot: Literal["writing", "extraction"] = "writing"
    provider_id: str | None = None
    model_id: str | None = None


class ProviderUpsertRequest(StrictRequest):
    provider: dict[str, Any]
    api_key: str | None = None
    clear_api_key: bool = False
    set_active: Literal["both", "extraction", "writing"] | None = None


class ProbeModelsRequest(StrictRequest):
    provider_id: str | None = None
    protocol: Literal["openai", "anthropic"] = "openai"
    base_url: str | None = None
    credential_source: Literal["didwhat_credentials", "environment", "dsh_credentials"] = "didwhat_credentials"
    api_key_env: str | None = None
    api_key: str | None = None
    dsh_home: str | None = None
    anthropic_version: str | None = None


class SelectModelsRequest(StrictRequest):
    extraction_provider: str | None = None
    extraction_model: str | None = None
    writing_provider: str | None = None
    writing_model: str | None = None


class EditRequest(StrictRequest):
    expected_revision: int = Field(ge=1, strict=True)
    project_contents: dict[str, str] | None = None
    project_order: list[str] | None = None


class RewriteRequest(StrictRequest):
    project_id: str
    expected_revision: int = Field(ge=1, strict=True)
    instruction: str = Field(default="", max_length=2000)


class SimplifyRequest(StrictRequest):
    expected_revision: int = Field(ge=1, strict=True)
    level: int = Field(ge=1, le=4, strict=True)


class SnapshotRequest(StrictRequest):
    expected_revision: int = Field(ge=1, strict=True)
    project_ids: list[str] | None = None


class RetryRequest(StrictRequest):
    project_ids: list[str] | None = None
    mode: Literal["missing", "all"] = "missing"
    approve_destination_change: bool = False
    expected_destinations: dict[str, dict[str, str]] | None = None


class BacklogCreateRequest(StrictRequest):
    project_name: str
    text: str
    project_id: str | None = None
    work_status: str = "completed"
    source_date: str | None = None
    planned_date: str | None = None
    tags: list[str] | None = None


class BacklogImportRequest(StrictRequest):
    report_id: str
    project_ids: list[str] | None = None


class BacklogUpdateRequest(StrictRequest):
    project_name: str | None = None
    text: str | None = None
    work_status: str | None = None
    reported: bool | None = None
    reported_date: str | None = None
    planned_date: str | None = None
    plan_rationale: str | None = None
    tags: list[str] | None = None


class BacklogBatchRequest(StrictRequest):
    item_ids: list[str]
    reported: bool | None = None
    reported_date: str | None = None
    planned_date: str | None = None
    clear_planned_date: bool = False


class BacklogDeleteRequest(StrictRequest):
    item_ids: list[str]


class BacklogComposeRequest(StrictRequest):
    item_ids: list[str]
    title: str | None = None
    report_date: str | None = None
    mark_reported: bool = False


class BacklogPlanRequest(StrictRequest):
    target_dates: list[str]
    item_ids: list[str] | None = None
    style: Literal["balanced", "tech", "exec"] = "balanced"
    instruction: str = ""
    apply: bool = False


def register_report_routes(app, service):
    def call(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ReportError as exc:
            detail = {"code": exc.code, "message": str(exc)}
            for name in ("conflicts", "missing_ids"):
                if hasattr(exc, name):
                    detail[name] = getattr(exc, name)
            raise HTTPException(exc.status, detail=detail) from exc
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc

    @app.get("/api/report-settings")
    def settings():
        return service.get_report_settings()

    @app.get("/api/report-projects")
    def projects():
        return service.list_report_projects()

    @app.put("/api/report-settings")
    def save_settings(req: SettingsRequest):
        return call(service.configure_reports, req.settings)

    @app.post("/api/report-settings/test")
    def test(req: TestRequest):
        return call(service.test_report_provider, req.slot, req.provider_id, req.model_id)

    @app.get("/api/report-providers")
    def list_providers():
        return call(service.list_report_providers)

    @app.put("/api/report-providers/{provider_id}")
    def upsert_provider(provider_id: str, req: ProviderUpsertRequest):
        return call(
            service.upsert_report_provider,
            provider_id,
            req.provider,
            api_key=req.api_key,
            clear_api_key=req.clear_api_key,
            set_active=req.set_active,
        )

    @app.delete("/api/report-providers/{provider_id}")
    def delete_provider(provider_id: str):
        return call(service.delete_report_provider, provider_id)

    @app.post("/api/report-providers/probe-models")
    def probe_models(req: ProbeModelsRequest):
        return call(service.probe_report_models, req.model_dump(exclude_none=True))

    @app.post("/api/report-providers/select")
    def select_models(req: SelectModelsRequest):
        return call(service.select_report_models, **req.model_dump())

    @app.post("/api/reports/generate", status_code=202)
    def generate(req: GenerateRequest, request: Request):
        key = request.headers.get("idempotency-key")
        if key is not None and (not key.strip() or len(key) > 200):
            raise HTTPException(400, detail="Use an idempotency key of 1–200 characters.")
        return call(service.generate_report, work_key=key, **req.model_dump(exclude_none=True))

    @app.post("/api/reports/preflight")
    def preflight(req: GenerateRequest):
        return call(service.preflight_report, **req.model_dump(exclude_none=True))

    @app.post("/api/reports/preprocess", status_code=202)
    def preprocess(req: GenerateRequest):
        return call(service.preprocess_report, **req.model_dump(exclude_none=True))

    @app.get("/api/report-preprocessing")
    def preprocessing_status():
        return call(service.get_report_preprocessing)

    @app.get("/api/report-jobs")
    def jobs(limit: int = Query(default=100, ge=1, le=1000), offset: int = Query(default=0, ge=0),
        date_from: str | None = None, date_to: str | None = None, timezone: str | None = None,
        source: str | None = None, search: str | None = None):
        return call(service.list_report_jobs, limit, date_from, date_to, offset, timezone, source, search)

    @app.get("/api/report-jobs/{job_id}")
    def job(job_id: str):
        return call(service.get_report_job, job_id)

    @app.post("/api/report-jobs/{job_id}/cancel")
    def cancel(job_id: str):
        return call(service.cancel_report_job, job_id)

    @app.post("/api/report-jobs/{job_id}/retry", status_code=202)
    def retry(job_id: str, req: RetryRequest | None = None):
        return call(service.retry_report_job, job_id, **(req.model_dump() if req else {}), allow_local_preview=False)

    @app.get("/api/report-jobs/{job_id}/resume-preview")
    def resume_preview(job_id: str):
        return call(service.preview_report_resume, job_id, remember=False)

    @app.post("/api/report-jobs/{job_id}/pause")
    def pause(job_id: str):
        return call(service.pause_report_job, job_id)

    @app.get("/api/report-jobs/{job_id}/projects")
    def job_projects(job_id: str, limit: int = Query(default=100, ge=1, le=1000), offset: int = Query(default=0, ge=0)):
        return call(service.get_report_job_projects, job_id, limit, offset)

    @app.get("/api/report-jobs/{job_id}/steps")
    def job_steps(job_id: str, limit: int = Query(default=100, ge=1, le=1000), offset: int = Query(default=0, ge=0)):
        return call(service.get_report_job_steps, job_id, limit, offset)

    @app.get("/api/report-jobs/{job_id}/partial")
    def partial(job_id: str):
        return call(service.export_partial_report, job_id)

    @app.get("/api/report-jobs/{job_id}/diagnostics")
    def diagnostics(job_id: str):
        return call(service.get_report_diagnostics, job_id)

    @app.get("/api/report-facts")
    def report_facts(project_id: str, material_key: str, limit: int = Query(default=100, ge=1, le=1000), offset: int = Query(default=0, ge=0)):
        return call(service.get_report_facts, project_id, material_key, limit, offset)

    @app.get("/api/report-materials/{material_key}/dependents")
    def report_dependents(material_key: str):
        return call(service.get_report_dependents, material_key)

    @app.get("/api/reports")
    def reports(date_from: str | None = None, date_to: str | None = None, limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0), timezone: str | None = None, source: str | None = None, search: str | None = None):
        return call(service.list_reports, date_from, date_to, limit, offset, timezone, source, search)

    @app.get("/api/reports/{report_id}")
    def report(report_id: str, group_by: str = "project"):
        if group_by not in ("project", "date"):
            raise HTTPException(400, detail={"code": "invalid_group_by", "message": "group_by must be 'project' or 'date'."})
        value = call(service.get_report, report_id)
        from didwhat.generation import render_report
        by_date = render_report(value, group_by="date")
        return {
            **value,
            "group_by": group_by,
            "content_by_date_md": by_date,
            "view_content_md": by_date if group_by == "date" else render_report(value, group_by=group_by),
        }

    @app.patch("/api/reports/{report_id}")
    def edit(report_id: str, req: EditRequest):
        return call(service.update_report, report_id, req.expected_revision, req.project_contents, req.project_order)

    @app.post("/api/reports/{report_id}/rewrite", status_code=202)
    def rewrite(report_id: str, req: RewriteRequest):
        return call(service.rewrite_report, report_id, req.project_id, req.expected_revision, req.instruction)

    @app.post("/api/reports/{report_id}/simplify", status_code=202)
    def simplify(report_id: str, req: SimplifyRequest):
        return call(service.simplify_report, report_id, req.expected_revision, req.level)

    @app.post("/api/reports/{report_id}/snapshots")
    def save_snapshots(report_id: str, req: SnapshotRequest):
        return call(service.save_snapshot, report_id, req.expected_revision, req.project_ids)

    @app.get("/api/snapshots")
    def snapshots(date_from: str | None = None, date_to: str | None = None, project_id: str | None = None, timezone: str | None = None,
        limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0)):
        return call(service.list_snapshots, date_from, date_to, project_id, timezone, limit, offset)

    @app.get("/api/snapshots/{snapshot_id}")
    def snapshot(snapshot_id: str):
        return call(service.get_snapshot, snapshot_id)

    @app.get("/api/report-backlog")
    def list_backlog(reported: bool | None = None, project_name: str | None = None,
                     planned_date: str | None = None, search: str | None = None):
        return call(service.list_backlog_items, reported=reported, project_name=project_name,
                    planned_date=planned_date, search=search)

    @app.post("/api/report-backlog")
    def create_backlog(req: BacklogCreateRequest):
        return call(service.create_backlog_item, **req.model_dump())

    @app.post("/api/report-backlog/import-report")
    def import_backlog(req: BacklogImportRequest):
        return call(service.import_report_to_backlog, req.report_id, req.project_ids)

    @app.patch("/api/report-backlog/{item_id}")
    def update_backlog(item_id: str, req: BacklogUpdateRequest):
        return call(service.update_backlog_item, item_id, req.model_dump(exclude_unset=True))

    @app.post("/api/report-backlog/batch")
    def batch_backlog(req: BacklogBatchRequest):
        return call(service.batch_update_backlog, **req.model_dump())

    @app.post("/api/report-backlog/delete")
    def delete_backlog(req: BacklogDeleteRequest):
        return call(service.delete_backlog_items, req.item_ids)

    @app.post("/api/report-backlog/compose")
    def compose_backlog(req: BacklogComposeRequest):
        return call(service.compose_backlog_markdown, **req.model_dump())

    @app.post("/api/report-backlog/plan")
    def plan_backlog(req: BacklogPlanRequest):
        return call(service.plan_backlog_spread, **req.model_dump())

    @app.post("/api/report-backlog/plans/{plan_id}/apply")
    def apply_backlog_plan(plan_id: str):
        return call(service.apply_backlog_plan, plan_id)
