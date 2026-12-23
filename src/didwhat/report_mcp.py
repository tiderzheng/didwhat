from __future__ import annotations
from didwhat.report_dates import DATE_PRESETS, REPORT_TYPES
from didwhat.report_models import ReportError


DATE_PROPERTIES = {"date": {"type": "string"}, "date_from": {"type": "string"}, "date_to": {"type": "string"},
    "preset": {"type": "string", "enum": list(DATE_PRESETS)}}
ID = {"type": "string"}
REVISION = {"type": "integer", "minimum": 1}
IDS = {"type": "array", "items": ID, "uniqueItems": True}
SELECTED_IDS = {**IDS, "minItems": 1}
HISTORY = {"date_from": ID, "date_to": ID, "timezone": ID, "source": ID, "search": ID,
    "limit": {"type": "integer", "minimum": 1, "maximum": 1000}, "offset": {"type": "integer", "minimum": 0}}
SELECTION = {**DATE_PROPERTIES, "timezone": ID, "report_type": {"type": "string", "enum": list(REPORT_TYPES)},
    "style": {"type": "string", "enum": ["balanced", "tech", "exec"]}, "project_ids": SELECTED_IDS,
    "excluded_project_ids": IDS, "project_order": IDS, "source": ID, "search": ID,
    "notes": {"type": "array", "items": {"type": "object", "additionalProperties": False,
        "properties": {"project_id": ID, "text": ID}, "required": ["project_id", "text"]}},
    "allow_incomplete": {"type": "boolean", "description": "Compatibility flag; coverage gaps no longer block dated evidence."},
    "sync_before": {"type": "boolean"}, "expected_input_revision": {"type": "array", "items": {"type": "array",
        "prefixItems": [ID, {"type": "integer", "minimum": 0}, ID], "items": False, "minItems": 3, "maxItems": 3}}}


def tool(name, description, properties=None, required=None):
    return {"name": name, "description": description, "inputSchema": {"type": "object", "additionalProperties": False,
        "properties": properties or {}, "required": required or []}}


