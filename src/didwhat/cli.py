from __future__ import annotations

import argparse
import io
import json
import sys
from datetime import datetime
from typing import Any

from didwhat import __version__
from didwhat.config import DidWhatConfig
from didwhat.export_archive import get_archive_dir, validate_archive_dir
from didwhat.service import DidWhatService
from didwhat.report_dates import DATE_PRESETS


def _ensure_utf8_stdio() -> None:
    if sys.platform == "win32":
        try:
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            if hasattr(sys.stderr, "reconfigure"):
                sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _fmt_time(ts_ms: int | None) -> str:
    if not ts_ms:
        return "-"
    try:
        return datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "-"


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="didwhat",
        description="DidWhat — Local-first multi-harness AI session reviewer & report workbench.",
    )
    p.add_argument("--version", action="version", version=f"didwhat {__version__}")
    p.add_argument("--db", help="Override SQLite database path.")
    sub = p.add_subparsers(dest="command", required=True)

    p_runtime = sub.add_parser("runtime", help="Show the running build, code/index paths and supported capabilities.")
    p_runtime.add_argument("--json", action="store_true")

    p_usage = sub.add_parser("usage", help="Show dated model tokens/cache usage and report-call statistics.")
    p_usage.add_argument("--date")
    p_usage.add_argument("--from", dest="date_from")
    p_usage.add_argument("--to", dest="date_to")
    p_usage.add_argument("--preset", choices=DATE_PRESETS)
    p_usage.add_argument("--all", dest="all_time", action="store_true")
    p_usage.add_argument("--timezone", default="local")
    p_usage.add_argument("--scope", choices=["sessions", "reports"], default="sessions")
    p_usage.add_argument("--source")
    p_usage.add_argument("--model")
    p_usage.add_argument("--project-id")
    p_usage.add_argument("--json", action="store_true")

    # sync
    p_sync = sub.add_parser("sync", help="Scan and sync sessions from discovered AI harnesses.")
    p_sync.add_argument("--full", action="store_true", help="Force full re-scan ignoring incremental cursors.")
    p_sync.add_argument("--source", action="append", help="Limit sync to specific source key or tool (repeatable).")
    p_sync.add_argument("--json", action="store_true", help="Output JSON.")

    # sources
    p_src = sub.add_parser("sources", help="List auto-discovered local AI harness sources, or enable/disable one.")
    p_src.add_argument("--json", action="store_true", help="Output JSON.")
    p_src.add_argument("action", nargs="?", choices=["enable", "disable"], help="Enable or disable a source.")
    p_src.add_argument("source_key", nargs="?", help="Source key or tool name for enable/disable.")

    p_archive = sub.add_parser("archive", help="Show summary information for the Markdown archive directory.")
    p_archive.add_argument("--out", help="Override archive output directory.")
    p_archive.add_argument("--json", action="store_true", help="Output JSON.")

    p_export = sub.add_parser("export", help="Incrementally export sessions and reports to the Markdown archive.")
    p_export.add_argument("--full", action="store_true", help="Rebuild all archive files from scratch.")
    p_export.add_argument("--out", help="Override archive output directory.")
    p_export.add_argument("--source", action="append", help="Limit export to specific source key or tool (repeatable).")
    p_export.add_argument("--all-sessions", action="store_true", help="Include sessions not marked for reporting.")
    p_export.add_argument("--json", action="store_true", help="Output JSON.")

    p_doctor = sub.add_parser("doctor", help="Inspect storage footprint and hygiene recommendations (read-only).")
    p_doctor.add_argument("--out", help="Archive directory to inspect.")
    p_doctor.add_argument("--json", action="store_true", help="Output JSON.")

    p_compact = sub.add_parser("compact", help="Clean stale snapshots and optimize/compact the local index.")
    p_compact.add_argument("--no-clean-temp", action="store_true", help="Skip stale source snapshot cleanup.")
    p_compact.add_argument("--no-vacuum", action="store_true", help="Skip SQLite VACUUM.")
    p_compact.add_argument("--json", action="store_true", help="Output JSON.")

    # projects
    p_proj = sub.add_parser("projects", help="Show project-first work summary for a date or date range.")
    p_proj.add_argument("--date", help="Single date: YYYY-MM-DD, 'today', or 'yesterday'.")
    p_proj.add_argument("--from", dest="date_from", help="Range start date (YYYY-MM-DD).")
    p_proj.add_argument("--to", dest="date_to", help="Range end date (YYYY-MM-DD).")
    p_proj.add_argument("--preset", choices=DATE_PRESETS)
    p_proj.add_argument("--source", help="Filter by harness tool.")
    p_proj.add_argument("--search", help="Full-text search query.")
    p_proj.add_argument("--included-only", action="store_true", help="Only sessions marked for report.")
    p_proj.add_argument("--json", action="store_true", help="Output JSON.")

    # list
    p_list = sub.add_parser("list", help="List deduplicated sessions for a date or date range.")
    p_list.add_argument("--date", help="Single date: YYYY-MM-DD, 'today', or 'yesterday'.")
    p_list.add_argument("--from", dest="date_from", help="Range start date (YYYY-MM-DD).")
    p_list.add_argument("--to", dest="date_to", help="Range end date (YYYY-MM-DD).")
    p_list.add_argument("--preset", choices=DATE_PRESETS)
    p_list.add_argument("--project", help="Filter by project name.")
    p_list.add_argument("--project-id", help="Select a stable project ID when names are ambiguous.")
    p_list.add_argument("--source", help="Filter by harness tool.")
    p_list.add_argument("--search", help="Full-text search query.")
    p_list.add_argument("--included-only", action="store_true")
    p_list.add_argument("--limit", type=int, default=100)
    p_list.add_argument("--offset", type=int, default=0)
    p_list.add_argument("--json", action="store_true", help="Output JSON.")

    # show
    p_show = sub.add_parser("show", help="Show detailed conversation and friction info for a session.")
    p_show.add_argument("uid", help="Session uid or prefix.")
    p_show.add_argument("--max-messages", type=int, default=80)
    p_show.add_argument("--max-chars", type=int, default=32000)
    p_show.add_argument("--offset", type=int, default=0)
    p_show.add_argument("--char-offset", type=int, default=0)
    p_show.add_argument("--source-id", help="Choose a source identity from the detail provenance list.")
    p_show.add_argument("--json", action="store_true", help="Output JSON.")

    # map-project
    p_map = sub.add_parser("map-project", help="Add or update a project grouping rule.")
    p_map.add_argument("--pattern", required=True, help="Path prefix, repo name, keyword, or regex.")
    p_map.add_argument("--match-type", default="path_prefix", choices=["path_prefix", "repo", "keyword", "regex"])
    p_map.add_argument("--project", required=True, help="Target canonical project name.")
    p_map.add_argument("--priority", type=int, default=100)
    p_map.add_argument("--json", action="store_true", help="Output JSON.")

    # rules
    p_rules = sub.add_parser("rules", help="List configured project mapping rules.")
    p_rules.add_argument("--json", action="store_true", help="Output JSON.")

    # serve
    p_serve = sub.add_parser("serve", help="Start local REST API and Web UI server.")
    p_serve.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1).")
    p_serve.add_argument("--port", type=int, default=None, help="Bind port (default: 3890).")
    p_serve.add_argument("--no-sync", action="store_true", help="Skip initial incremental sync on startup.")

    # mcp
    sub.add_parser("mcp", help="Run native MCP server over stdio.")

    p_evidence = sub.add_parser("evidence", help="Read period/timezone-scoped report evidence from included sessions.")
    p_evidence.add_argument("--date")
    p_evidence.add_argument("--from", dest="date_from")
    p_evidence.add_argument("--to", dest="date_to")
    p_evidence.add_argument("--preset", choices=DATE_PRESETS)
    p_evidence.add_argument("--timezone", default="local")
    p_evidence.add_argument("--project-id")
    p_evidence.add_argument("--source")
    p_evidence.add_argument("--search")
    p_evidence.add_argument("--max-chars", type=int, default=48000)
    p_evidence.add_argument("--offset", type=int, default=0)
    p_evidence.add_argument("--char-offset", type=int, default=0)
    p_evidence.add_argument("--json", action="store_true")

    from didwhat.report_cli import add_report_parsers
    add_report_parsers(sub)
    return p


