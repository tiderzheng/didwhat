from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath
from contextlib import asynccontextmanager
import asyncio
import hmac
import ipaddress
import os
from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from didwhat import __version__
from didwhat.export_archive import get_archive_dir, validate_archive_dir
from didwhat.mcp_http import MCPEnvelopeMiddleware
from didwhat.mcp_server import DidWhatMCPServer
from didwhat.service import DidWhatService


class SyncRequest(BaseModel):
    sources: list[str] | None = None
    full: bool = False


class PatchSessionRequest(BaseModel):
    included_in_report: bool | None = None
    project_name: str | None = Field(default=None, description="Set project override; empty string clears override.")
    clear_project_override: bool = False


class RenameProjectRequest(BaseModel):
    old_name: str
    new_name: str
    project_id: str | None = None


class UpsertRuleRequest(BaseModel):
    pattern: str
    match_type: str = "path_prefix"
    project_name: str
    priority: int = 100


class SetSourceEnabledRequest(BaseModel):
    enabled: bool


class ExportArchiveRequest(BaseModel):
    full: bool = False
    output_dir: str | None = None
    sources: list[str] | None = None
    included_only: bool = True


class CompactStorageRequest(BaseModel):
    clean_temp: bool = True
    vacuum: bool = True


def _find_web_dist() -> Path | None:
    # Check relative to repo layout: src/didwhat/api.py -> ../../web/dist
    cand = Path(__file__).resolve().parents[2] / "web" / "dist"
    if (cand / "index.html").is_file():
        return cand
    packaged = files("didwhat").joinpath("_web")
    if packaged.joinpath("index.html").is_file():
        return Path(str(packaged))
    return None