REPORT_TOOLS = [
    tool("get_model_usage", "Read dated model token/cache statistics or DidWhat completions (tests/reports/rewrites). Whole-session counters without dates and old job budgets are returned separately. No model call.",
        {**DATE_PROPERTIES, "timezone": ID, "scope": {"type": "string", "enum": ["sessions", "reports"]},
            "source": ID, "model": ID, "project_id": ID, "all_time": {"type": "boolean"}}),
    tool("get_runtime_info", "Read the actual build identifier, Python/code/index paths and supported reporting/sync capabilities. Does not call a model."),
    tool("generate_report", "Generate a project-first daily/weekly/monthly/quarterly/yearly draft using scoped versioned facts and confirmed snapshots. Partial projects persist independently; poll get_report_job/get_report_job_projects and explicitly resume missing steps. Undated material is excluded. Use wait=true for a completed report.",
        {**SELECTION, "wait": {"type": "boolean"}}),
    tool("get_report_job", "Read durable generation progress, errors and the resulting report_id. Format/schema/citation recovery records json_retries, validation_retries, packet_splits and redacted json_failure/validation_failure diagnostics in progress.", {"job_id": ID}, ["job_id"]),
    tool("list_report_jobs", "Find generation/rewrite jobs by period, timezone and filters; follow has_more/next_offset for complete history.", HISTORY),
    tool("cancel_report_job", "Request cancellation; no further model call or report commit occurs after cancellation is observed.", {"job_id": ID}, ["job_id"]),
    tool("retry_report_job", "Explicitly retry a failed, cancelled or interrupted job with the current supplier settings, reusing valid extraction caches. Returns a new job unless wait=true.",
        {"job_id": ID, "wait": {"type": "boolean"}, "project_ids": SELECTED_IDS,
            "mode": {"type": "string", "enum": ["missing", "all"]}, "approve_destination_change": {"type": "boolean"},
            "expected_destinations": {"type": "object", "description": "Round-trip destinations from preview_report_resume when approving a changed destination."}}, ["job_id"]),
    tool("preflight_report", "Inspect fixed scope, active days, reusable facts/drafts and estimated calls without calling a model.",
        SELECTION),
    tool("preview_report_resume", "Read reusable completed projects, historical calls, current limit and destination changes before explicit continuation.", {"job_id": ID}, ["job_id"]),
    tool("pause_report_job", "Pause at the next safe checkpoint; retains validated projects and uses the existing interrupted terminal state.", {"job_id": ID}, ["job_id"]),
    tool("get_report_job_projects", "Read durable project results including partial Markdown and missing-project errors; paginate for all projects.", {"job_id": ID, "limit": HISTORY["limit"], "offset": HISTORY["offset"]}, ["job_id"]),
    tool("get_report_job_steps", "Read owned extraction, synthesis and project checkpoints with attempts and duration; paginate for all steps.", {"job_id": ID, "limit": HISTORY["limit"], "offset": HISTORY["offset"]}, ["job_id"]),
    tool("export_partial_report", "Copy/export explicitly labelled partial Markdown, including missing projects. This cannot be confirmed as a daily snapshot.", {"job_id": ID}, ["job_id"]),
    tool("get_report_diagnostics", "Export phase counters and call receipt states without evidence text, prompts, credentials or full responses.", {"job_id": ID}, ["job_id"]),
    tool("preprocess_report", "Explicitly prepare versioned facts and structured summaries for a fixed selection. Does not publish a report or confirm snapshots; background sending is off by default.",
        {**SELECTION, "wait": {"type": "boolean"}}),
    tool("get_report_facts", "Read structured facts of one project/material version; paginate for all facts.",
        {"project_id": ID, "material_key": ID, "limit": HISTORY["limit"], "offset": HISTORY["offset"]}, ["project_id", "material_key"]),
    tool("get_report_dependents", "Find upstream summaries/drafts that depend on a retained material version.", {"material_key": ID}, ["material_key"]),
    tool("get_report_preprocessing", "Read opt-in background scopes, queue and daily calls without sending evidence."),
    tool("get_report", "Read a generated Markdown draft, project facts/citations, model provenance and current staleness.", {"report_id": ID, "group_by": {"type": "string", "enum": ["project", "date"]}}, ["report_id"]),
    tool("list_reports", "List saved report drafts by period/timezone/filters with complete pagination metadata.", HISTORY),
    tool("update_report", "Save manual project Markdown edits/order with an optimistic report revision, including historical drafts. Confirmation and rewriting require fresh evidence.",
        {"report_id": ID, "expected_revision": REVISION, "project_contents": {"type": "object", "additionalProperties": ID}, "project_order": IDS}, ["report_id", "expected_revision"]),
    tool("rewrite_report", "Rewrite only one project using its cached facts; preserves all other project edits. Uses the configured supplier and returns a job unless wait=true.",
        {"report_id": ID, "project_id": ID, "expected_revision": REVISION, "instruction": ID, "wait": {"type": "boolean"}}, ["report_id", "project_id", "expected_revision"]),
    tool("simplify_report", "Generate a shorter read-only tier (1-4) from the saved detailed report; every tier derives from the original and the original stays unchanged. Returns a job unless wait=true.",
        {"report_id": ID, "expected_revision": REVISION, "level": {"type": "integer", "minimum": 1, "maximum": 4}, "wait": {"type": "boolean"}},
        ["report_id", "expected_revision", "level"]),
    tool("save_snapshot", "Confirm a reviewed daily draft as stable project/date/timezone snapshots for weekly reuse. This is an explicit confirmation, not an automatic generation step.",
        {"report_id": ID, "expected_revision": REVISION, "project_ids": IDS}, ["report_id", "expected_revision"]),
    tool("list_snapshots", "List confirmed/legacy daily snapshots with freshness. Only fresh confirmed snapshots can be reused by weekly reports.",
        {"date_from": ID, "date_to": ID, "project_id": ID, "timezone": ID,
            "limit": {"type": "integer", "minimum": 1, "maximum": 100}, "offset": {"type": "integer", "minimum": 0}}),
    tool("get_snapshot", "Read a daily snapshot's confirmed text, facts, source references and provenance.", {"snapshot_id": ID}, ["snapshot_id"]),
    tool("get_report_settings", "Inspect supplier model names, configured providers, masked credential status and optional scheduler status; no secret values are returned."),
    tool("list_report_providers", "List configured custom AI API providers, their model lists, active extraction/writing slots, and write-only masked credential status; no secret values are returned."),
    tool("switch_report_provider", "Switch the active extraction and/or writing provider and model among already configured providers. Takes effect immediately on the next generation without restarting.",
        {"extraction_provider": ID, "extraction_model": ID, "writing_provider": ID, "writing_model": ID}),
    tool("list_backlog_items", "List tasks in the persistent daily-reporting material pool, filtered by pending/reported status, project, planned_date, or search text.",
        {"reported": {"type": "boolean"}, "project_name": ID, "planned_date": ID, "search": ID}),
    tool("import_report_to_backlog", "Import summarized task items from a generated report into the reporting material pool (idempotent).",
        {"report_id": ID, "project_ids": SELECTED_IDS}, ["report_id"]),
    tool("mark_backlog_items", "Mark selected backlog items as reported (or unmark back to pending) with an optional reported_date.",
        {"item_ids": SELECTED_IDS, "reported": {"type": "boolean"}, "reported_date": ID}, ["item_ids", "reported"]),
    tool("delete_backlog_items", "Delete selected items from the reporting material pool.",
        {"item_ids": SELECTED_IDS}, ["item_ids"]),
    tool("compose_backlog_markdown", "Compose selected backlog items into a project-grouped Markdown daily report, optionally marking them as reported.",
        {"item_ids": SELECTED_IDS, "title": ID, "report_date": ID, "mark_reported": {"type": "boolean"}}, ["item_ids"]),
    tool("plan_backlog_spread", "Call the configured writing AI model to scientifically distribute backlog tasks across target_dates (respecting causality and workload balance) and recommend weekly reporting strategy.",
        {"target_dates": {"type": "array", "items": ID, "minItems": 1, "maxItems": 14}, "item_ids": SELECTED_IDS,
            "style": {"type": "string", "enum": ["balanced", "tech", "exec"]}, "instruction": ID, "apply": {"type": "boolean"}}, ["target_dates"]),
    tool("apply_backlog_plan", "Apply a saved spread plan atomically after checking every material version; changed/deleted items return a conflict, and repeated application does not overwrite later edits.",
        {"plan_id": ID}, ["plan_id"]),
]


