from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from didwhat.report_models import ReportError
from didwhat.report_dates import DATE_PRESETS, REPORT_TYPES


REPORT_COMMANDS = {"report", "reports", "report-config", "providers", "backlog", "report-job", "snapshots", "save-snapshot", "rewrite-report", "simplify-report", "schedule", "preprocessing"}


def dates(parser, presets=False):
    parser.add_argument("--date")
    parser.add_argument("--from", dest="date_from")
    parser.add_argument("--to", dest="date_to")
    if presets:
        parser.add_argument("--preset", choices=DATE_PRESETS)


def add_report_parsers(sub):
    preprocessing = sub.add_parser("preprocessing", help="Inspect opt-in preprocessing configuration, queue and daily usage.")
    preprocessing.add_argument("--json", action="store_true")
    report = sub.add_parser("report", help="Generate a cited daily/weekly/monthly/quarterly/yearly project report.")
    dates(report, True)
    report.add_argument("--type", dest="report_type", choices=REPORT_TYPES)
    report.add_argument("--timezone", default="local")
    report.add_argument("--style", choices=["balanced", "tech", "exec"], default="balanced")
    report.add_argument("--project", action="append", help="Project display name (must be unique).")
    report.add_argument("--project-id", action="append")
    report.add_argument("--exclude-project-id", action="append", help="Exclude project IDs from the full period selection (repeatable).")
    report.add_argument("--project-order", action="append", help="Stable project ID in preferred order (repeatable).")
    report.add_argument("--note", action="append", help="Offline note as PROJECT_ID=TEXT (repeatable).")
    report.add_argument("--source")
    report.add_argument("--search")
    report.add_argument("--allow-incomplete", action="store_true", help="Compatibility flag; dated evidence is now used by default even when material has gaps.")
    report.add_argument("--sync", action="store_true", help="Incrementally sync before generating.")
    report.add_argument("--preflight", action="store_true", help="Inspect scope, reuse and estimated calls without sending evidence.")
    report.add_argument("--preprocess", action="store_true", help="Explicitly prepare facts/summaries, without saving a complete report.")
    report.add_argument("--group-by", dest="group_by", choices=["project", "date"], default="project")
    report.add_argument("--json", action="store_true")
    reports = sub.add_parser("reports", help="List saved drafts or read one draft with --show.")
    dates(reports)
    reports.add_argument("--show")
    reports.add_argument("--limit", type=int, default=100)
    reports.add_argument("--offset", type=int, default=0)
    reports.add_argument("--timezone")
    reports.add_argument("--source")
    reports.add_argument("--search")
    reports.add_argument("--group-by", dest="group_by", choices=["project", "date"], default="project")
    reports.add_argument("--json", action="store_true")
    config = sub.add_parser("report-config", help="Inspect/configure suppliers using a JSON file or flags (credential references only).")
    config.add_argument("--file")
    config.add_argument("--provider", help="Set both extraction_provider and writing_provider.")
    config.add_argument("--extraction-provider", dest="extraction_provider")
    config.add_argument("--writing-provider", dest="writing_provider")
    config.add_argument("--model", help="Set both extraction_model and writing_model.")
    config.add_argument("--extraction-model", dest="extraction_model")
    config.add_argument("--writing-model", dest="writing_model")
    config.add_argument("--input-chars", dest="input_chars", type=int)
    config.add_argument("--output-tokens", dest="output_tokens", type=int)
    config.add_argument("--max-calls", dest="max_calls", type=int)
    config.add_argument("--timeout-seconds", dest="timeout_seconds", type=int)
    config.add_argument("--concurrency", type=int)
    config.add_argument("--test", choices=["writing", "extraction"], nargs="?", const="writing")
    config.add_argument("--json", action="store_true")

    providers_cmd = sub.add_parser("providers", help="Manage custom AI API providers, write-only credentials, model probing, and switching.")
    providers_sub = providers_cmd.add_subparsers(dest="providers_action")
    p_list = providers_sub.add_parser("list", help="List configured providers and masked credential statuses.")
    p_list.add_argument("--json", action="store_true")
    p_add = providers_sub.add_parser("add", help="Add or update a custom API provider.")
    p_add.add_argument("provider_id", help="Permanent lowercase provider ID (e.g. acme, my-gateway).")
    p_add.add_argument("--display-name", default="")
    p_add.add_argument("--protocol", choices=["openai", "anthropic"], required=True)
    p_add.add_argument("--base-url", required=True)
    p_add.add_argument("--model", action="append", default=[], help="Model ID (repeatable).")
    p_add.add_argument("--credential-source", choices=["didwhat_credentials", "environment", "dsh_credentials"], default="didwhat_credentials")
    p_add.add_argument("--api-key-env", default="")
    p_add.add_argument("--dsh-home", default="")
    p_add.add_argument("--api-key-stdin", action="store_true", help="Read API key from stdin into DidWhat's write-only credential store.")
    p_add.add_argument("--clear-api-key", action="store_true", help="Remove stored key from DidWhat's credential store.")
    p_add.add_argument("--use", choices=["both", "extraction", "writing"], default=None, help="Activate this provider immediately.")
    p_add.add_argument("--json", action="store_true")
    p_rm = providers_sub.add_parser("remove", help="Remove a saved provider.")
    p_rm.add_argument("provider_id")
    p_rm.add_argument("--json", action="store_true")
    p_use = providers_sub.add_parser("use", help="Switch active extraction/writing provider and optional model.")
    p_use.add_argument("provider_id")
    p_use.add_argument("--model")
    p_use.add_argument("--slot", choices=["both", "extraction", "writing"], default="both")
    p_use.add_argument("--json", action="store_true")
    p_probe = providers_sub.add_parser("probe", help="Query GET /models on a saved provider.")
    p_probe.add_argument("provider_id")
    p_probe.add_argument("--json", action="store_true")
    p_test = providers_sub.add_parser("test", help="Test connectivity for a saved provider.")
    p_test.add_argument("provider_id")
    p_test.add_argument("--model")
    p_test.add_argument("--json", action="store_true")
    providers_cmd.add_argument("--json", action="store_true")

    backlog_cmd = sub.add_parser("backlog", help="Manage daily reporting material pool and AI scientific spread planning.")
    backlog_sub = backlog_cmd.add_subparsers(dest="backlog_action")
    b_list = backlog_sub.add_parser("list", help="List backlog items.")
    b_list.add_argument("--status", choices=["all", "pending", "reported"], default="all")
    b_list.add_argument("--project")
    b_list.add_argument("--planned-date", dest="planned_date")
    b_list.add_argument("--search")
    b_list.add_argument("--json", action="store_true")
    b_add = backlog_sub.add_parser("add", help="Add one task manually to the material pool.")
    b_add.add_argument("--project", required=True)
    b_add.add_argument("--text", required=True)
    b_add.add_argument("--work-status", default="completed")
    b_add.add_argument("--source-date")
    b_add.add_argument("--planned-date")
    b_add.add_argument("--json", action="store_true")
    b_imp = backlog_sub.add_parser("import", help="Import tasks from a generated report into the material pool.")
    b_imp.add_argument("report_id")
    b_imp.add_argument("--project-id", action="append")
    b_imp.add_argument("--json", action="store_true")
    b_mark = backlog_sub.add_parser("mark", help="Mark backlog items as reported (or --unmark back to pending).")
    b_mark.add_argument("item_ids", nargs="+")
    b_mark.add_argument("--unmark", action="store_true")
    b_mark.add_argument("--date", dest="reported_date")
    b_mark.add_argument("--json", action="store_true")
    b_del = backlog_sub.add_parser("delete", help="Delete backlog items.")
    b_del.add_argument("item_ids", nargs="+")
    b_del.add_argument("--json", action="store_true")
    b_comp = backlog_sub.add_parser("compose", help="Compose selected backlog items into Markdown.")
    b_comp.add_argument("item_ids", nargs="+")
    b_comp.add_argument("--date", dest="report_date")
    b_comp.add_argument("--mark-reported", action="store_true")
    b_comp.add_argument("--json", action="store_true")
    b_plan = backlog_sub.add_parser("plan", help="Use configured AI to scientifically spread tasks across target dates and recommend weekly strategy.")
    b_plan.add_argument("--date", dest="target_dates", action="append", required=True, help="Target date YYYY-MM-DD (repeatable).")
    b_plan.add_argument("--item-id", dest="item_ids", action="append")
    b_plan.add_argument("--style", choices=["balanced", "tech", "exec"], default="balanced")
    b_plan.add_argument("--instruction", default="")
    b_plan.add_argument("--apply", action="store_true")
    b_plan.add_argument("--json", action="store_true")
    b_apply = backlog_sub.add_parser("apply-plan", help="Apply a generated AI spread plan to backlog items.")
    b_apply.add_argument("plan_id")
    b_apply.add_argument("--json", action="store_true")
    backlog_cmd.add_argument("--json", action="store_true")
    job = sub.add_parser("report-job", help="Inspect jobs, cancel one, or explicitly retry a failed job.")
    job.add_argument("job_id", nargs="?")
    dates(job)
    job.add_argument("--limit", type=int, default=100)
    job.add_argument("--offset", type=int, default=0)
    job.add_argument("--timezone")
    job.add_argument("--source")
    job.add_argument("--search")
    action = job.add_mutually_exclusive_group()
    action.add_argument("--cancel", action="store_true")
    action.add_argument("--retry", action="store_true")
    action.add_argument("--pause", action="store_true")
    action.add_argument("--projects", action="store_true")
    action.add_argument("--steps", action="store_true")
    action.add_argument("--partial", action="store_true")
    action.add_argument("--diagnostics", action="store_true")
    action.add_argument("--resume-preview", action="store_true")
    job.add_argument("--retry-project-id", action="append")
    job.add_argument("--rewrite-all", action="store_true")
    job.add_argument("--approve-destination-change", action="store_true")
    job.add_argument("--expected-destinations", help="JSON destinations from --resume-preview, required for changed-destination approval across CLI processes.")
    job.add_argument("--json", action="store_true")
    snapshots = sub.add_parser("snapshots", help="List daily snapshots or read one snapshot with --show.")
    dates(snapshots)
    snapshots.add_argument("--project-id")
    snapshots.add_argument("--timezone")
    snapshots.add_argument("--show")
    snapshots.add_argument("--limit", type=int, default=50)
    snapshots.add_argument("--offset", type=int, default=0)
    snapshots.add_argument("--json", action="store_true")
    save = sub.add_parser("save-snapshot", help="Explicitly confirm a reviewed daily draft as project snapshots.")
    save.add_argument("report_id")
    save.add_argument("--revision", type=int, required=True)
    save.add_argument("--project-id", action="append")
    save.add_argument("--json", action="store_true")
    rewrite = sub.add_parser("rewrite-report", help="Rewrite one report project without changing the others.")
    rewrite.add_argument("report_id")
    rewrite.add_argument("--project-id", required=True)
    rewrite.add_argument("--revision", type=int, required=True)
    rewrite.add_argument("--instruction", default="")
    rewrite.add_argument("--json", action="store_true")
    simplify = sub.add_parser("simplify-report", help="Generate a shorter tier (1-4) from the detailed report; original stays unchanged.")
    simplify.add_argument("report_id")
    simplify.add_argument("--revision", type=int, required=True)
    simplify.add_argument("--level", type=int, required=True)
    simplify.add_argument("--json", action="store_true")
    schedule = sub.add_parser("schedule", help="Inspect daily pre-generation, run once, or keep a scheduler process running.")
    action = schedule.add_mutually_exclusive_group()
    action.add_argument("--once", action="store_true")
    action.add_argument("--run", action="store_true")
    schedule.add_argument("--json", action="store_true")


