from __future__ import annotations

import json
import asyncio
from typing import Any
from jsonschema import Draft202012Validator, ValidationError
import mcp_types as types
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, LATEST_HANDSHAKE_VERSION
from mcp.server import Server
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError

from didwhat import __version__
from didwhat.service import DidWhatService
from didwhat.mcp_stdio import envelope_error
from didwhat.report_mcp import REPORT_TOOLS, call_report_tool
from didwhat.report_dates import DATE_PRESETS

PROTOCOL_VERSION = "2024-11-05"


TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "sync_sessions",
        "description": (
            "Incrementally scan and index local AI coding harness sessions (Codex default & multi-instance, "
            "OpenCode, zCode, DSH, Pi, Antigravity CLI, Claude Code, and Orca) strictly read-only, "
            "performing cross-source deduplication and project grouping."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sources": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string"},
                    "description": "Optional list of source keys or tool names to sync (omit to sync all enabled).",
                },
                "full": {
                    "type": "boolean",
                    "description": "Force full re-scan instead of incremental sync (default: false).",
                },
            },
        },
    },
    {
        "name": "list_sources",
        "description": "List all auto-discovered local AI coding harness sources, multi-instances, and their sync status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_projects",
        "description": (
            "Return the project-first work review view for a single date or date range across all harnesses. "
            "Groups deduplicated sessions by project with tool distribution and friction/difficulty metrics."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "Single local date: 'YYYY-MM-DD', 'today', or 'yesterday'.",
                },
                "date_from": {
                    "type": "string",
                    "description": "Start date (YYYY-MM-DD) for a date range.",
                },
                "date_to": {
                    "type": "string",
                    "description": "End date (YYYY-MM-DD) for a date range.",
                },
                "preset": {
                    "type": "string",
                    "enum": list(DATE_PRESETS),
                    "description": "Quick date range preset.",
                },
                "source": {
                    "type": "string",
                    "description": "Optional filter by harness name (e.g., codex, pi, opencode, orca).",
                },
                "search": {
                    "type": "string",
                    "description": "Optional full-text search query.",
                },
                "included_only": {
                    "type": "boolean",
                    "description": "Only include sessions marked for reporting (default: false).",
                },
            },
        },
    },
    {
        "name": "query_sessions",
        "description": "Search and list deduplicated sessions filtered by date/range, project, harness source, or keyword.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Single local date: 'YYYY-MM-DD', 'today', or 'yesterday'."},
                "date_from": {"type": "string", "description": "Range start date (YYYY-MM-DD)."},
                "date_to": {"type": "string", "description": "Range end date (YYYY-MM-DD)."},
                "preset": {"type": "string", "enum": list(DATE_PRESETS)},
                "project": {"type": "string", "description": "Filter by normalized project name."},
                "source": {"type": "string", "description": "Filter by harness source tool."},
                "search": {"type": "string", "description": "Full-text search query."},
                "included_only": {"type": "boolean", "description": "Only return sessions marked included_in_report."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Max sessions to return."},
            },
        },
    },
    {
        "name": "get_session_detail",
        "description": (
            "Fetch detailed conversation messages, friction signals, and metadata for a specific session uid. "
            "Respects character budgets to avoid overflowing caller context."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "uid": {"type": "string", "description": "Session uid (or unique prefix)."},
                "max_messages": {"type": "integer", "minimum": 1, "maximum": 400, "description": "Max messages (default 80)."},
                "max_chars": {"type": "integer", "minimum": 500, "maximum": 100000, "description": "Max total chars (default 20000)."},
            },
            "required": ["uid"],
        },
    },
    {
        "name": "set_session_included",
        "description": "Mark or unmark a session as included_in_report (useful to exclude personal/scratch chats).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "uid": {"type": "string"},
                "included": {"type": "boolean"},
            },
            "required": ["uid", "included"],
        },
    },
    {
        "name": "upsert_project_rule",
        "description": "Create or update a persistent project grouping rule and immediately recompute project assignments.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Path prefix, repo name, keyword, or regex pattern."},
                "match_type": {"type": "string", "enum": ["path_prefix", "repo", "keyword", "regex"]},
                "project_name": {"type": "string", "description": "Canonical project name to assign."},
                "priority": {"type": "integer", "description": "Lower number runs first (default: 100)."},
            },
            "required": ["pattern", "match_type", "project_name"],
        },
    },
    {
        "name": "list_project_rules",
        "description": "List all configured project grouping rules.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

TOOLS_SPEC[3]["inputSchema"]["properties"].update(project_id={"type": "string"}, offset={"type": "integer", "minimum": 0})
TOOLS_SPEC[4]["inputSchema"]["properties"].update(offset={"type": "integer", "minimum": 0}, source_id={"type": "string"})
TOOLS_SPEC[4]["inputSchema"]["properties"]["char_offset"] = {"type": "integer", "minimum": 0}
TOOLS_SPEC.append({
    "name": "get_report_evidence",
    "description": "Build inclusion-scoped evidence for an explicit reporting period/timezone. Requests, observations and undated context remain distinct; no report is generated.",
    "inputSchema": {
        "type": "object", "properties": {
            "date": {"type": "string"}, "date_from": {"type": "string"}, "date_to": {"type": "string"},
            "preset": {"type": "string", "enum": list(DATE_PRESETS)},
            "timezone": {"type": "string"}, "project_id": {"type": "string"},
            "source": {"type": "string"}, "search": {"type": "string"},
            "max_chars": {"type": "integer", "minimum": 500, "maximum": 200000},
            "offset": {"type": "integer", "minimum": 0},
            "char_offset": {"type": "integer", "minimum": 0},
        },
    },
})
TOOLS_SPEC.extend([
    {
        "name": "set_source_enabled",
        "description": "Enable or disable an adapted local harness source and persist the change in config.toml.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_key": {"type": "string", "description": "Source key or tool name."},
                "enabled": {"type": "boolean", "description": "Whether the source should be enabled."},
            },
            "required": ["source_key", "enabled"],
        },
    },
    {
        "name": "get_archive_info",
        "description": "Inspect the Markdown archive directory without modifying it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_dir": {"type": "string", "description": "Optional archive directory override."},
            },
        },
    },
    {
        "name": "export_archive",
        "description": "Incrementally export sessions and saved reports into the local Markdown archive.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "full": {"type": "boolean", "description": "Rebuild all archive files (default: false)."},
                "output_dir": {"type": "string", "description": "Optional archive directory override."},
                "sources": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string"},
                    "description": "Optional list of source keys or tool names to include.",
                },
                "included_only": {
                    "type": "boolean",
                    "description": "Only export sessions marked included_in_report (default: true).",
                },
            },
        },
    },
    {
        "name": "storage_doctor",
        "description": "Read-only storage diagnostics: database/WAL size, free pages, backups, snapshots and archive.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_dir": {"type": "string", "description": "Optional archive directory to inspect."},
            },
        },
    },
    {
        "name": "compact_storage",
        "description": "Clean stale source snapshots, optimize FTS, checkpoint WAL and optionally VACUUM the local index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "clean_temp": {"type": "boolean", "description": "Clean stale source snapshots (default: true)."},
                "vacuum": {"type": "boolean", "description": "Run SQLite VACUUM (default: true)."},
            },
        },
    },
])
for spec in TOOLS_SPEC:
    spec["inputSchema"]["additionalProperties"] = False