def call_report_tool(service, name, args):
    if name == "preview_report_resume":
        return service.preview_report_resume(**args, remember=False)
    controls = {"preflight_report", "pause_report_job", "get_report_job_projects", "get_report_job_steps", "export_partial_report", "get_report_diagnostics",
        "preprocess_report", "get_report_facts", "get_report_dependents", "get_report_preprocessing"}
    if name in controls:
        return getattr(service, name)(**args)
    if name == "get_model_usage":
        return service.get_model_usage(**args)
    if name == "get_runtime_info":
        return service.get_runtime_info()
    if name == "generate_report":
        return service.generate_report(**args)
    if name == "get_report_job":
        return service.get_report_job(**args)
    if name == "list_report_jobs":
        return service.list_report_jobs(**args)
    if name == "cancel_report_job":
        return service.cancel_report_job(**args)
    if name == "retry_report_job":
        return service.retry_report_job(**args, allow_local_preview=False)
    if name == "get_report":
        group_by = args.get("group_by", "project")
        if group_by not in ("project", "date"):
            raise ReportError("invalid_group_by", "group_by must be 'project' or 'date'.")
        value = service.get_report(report_id=args["report_id"])
        from didwhat.generation import render_report
        by_date = render_report(value, group_by="date")
        return {
            **value,
            "group_by": group_by,
            "content_by_date_md": by_date,
            "view_content_md": by_date if group_by == "date" else render_report(value, group_by=group_by),
        }
    if name == "list_reports":
        return service.list_reports(**args)
    if name == "update_report":
        return service.update_report(**args)
    if name == "rewrite_report":
        return service.rewrite_report(**args)
    if name == "simplify_report":
        return service.simplify_report(**args)
    if name == "save_snapshot":
        return service.save_snapshot(**args)
    if name == "list_snapshots":
        return service.list_snapshots(**args)
    if name == "get_snapshot":
        return service.get_snapshot(**args)
    if name == "get_report_settings":
        return service.get_report_settings()
    if name == "list_report_providers":
        return service.list_report_providers()
    if name == "switch_report_provider":
        return service.select_report_models(**args)
    if name == "list_backlog_items":
        return service.list_backlog_items(**args)
    if name == "import_report_to_backlog":
        return service.import_report_to_backlog(**args)
    if name == "mark_backlog_items":
        return service.batch_update_backlog(**args)
    if name == "delete_backlog_items":
        return service.delete_backlog_items(**args)
    if name == "compose_backlog_markdown":
        return service.compose_backlog_markdown(**args)
    if name == "plan_backlog_spread":
        return service.plan_backlog_spread(**args)
    if name == "apply_backlog_plan":
        return service.apply_backlog_plan(**args)
    raise KeyError(name)