def run_report_command(args, service):
    try:
        if args.command == "report":
            ids = list(args.project_id or [])
            with service.store.connection() as conn:
                for name in args.project or []:
                    rows = conn.execute("SELECT project_id FROM projects WHERE lower(display_name)=lower(?) AND merged_into IS NULL", (name,)).fetchall()
                    if len(rows) != 1:
                        raise ReportError("invalid_project", f"Project name '{name}' is missing or ambiguous; use --project-id.")
                    ids.append(rows[0][0])
            notes = []
            for note in args.note or []:
                project_id, separator, text = note.partition("=")
                if not separator:
                    raise ReportError("invalid_notes", "Use --note PROJECT_ID=TEXT.")
                notes.append({"project_id": project_id, "text": text})
            selection = {"timezone": args.timezone, "style": args.style, "project_ids": list(dict.fromkeys(ids)) or None,
                "project_order": args.project_order or [], "source": args.source, "search": args.search, "notes": notes,
                "allow_incomplete": args.allow_incomplete, "sync_before": args.sync}
            if args.exclude_project_id:
                selection["excluded_project_ids"] = list(dict.fromkeys(args.exclude_project_id))
            selection.update({name: getattr(args, name) for name in ("date", "date_from", "date_to", "preset", "report_type") if getattr(args, name) is not None})
            if args.preflight and args.preprocess:
                raise ReportError("invalid_request", "Choose preflight or preprocessing.")
            result = service.preflight_report(**selection) if args.preflight else service.preprocess_report(wait=True, **selection) if args.preprocess else service.generate_report(wait=True, **selection)
        elif args.command == "preprocessing":
            result = service.get_report_preprocessing()
        elif args.command == "report-config":
            overrides = {}
            if args.provider:
                overrides["extraction_provider"] = args.provider
                overrides["writing_provider"] = args.provider
            if args.model:
                overrides["extraction_model"] = args.model
                overrides["writing_model"] = args.model
            for field in ("extraction_provider", "writing_provider", "extraction_model", "writing_model", "input_chars", "output_tokens", "max_calls", "timeout_seconds", "concurrency"):
                val = getattr(args, field, None)
                if val is not None:
                    overrides[field] = val
            if args.file:
                try:
                    settings = json.loads(Path(args.file).expanduser().read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise ReportError("invalid_settings_file", "Cannot read the settings file; provide an existing UTF-8 JSON file containing credential references only.") from exc
                settings.update(overrides)
                result = service.configure_reports(settings)
            elif overrides:
                current = dict(service.reports.settings())
                current.update(overrides)
                result = service.configure_reports(current)
            else:
                result = service.get_report_settings()
            if args.test:
                result = service.test_report_provider(args.test)
        elif args.command == "providers":
            action_name = args.providers_action or "list"
            if action_name == "list":
                result = service.list_report_providers()
            elif action_name == "add":
                secret = sys.stdin.read().strip() if args.api_key_stdin else None
                cfg = {
                    "display_name": args.display_name,
                    "protocol": args.protocol,
                    "base_url": args.base_url,
                    "credential_source": args.credential_source,
                    "api_key_env": args.api_key_env,
                    "dsh_home": args.dsh_home,
                    "models": [{"id": m, "name": m} for m in args.model],
                }
                result = service.upsert_report_provider(
                    args.provider_id, cfg, api_key=secret, clear_api_key=args.clear_api_key, set_active=args.use
                )
            elif action_name == "remove":
                result = service.delete_report_provider(args.provider_id)
            elif action_name == "use":
                kwargs = {}
                if args.slot in ("both", "extraction"):
                    kwargs["extraction_provider"] = args.provider_id
                    if args.model:
                        kwargs["extraction_model"] = args.model
                if args.slot in ("both", "writing"):
                    kwargs["writing_provider"] = args.provider_id
                    if args.model:
                        kwargs["writing_model"] = args.model
                result = service.select_report_models(**kwargs)
            elif action_name == "probe":
                result = service.probe_report_models({"provider_id": args.provider_id})
            elif action_name == "test":
                result = service.test_report_provider(provider_id=args.provider_id, model_id=args.model)
            else:
                raise KeyError(action_name)
        elif args.command == "backlog":
            action_name = args.backlog_action or "list"
            if action_name == "list":
                rep = None if args.status == "all" else (args.status == "reported")
                result = service.list_backlog_items(reported=rep, project_name=args.project, planned_date=args.planned_date, search=args.search)
            elif action_name == "add":
                result = service.create_backlog_item(project_name=args.project, text=args.text, work_status=args.work_status, source_date=args.source_date, planned_date=args.planned_date)
            elif action_name == "import":
                result = service.import_report_to_backlog(args.report_id, args.project_id)
            elif action_name == "mark":
                result = service.batch_update_backlog(args.item_ids, reported=not args.unmark, reported_date=args.reported_date)
            elif action_name == "delete":
                result = service.delete_backlog_items(args.item_ids)
            elif action_name == "compose":
                result = service.compose_backlog_markdown(args.item_ids, report_date=args.report_date, mark_reported=args.mark_reported)
            elif action_name == "plan":
                result = service.plan_backlog_spread(target_dates=args.target_dates, item_ids=args.item_ids, style=args.style, instruction=args.instruction, apply=args.apply)
            elif action_name == "apply-plan":
                result = service.apply_backlog_plan(args.plan_id)
            else:
                raise KeyError(action_name)
        elif args.command == "reports":
            result = service.get_report(args.show) if args.show else service.list_reports(args.date or args.date_from, args.date or args.date_to,
                args.limit, args.offset, args.timezone, args.source, args.search)
        elif args.command == "report-job":
            if any((args.cancel, args.retry, args.pause, args.projects, args.steps, args.partial, args.diagnostics, args.resume_preview)) and not args.job_id:
                raise ReportError("invalid_request", "Specify a job ID for this operation.")
            if (args.retry_project_id or args.rewrite_all or args.approve_destination_change or args.expected_destinations) and not args.retry:
                raise ReportError("invalid_request", "Retry options require --retry.")
            if args.cancel:
                result = service.cancel_report_job(args.job_id)
            elif args.pause:
                result = service.pause_report_job(args.job_id)
            elif args.retry:
                result = service.retry_report_job(args.job_id, wait=True, project_ids=args.retry_project_id,
                    mode="all" if args.rewrite_all else "missing", approve_destination_change=args.approve_destination_change,
                    expected_destinations=json.loads(args.expected_destinations) if args.expected_destinations else None,
                    allow_local_preview=False)
            elif args.projects or args.steps:
                function = service.get_report_job_projects if args.projects else service.get_report_job_steps
                result = function(args.job_id, args.limit, args.offset)
            elif args.partial or args.diagnostics or args.resume_preview:
                function = service.export_partial_report if args.partial else service.get_report_diagnostics if args.diagnostics else service.preview_report_resume
                result = function(args.job_id, remember=False) if args.resume_preview else function(args.job_id)
            else:
                result = service.get_report_job(args.job_id) if args.job_id else service.list_report_jobs(
                    args.limit, args.date or args.date_from, args.date or args.date_to, args.offset, args.timezone, args.source, args.search)
        elif args.command == "save-snapshot":
            result = service.save_snapshot(args.report_id, args.revision, args.project_id)
        elif args.command == "snapshots":
            result = service.get_snapshot(args.show) if args.show else service.list_snapshots(args.date or args.date_from, args.date or args.date_to, args.project_id, args.timezone, args.limit, args.offset)
        elif args.command == "rewrite-report":
            result = service.rewrite_report(args.report_id, args.project_id, args.revision, args.instruction, wait=True)
        elif args.command == "simplify-report":
            result = service.simplify_report(args.report_id, args.revision, args.level, wait=True)
        elif args.command == "schedule":
            if args.run:
                service.reports.start()
                print("DidWhat daily scheduler running. Press Ctrl+C to stop.", file=sys.stderr)
                try:
                    while True:
                        time.sleep(1)
                except KeyboardInterrupt:
                    service.reports.stop()
                return 0
            result = service.run_report_schedule(wait=True) if args.once else {"schedule": service.get_report_settings()["schedule"]}
        else:
            raise KeyError(args.command)
        group_by = getattr(args, "group_by", "project")
        if args.json:
            if "content_md" in result and "projects" in result:
                from didwhat.generation import render_report
                by_date = render_report(result, group_by="date")
                result = dict(
                    result,
                    group_by=group_by,
                    content_by_date_md=by_date,
                    view_content_md=by_date if group_by == "date" else render_report(result, group_by=group_by),
                )
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif "content_md" in result:
            if result.get("stale"):
                print("Stored draft is stale; regenerate before confirmation.", file=sys.stderr)
            for warning in result.get("warnings", []):
                print(warning, file=sys.stderr)
            if result.get("evidence_issues"):
                print(f"素材核对清单保存在报告 {result['report_id']} 的 evidence_issues 字段（--json）。", file=sys.stderr)
            if "projects" in result:
                from didwhat.generation import render_report
                print(render_report(result, group_by=group_by))
            else:
                print(result["content_md"])
        elif "reports" in result:
            for report in result["reports"]:
                print(f"{report['report_id']}  {report['report_type']}  {report['date_from']} .. {report['date_to']}  revision={report['revision']}")
        elif "snapshots" in result:
            for snapshot in result["snapshots"]:
                print(f"{snapshot['snapshot_id']}  {snapshot['date_from']}  {snapshot['project_name']}  {snapshot['state']}  revision={snapshot['revision']}")
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ReportError as exc:
        job_id = getattr(exc, "job_id", None)
        if args.json:
            payload = {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
            if job_id:
                payload["job_id"] = job_id
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
            if job_id:
                print(f"job_id={job_id}  (retry: didwhat report-job {job_id} --retry)", file=sys.stderr)
        return 1