TOOLS_SPEC.extend(REPORT_TOOLS)


def argument_error(error: ValidationError) -> str:
    path = ".".join(str(part) for part in error.absolute_path) or "arguments"
    return f"Invalid {path}: {error.validator} validation failed"


class DidWhatMCPServer:
    """One tool facade; SDK-owned lifecycle and HTTP/stdio protocol handling."""

    def __init__(self, service: DidWhatService | None = None) -> None:
        self.service = service or DidWhatService()
        self.validators = {spec["name"]: Draft202012Validator(spec["inputSchema"]) for spec in TOOLS_SPEC}
        self.server = Server("didwhat", version=__version__, on_list_tools=self._list_tools, on_call_tool=self._execute_tool,
            get_tool_input_schema=lambda name: next((spec["inputSchema"] for spec in TOOLS_SPEC if spec["name"] == name), None))

    def _call_tool(self, name: str, args: dict[str, Any]) -> Any:
        self.validators[name].validate(args)
        if name in {spec["name"] for spec in REPORT_TOOLS}:
            return call_report_tool(self.service, name, args)
        if name == "sync_sessions":
            return self.service.sync(
                source_keys=args.get("sources"),
                full_sync=bool(args.get("full", False)),
            )
        if name == "list_sources":
            return {"sources": self.service.list_sources()}
        if name == "set_source_enabled":
            return {
                "ok": True,
                "source": self.service.set_source_enabled(
                    str(args["source_key"]), bool(args["enabled"])
                ),
            }
        if name == "get_archive_info":
            return self.service.get_archive_info(output_dir=args.get("output_dir"))
        if name == "export_archive":
            return self.service.export_archive(
                full=bool(args.get("full", False)),
                output_dir=args.get("output_dir"),
                source_keys=args.get("sources"),
                included_only=bool(args.get("included_only", True)),
            )
        if name == "storage_doctor":
            return self.service.doctor_storage(output_dir=args.get("output_dir"))
        if name == "compact_storage":
            return self.service.compact_storage(
                clean_temp=bool(args.get("clean_temp", True)),
                vacuum=bool(args.get("vacuum", True)),
            )
        if name == "list_projects":
            return self.service.list_projects(
                single_date=args.get("date"),
                date_from=args.get("date_from"),
                date_to=args.get("date_to"),
                preset=args.get("preset"),
                source=args.get("source"),
                search=args.get("search"),
                included_only=bool(args.get("included_only", False)),
            )
        if name == "query_sessions":
            return self.service.query_sessions(
                single_date=args.get("date"),
                date_from=args.get("date_from"),
                date_to=args.get("date_to"),
                preset=args.get("preset"),
                project=args.get("project"),
                project_id=args.get("project_id"),
                source=args.get("source"),
                search=args.get("search"),
                included_only=bool(args.get("included_only", False)),
                limit=int(args.get("limit") or 100),
                offset=args.get("offset", 0),
            )
        if name == "get_session_detail":
            detail = self.service.get_session_detail(
                uid=str(args["uid"]),
                max_messages=int(args.get("max_messages") or 80),
                max_chars=int(args.get("max_chars") or 20000),
                offset=args.get("offset", 0),
                source_id=args.get("source_id"),
                char_offset=args.get("char_offset", 0),
            )
            if detail is None:
                raise ValueError(f"Session not found: {args['uid']}")
            return detail
        if name == "set_session_included":
            ok = self.service.set_session_included(str(args["uid"]), bool(args["included"]))
            return {"updated": ok}
        if name == "upsert_project_rule":
            return self.service.upsert_project_rule(
                pattern=str(args["pattern"]),
                match_type=str(args["match_type"]),
                project_name=str(args["project_name"]),
                priority=args.get("priority", 100),
            )
        if name == "list_project_rules":
            return {"rules": self.service.list_project_rules()}
        if name == "get_report_evidence":
            return self.service.get_report_evidence(
                single_date=args.get("date"), date_from=args.get("date_from"), date_to=args.get("date_to"),
                preset=args.get("preset"), timezone=args.get("timezone", "local"), project_id=args.get("project_id"),
                source=args.get("source"), search=args.get("search"), max_chars=args.get("max_chars", 48000), offset=args.get("offset", 0),
                char_offset=args.get("char_offset", 0),
            )
        raise KeyError(f"Unknown tool: {name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Compatibility helper for in-process callers; wire transports use the official SDK."""
        error = envelope_error(msg)
        request_id = msg.get("id") if isinstance(msg, dict) and type(msg.get("id")) in (str, int) else None

        def rpc_error(code: int, message: str):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

        if error:
            return rpc_error(-32600, error)
        if "id" not in msg:
            return None
        method = msg.get("method")
        params = msg.get("params", {})
        if not isinstance(params, dict):
            return rpc_error(-32602, "MCP parameters must be an object")
        if method == "initialize":
            offered = params.get("protocolVersion", PROTOCOL_VERSION)
            if not isinstance(offered, str):
                return rpc_error(-32602, "protocolVersion must be a string")
            negotiated = offered if offered in HANDSHAKE_PROTOCOL_VERSIONS else LATEST_HANDSHAKE_VERSION
            result = {
                "protocolVersion": negotiated, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "didwhat", "version": __version__},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS_SPEC}
        elif method == "tools/call":
            if not isinstance(params.get("name"), str) or not isinstance(params.get("arguments", {}), dict):
                return rpc_error(-32602, "Expected tool name and object arguments")
            try:
                data = self._call_tool(params["name"], params.get("arguments", {}))
                result = self._tool_result(data).model_dump(by_alias=True, exclude_none=True)
            except ValidationError as exc:
                return rpc_error(-32602, argument_error(exc))
            except KeyError:
                return rpc_error(-32602, "Unknown tool")
            except Exception as exc:
                result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        else:
            return rpc_error(-32601, f"Method not found: {method}")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _tool_result(data: Any) -> types.CallToolResult:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
            structured_content=data if isinstance(data, dict) else None,
            is_error=isinstance(data, dict) and data.get("ok") is False,
        )

    async def _list_tools(self, ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[types.Tool.model_validate(spec) for spec in TOOLS_SPEC])

    async def _execute_tool(self, ctx, params) -> types.CallToolResult:
        try:
            data = await asyncio.to_thread(self._call_tool, params.name, params.arguments or {})
        except ValidationError as exc:
            raise MCPError(code=-32602, message=argument_error(exc)) from exc
        except KeyError as exc:
            raise MCPError(code=-32602, message="Unknown tool") from exc
        except Exception as exc:
            return types.CallToolResult(content=[types.TextContent(type="text", text=str(exc))], is_error=True)
        return self._tool_result(data)

    def http_app(self, host: str, port: int, remote: bool = False):
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=not remote,
            allowed_hosts=["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"],
            allowed_origins=[f"http://{name}:{p}" for name in ("127.0.0.1", "localhost", "[::1]") for p in (port, 5173)],
        )
        return self.server.streamable_http_app(
            streamable_http_path="/mcp", json_response=True, stateless_http=True,
            transport_security=security, host=host,
        )

    def run_stdio(self) -> None:
        from didwhat.mcp_stdio import run_stdio
        self.service.reports.start()
        try:
            run_stdio(self.server)
        finally:
            self.service.reports.stop()