def _main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    from pathlib import Path

    cfg = DidWhatConfig.load(db_path=Path(args.db).expanduser() if args.db else None)
    if args.command == "runtime":
        from didwhat.runtime import runtime_info
        value = runtime_info(cfg.db_path)
        if args.json:
            _print_json(value)
        else:
            print(f"DidWhat {value['version']} · {value['build_id']}\nCode: {value['code_path']}\nIndex: {value['db_path']}")
        return 0

    svc = DidWhatService(cfg)
    if args.command in {"archive", "export", "doctor"}:
        validate_archive_dir(get_archive_dir(cfg, args.out))
    if args.command == "usage":
        value = svc.get_model_usage(**{key: getattr(args, key) for key in
            ("date", "date_from", "date_to", "preset", "timezone", "scope", "source", "model", "project_id", "all_time")})
        if args.json:
            _print_json(value)
        else:
            print(f"模型用量 · {value['date_from'] or '全部'} 至 {value['date_to'] or '全部'} · {value['timezone']}")
            for row in value["models"]:
                print(f"{row['model']}  Token {row['total_tokens'] if row['total_tokens'] is not None else '未提供'}  记录 {row['record_count']}  失败 {row['failed_count']}")
            if value["unallocated"]["total_tokens"]:
                print(f"另有会话累计 {value['unallocated']['total_tokens']:,} Token，未分日，不计入以上总量。")
        return 0
    from didwhat.report_cli import REPORT_COMMANDS, run_report_command
    if args.command in REPORT_COMMANDS:
        return run_report_command(args, svc)

    if args.command == "mcp":
        from didwhat.mcp_server import DidWhatMCPServer
        DidWhatMCPServer(svc).run_stdio()
        return 0

    if args.command == "serve":
        import uvicorn

        from didwhat.api import create_app

        host = args.host or cfg.host
        port = args.port or cfg.port
        cfg.host, cfg.port = host, port
        app = create_app(svc)
        if not args.no_sync:
            initial = svc.sync()
            if not initial["ok"]:
                print("Initial sync has failures; inspect data-source status before exporting a report.", file=sys.stderr)
        address = f"[{host}]" if ":" in host else host
        print(f"DidWhat server running at http://{address}:{port}")
        uvicorn.run(app, host=host, port=port, log_level="info")
        return 0

    if args.command == "sync":
        res = svc.sync(source_keys=args.source, full_sync=args.full)
        if args.json:
            _print_json(res)
            return 0 if res["ok"] else 1
        print(
            f"Sync {res['status']}: scanned={res['total_scanned']} upserted={res['total_upserted']} merged={res['total_merged']}"
        )
        for s in res["sources"]:
            err = f" ({s['error']})" if s.get("error") else ""
            print(
                f"  - {s['source_key']:<22} [{s['status']:<7}] scanned={s['scanned']:<4} merged={s['merged']:<3} {s['duration_ms']}ms{err}"
            )
        info = svc.get_archive_info()
        index_status = (
            "INDEX.md present"
            if Path(info["index_path"]).is_file()
            else "INDEX.md not built; run `didwhat export` to build/update it"
        )
        print(f"Archive: {info['archive_dir']} ({index_status})")
        return 0 if res["ok"] else 1

    if args.command == "sources":
        if getattr(args, "action", None):
            if not getattr(args, "source_key", None):
                raise ValueError(f"sources {args.action} requires a source key")
            source = svc.set_source_enabled(args.source_key, args.action == "enable")
            if args.json:
                _print_json({"ok": True, "source": source})
            else:
                state = "enabled" if source.get("enabled") else "disabled"
                print(f"Source {source['source_key']}: {state}")
            return 0
        rows = svc.list_sources()
        if args.json:
            _print_json({"sources": rows})
            return 0
        for s in rows:
            if not s.get("adapted", True):
                flag = "UNADAPTED"
            elif not s["enabled"]:
                flag = "DISABLED"
            else:
                flag = {"unsupported": "UNSUPPORTED", "error": "ERROR", "partial": "PARTIAL", "syncing": "SYNCING"}.get(s["last_status"], "OK" if s["exists"] else "MISSING")
            suffix = ""
            if not s.get("adapted", True):
                suffix = f"  [{s.get('status_hint') or 'detected_unadapted'}: {s.get('detected_reason') or 'detected on disk'}]"
            print(
                f"  {s['source_key']:<22} {flag:<10} sessions={s['session_count']:<5} {s['display_name']}  ({s['path']}){suffix}"
            )
        return 0

    if args.command == "archive":
        info = svc.get_archive_info(output_dir=args.out)
        if args.json:
            _print_json(info)
            return 0
        print(f"Archive directory: {info['archive_dir']}")
        print(f"Index: {info['index_path']}")
        print(
            f"Exists: {'yes' if info['exists'] else 'no'} | "
            f"Manifest: {'yes' if info['manifest_present'] else 'no'} | "
            f"Sessions: {info['session_count']} | Reports: {info['report_count']} | "
            f"Bytes: {info['total_bytes']}"
        )
        if info["sources_included"]:
            print(f"Included sources: {', '.join(info['sources_included'])}")
        if info["sources_excluded"]:
            print(f"Excluded sources: {', '.join(info['sources_excluded'])}")
        return 0

    if args.command == "export":
        res = svc.export_archive(
            full=args.full,
            output_dir=args.out,
            source_keys=args.source,
            included_only=not args.all_sessions,
        )
        if args.json:
            _print_json(res)
            return 0
        print(
            f"Export ({res['mode']}): sessions written={res['sessions_written']} "
            f"skipped={res['sessions_skipped']} removed={res['sessions_removed']} | "
            f"reports written={res['reports_written']} skipped={res['reports_skipped']} "
            f"removed={res['reports_removed']}"
        )
        print(f"Archive directory: {res['archive_dir']}")
        print(f"Index: {res['index_path']}")
        print(
            f"Manifest: {res['manifest_path']} | Total bytes: {res['total_bytes']} | "
            f"{res['duration_ms']}ms"
        )
        return 0

    if args.command == "doctor":
        report = svc.doctor_storage(output_dir=args.out)
        if args.json:
            _print_json(report)
            return 0
        print(f"Database: {report['db_path']}")
        print(
            f"Size: db={report['db_bytes']}B wal={report['wal_bytes']}B "
            f"freelist={report['freelist_bytes']}B ({report['freelist_count']} pages, "
            f"{report['page_size']}B/page) | schema=v{report['schema_version']}"
        )
        print("Tables: " + ", ".join(f"{key}={value}" for key, value in report["table_counts"].items()))
        print(
            f"Backups: {len(report['backup_files'])} | Stale snapshots: "
            f"{report['stale_snapshots']['count']} ({report['stale_snapshots']['bytes']}B)"
        )
        archive = report["archive"]
        print(
            f"Archive: {archive['dir']} (exists={'yes' if archive['exists'] else 'no'}, "
            f"files={archive['file_count']}, bytes={archive['bytes']})"
        )
        print("Recommendations:")
        for rec in report["recommendations"]:
            print(f"  - {rec}")
        return 0

    if args.command == "compact":
        res = svc.compact_storage(
            clean_temp=not args.no_clean_temp,
            vacuum=not args.no_vacuum,
        )
        if args.json:
            _print_json(res)
            return 0
        print(
            f"Compact: {res['before_bytes']}B -> {res['after_bytes']}B "
            f"(reclaimed {res['reclaimed_bytes']}B) | snapshots cleaned={res['cleaned_snapshots']} | "
            f"vacuumed={res['vacuumed']} | wal_checkpointed={res['wal_checkpointed']}"
        )
        return 0

    if args.command == "projects":
        res = svc.list_projects(
            single_date=args.date,
            date_from=args.date_from,
            date_to=args.date_to,
            preset=args.preset,
            source=args.source,
            search=args.search,
            included_only=args.included_only,
        )
        if args.json:
            _print_json(res)
            return 0
        ov = res["overview"]
        dr = f"{res['date_from']} .. {res['date_to']}" if res["date_from"] else "ALL TIME"
        print(
            f"Range: {dr} | Projects: {ov['project_count']} | Sessions: {ov['session_count']} "
            f"(merged={ov['merged_cross_source_count']}, friction={ov['friction_events']})"
        )
        for p in res["projects"]:
            srcs = ", ".join(p["sources"])
            print(
                f"\n## {p['project_name']}  [{p['session_count']} sessions | turns={p['turn_count']} | friction={p['friction_events']} | {srcs}]"
            )
            for s in p["sessions"][:15]:
                inc = "✓" if s["included_in_report"] else "×"
                src_s = "+".join(s["sources"])
                print(f"  [{inc}] {s['uid'][:8]} {_fmt_time(s['ended_at_ms'])} ({src_s}) {s['title']}")
        return 0

    if args.command == "list":
        res = svc.query_sessions(
            single_date=args.date,
            date_from=args.date_from,
            date_to=args.date_to,
            preset=args.preset,
            project=args.project,
            project_id=args.project_id,
            source=args.source,
            search=args.search,
            included_only=args.included_only,
            limit=args.limit,
            offset=args.offset,
        )
        if args.json:
            _print_json(res)
            return 0
        print(f"Total: {res['total']} sessions (showing {len(res['sessions'])})")
        for s in res["sessions"]:
            src_s = "+".join(s["sources"])
            print(f"  {s['uid'][:8]}  {_fmt_time(s['ended_at_ms'])}  [{s['project_name']}] ({src_s})  {s['title']}")
        return 0

    if args.command == "show":
        detail = svc.get_session_detail(args.uid, max_messages=args.max_messages, max_chars=args.max_chars,
            offset=args.offset, char_offset=args.char_offset, source_id=args.source_id)
        if detail is None:
            print(f"Session not found: {args.uid}", file=sys.stderr)
            return 1
        if args.json:
            _print_json(detail)
            return 0
        print(f"# {detail['title']}")
        print(
            f"UID: {detail['uid']} | Project: {detail['project_name']} | Sources: {', '.join(detail['sources'])}"
        )
        print(
            f"Time: {_fmt_time(detail['started_at_ms'])} -> {_fmt_time(detail['ended_at_ms'])} | CWD: {detail['cwd'] or '-'}"
        )
        fr = detail["friction"]
        print(
            f"Metrics: turns={detail['turn_count']} tools={detail['tool_call_count']} "
            f"errors={fr.get('tool_error_count', 0)} retries={fr.get('retry_count', 0)}"
        )
        if fr.get("highlights"):
            print("Friction highlights:")
            for h in fr["highlights"][:5]:
                print(f"  - {h}")
        print("\n--- Messages ---")
        for m in detail["messages"]:
            print(f"\n[{m['role'].upper()}] {m['content'][:800]}")
        if detail["messages_truncated"]:
            print(f"\nPartial evidence. Next offset: {detail['next_offset']}, char offset: {detail['next_char_offset']}; use --json for provenance.")
        return 0

    if args.command == "evidence":
        result = svc.get_report_evidence(args.date, args.date_from, args.date_to, args.preset,
            args.timezone, args.project_id, args.source, args.search, args.max_chars, args.offset, args.char_offset)
        if args.json:
            _print_json(result)
        else:
            print(f"Period: {result['date_from']} .. {result['date_to']} ({result['timezone']})")
            for project in result["projects"]:
                print(f"\n# {project['project_name']} [{project['session_count']} sessions, {project['turn_count']} dated turns]")
                for event in project["evidence"]:
                    print(f"  [{event['scope']}] {event['uid'][:8]}:{event['seq']} ({event['role']}) {event['content'][:160]}")
            if not result["complete"]:
                print("\nEvidence is partial. Use --json for coverage, source errors, and pagination metadata.")
        return 0

    if args.command == "map-project":
        res = svc.upsert_project_rule(args.pattern, args.match_type, args.project, args.priority)
        if args.json:
            _print_json(res)
            return 0
        print(f"Saved rule #{res['rule_id']} -> '{args.project}' (recomputed {res['recomputed_sessions']} sessions)")
        return 0

    if args.command == "rules":
        rows = svc.list_project_rules()
        if args.json:
            _print_json({"rules": rows})
            return 0
        if not rows:
            print("No custom project rules configured.")
            return 0
        for r in rows:
            print(f"  #{r['id']} [p={r['priority']}] {r['match_type']}: '{r['pattern']}' -> {r['project_name']}")
        return 0

    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