def create_app(service: DidWhatService | None = None) -> FastAPI:
    svc = service or DidWhatService()
    mcp_srv = DidWhatMCPServer(svc)
    host = svc.config.host.strip().lower()
    loopback = host == "localhost"
    try:
        loopback = loopback or ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    token = os.environ.get("DIDWHAT_HTTP_TOKEN")
    if not loopback and not token:
        raise ValueError("Non-loopback HTTP binding requires DIDWHAT_HTTP_TOKEN")
    mcp_http = mcp_srv.http_app(host, svc.config.port, remote=not loopback)

    @asynccontextmanager
    async def lifespan(app):
        svc.reports.start()
        try:
            async with mcp_srv.server.session_manager.run():
                yield
        finally:
            await asyncio.to_thread(svc.reports.stop)

    app = FastAPI(
        title="DidWhat API",
        version=__version__,
        description="Local-first multi-harness AI session reviewer & report workbench.",
        lifespan=lifespan,
    )

    allowed_hosts = {"localhost", "127.0.0.1", "::1", host}
    wildcard_bind = host in {"0.0.0.0", "::"}
    origin_hosts = ["127.0.0.1", "localhost", "[::1]"]
    if not wildcard_bind:
        origin_hosts.append(f"[{host}]" if ":" in host else host)
    allowed_origins = {f"http://{name}:{port}" for name in origin_hosts for port in (svc.config.port, 5173)}

    app.add_middleware(MCPEnvelopeMiddleware)

    @app.middleware("http")
    async def protect_local_data(request: Request, call_next):
        try:
            authority = urlsplit("http://" + request.headers.get("host", ""))
            authority.port
            valid_host = authority.hostname and not authority.username and not authority.password and not authority.path and not authority.query and not authority.fragment
            valid_host = valid_host and (wildcard_bind or authority.hostname.lower() in allowed_hosts)
        except ValueError:
            valid_host = False
        if not valid_host:
            return JSONResponse({"detail": "Untrusted Host"}, status_code=400)
        origin = request.headers.get("origin")
        if origin is not None and origin not in allowed_origins:
            return JSONResponse({"detail": "Untrusted Origin"}, status_code=403)
        if not loopback and not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {token}".encode()):
            return JSONResponse({"detail": "Bearer authentication required"}, status_code=401)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        settings = svc.reports.settings()
        with svc.store.connection() as conn:
            schema_version = int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
        dist = _find_web_dist()
        return {"status": "ok", **svc.get_runtime_info(),
            "schema_version": schema_version, "engine_v2": settings["engine_v2"],
            "web_dist": str(dist) if dist else None,
            "background_tasks": {
                "report_worker_running": bool(svc.reports._thread and svc.reports._thread.is_alive()),
                "active_report_job": svc.reports._active,
                "schedule_enabled": settings["schedule"]["enabled"],
                "preprocessing_enabled": any(settings["preprocessing"][name] for name in
                    ("after_sync", "idle", "daily_summary", "weekly_summary", "history_backfill")),
            }}

    @app.post("/api/sync")
    def api_sync(req: SyncRequest) -> dict[str, Any]:
        try:
            return svc.sync(source_keys=req.sources, full_sync=req.full)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/sources")
    def api_sources() -> dict[str, Any]:
        return {"sources": svc.list_sources()}

    @app.patch("/api/sources/{source_key:path}")
    def api_set_source_enabled(source_key: str, req: SetSourceEnabledRequest) -> dict[str, Any]:
        try:
            source = svc.set_source_enabled(source_key, req.enabled)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "source": source}

    @app.get("/api/archive")
    def api_archive_info(output_dir: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            validate_archive_dir(get_archive_dir(svc.config, output_dir))
            return svc.get_archive_info(output_dir=output_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/archive/export")
    def api_archive_export(req: ExportArchiveRequest) -> dict[str, Any]:
        try:
            return svc.export_archive(
                full=req.full,
                output_dir=req.output_dir,
                source_keys=req.sources,
                included_only=req.included_only,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/storage/doctor")
    def api_storage_doctor(output_dir: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            validate_archive_dir(get_archive_dir(svc.config, output_dir))
            return svc.doctor_storage(output_dir=output_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/storage/compact")
    def api_storage_compact(req: CompactStorageRequest) -> dict[str, Any]:
        return svc.compact_storage(clean_temp=req.clean_temp, vacuum=req.vacuum)

    @app.get("/api/model-usage")
    def api_model_usage(date: str | None = None, date_from: str | None = None, date_to: str | None = None,
                        preset: str | None = None, timezone: str = "local", scope: str = "sessions",
                        source: str | None = None, model: str | None = None, project_id: str | None = None, all_time: bool = False):
        try:
            return svc.get_model_usage(date=date, date_from=date_from, date_to=date_to, preset=preset,
                timezone=timezone, scope=scope, source=source, model=model, project_id=project_id, all_time=all_time)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/projects")
    def api_projects(
        date: str | None = Query(default=None),
        date_from: str | None = Query(default=None),
        date_to: str | None = Query(default=None),
        preset: str | None = Query(default=None),
        source: str | None = Query(default=None),
        search: str | None = Query(default=None),
        included_only: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            return svc.list_projects(
                single_date=date,
                date_from=date_from,
                date_to=date_to,
                preset=preset,
                source=source,
                search=search,
                included_only=included_only,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/sessions")
    def api_sessions(
        date: str | None = Query(default=None),
        date_from: str | None = Query(default=None),
        date_to: str | None = Query(default=None),
        preset: str | None = Query(default=None),
        project: str | None = Query(default=None),
        source: str | None = Query(default=None),
        search: str | None = Query(default=None),
        included_only: bool = Query(default=False),
        limit: int = Query(default=200, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
        project_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        try:
            return svc.query_sessions(
                single_date=date,
                date_from=date_from,
                date_to=date_to,
                preset=preset,
                project=project,
                source=source,
                search=search,
                included_only=included_only,
                limit=limit,
                offset=offset,
                project_id=project_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/sessions/{uid}")
    def api_session_detail(
        uid: str,
        max_messages: int = Query(default=120, ge=1, le=400),
        max_chars: int = Query(default=48000, ge=500, le=200000),
        offset: int = Query(default=0, ge=0),
        char_offset: int = Query(default=0, ge=0),
        source_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        try:
            detail = svc.get_session_detail(uid, max_messages=max_messages, max_chars=max_chars,
                offset=offset, char_offset=char_offset, source_id=source_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if detail is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return detail

    @app.patch("/api/sessions/{uid}")
    def api_patch_session(uid: str, req: PatchSessionRequest) -> dict[str, Any]:
        updated = False
        try:
            with svc.store.batch():
                if req.included_in_report is not None:
                    updated = svc.set_session_included(uid, req.included_in_report) or updated
                if req.clear_project_override:
                    updated = svc.set_session_project(uid, None) or updated
                elif req.project_name is not None:
                    updated = svc.set_session_project(uid, req.project_name) or updated
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not updated:
            raise HTTPException(status_code=404, detail="Session not found or no changes provided")
        return {"ok": True}

    @app.post("/api/projects/rename")
    def api_rename_project(req: RenameProjectRequest) -> dict[str, Any]:
        try:
            cnt = svc.rename_project(req.old_name, req.new_name, req.project_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"updated_sessions": cnt}

    @app.get("/api/rules")
    def api_list_rules() -> dict[str, Any]:
        return {"rules": svc.list_project_rules()}

    @app.post("/api/rules")
    def api_upsert_rule(req: UpsertRuleRequest) -> dict[str, Any]:
        try:
            return svc.upsert_project_rule(req.pattern, req.match_type, req.project_name, req.priority)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/rules/{rule_id}")
    def api_delete_rule(rule_id: int) -> dict[str, Any]:
        return svc.delete_project_rule(rule_id)

    @app.get("/api/report-evidence")
    def api_report_evidence(
        date: str | None = None, date_from: str | None = None, date_to: str | None = None,
        preset: str | None = None, timezone: str = "local", project_id: str | None = None,
        source: str | None = None, search: str | None = None,
        max_chars: int = Query(default=48000, ge=500, le=200000),
        offset: int = Query(default=0, ge=0), char_offset: int = Query(default=0, ge=0),
        metadata_only: bool = False,
    ) -> dict[str, Any]:
        try:
            return svc.get_report_evidence(date, date_from, date_to, preset, timezone,
                project_id, source, search, max_chars, offset, char_offset, _metadata_only=metadata_only)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    from didwhat.report_api import register_report_routes
    register_report_routes(app, svc)

    @app.get("/mcp", include_in_schema=False)
    def reject_mcp_get():
        # This stateless tool server has no server-initiated event stream.
        raise HTTPException(status_code=405, detail="Use POST for MCP requests", headers={"Allow": "POST"})

    # Import SDK-owned ASGI routes; the host lifespan owns the SDK session manager.
    app.router.routes.extend(mcp_http.routes)

    # Mount built frontend if available
    dist = _find_web_dist()
    if dist is not None:
        assets_dir = dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API route not found")
            if full_path == "mcp" or full_path.startswith("mcp/"):
                raise HTTPException(status_code=405, detail="Method not allowed")
            relative = PurePosixPath(full_path.replace("\\", "/"))
            if (
                "\x00" in full_path
                or relative.is_absolute()
                or PureWindowsPath(full_path).drive
                or ".." in relative.parts
            ):
                raise HTTPException(status_code=404, detail="Not found")
            root = dist.resolve()
            target = (root / relative).resolve()
            if not target.is_relative_to(root):
                raise HTTPException(status_code=404, detail="Not found")
            if full_path and target.is_file():
                return FileResponse(str(target))
            index = (root / "index.html").resolve()
            if not index.is_relative_to(root):
                raise HTTPException(status_code=404, detail="Not found")
            return FileResponse(str(index))

    return app
