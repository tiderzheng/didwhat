from __future__ import annotations

import json
import re
from dataclasses import asdict, fields
from datetime import date as date_cls
from pathlib import Path
from typing import Any, Iterable

from didwhat import config as config_module
from didwhat import disk_hygiene as disk_hygiene_module
from didwhat import export_archive as export_archive_module
from didwhat.config import DidWhatConfig, discover_sources
from didwhat.storage import DidWhatStore
from didwhat.sync import recompute_all_projects, recompute_projects, run_sync
from didwhat.pagination import budget_page
from didwhat.source_filter import provenance_filter


def resolve_date_range(
    single_date: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    preset: str | None = None,
    *, timezone: str | None = None,
) -> tuple[str | None, str | None]:
    from didwhat.report_dates import resolve_dates
    from didwhat.report_models import local_now
    today = date_cls.today() if timezone is None else local_now(timezone).date()
    return resolve_dates(single_date, date_from, date_to, preset, today=today)


def _row_to_session_summary(row: Any) -> dict[str, Any]:
    sources = json.loads(row["sources_json"] or "[]")
    friction = json.loads(row["friction_json"] or "{}")
    meta = json.loads(row["meta_json"] or "{}")
    return {
        "uid": row["uid"],
        "primary_source_tool": row["primary_source_tool"],
        "primary_instance": row["primary_instance"],
        "native_session_id": row["native_session_id"],
        "sources": sources,
        "is_merged": len(sources) > 1,
        "started_at_ms": int(row["started_at_ms"]),
        "ended_at_ms": int(row["ended_at_ms"]),
        "primary_date": row["primary_date"],
        "cwd": row["cwd"],
        "git_repo": row["git_repo"],
        "git_branch": row["git_branch"],
        "project_key": row["project_key"],
        "project_id": row["project_id"],
        "project_name": row["project_name"],
        "project_override": row["project_override"],
        "title": row["title"],
        "first_user_prompt": row["first_user_prompt"],
        "summary": row["summary"],
        "model": row["model"],
        "turn_count": int(row["turn_count"]),
        "message_count": int(row["message_count"]),
        "stored_message_count": int(row["stored_message_count"]) if "stored_message_count" in row.keys() else int(row["message_count"]),
        "evidence_revision": int(row["evidence_revision"]),
        "tool_call_count": int(row["tool_call_count"]),
        "tokens_used": int(row["tokens_used"]),
        "friction": friction,
        "meta": meta,
        "included_in_report": bool(row["included_in_report"]),
    }


class DidWhatService:
    """Unified application service shared by CLI, MCP Server, and REST API."""

    def __init__(self, config: DidWhatConfig | None = None) -> None:
        self.config = config or DidWhatConfig.load()
        self.store = DidWhatStore(self.config.db_path)
        from didwhat.report_manager import ReportManager
        from didwhat.report_backlog import BacklogManager
        self.reports = ReportManager(self)
        self.backlog = BacklogManager(self)

    def sync(
        self,
        source_keys: Iterable[str] | None = None,
        full_sync: bool = False,
        progress=None,
    ) -> dict[str, Any]:
        results = run_sync(self.store, self.config, source_keys=source_keys, full_sync=full_sync, progress=progress)
        from didwhat.report_background import schedule_preprocessing
        schedule_preprocessing(self.reports, after_sync=True)
        failed = [r for r in results if r.error or r.status in {"error", "partial"}]
        return {
            "ok": not failed,
            "status": "partial" if failed and any(r.status == "ok" or r.upserted for r in results) else "error" if failed else "ok",
            "full_sync": full_sync,
            "total_scanned": sum(r.scanned for r in results),
            "total_upserted": sum(r.upserted for r in results),
            "total_merged": sum(r.merged for r in results),
            "sources": [asdict(r) for r in results],
        }

    def list_sources(self) -> list[dict[str, Any]]:
        discovered = discover_sources(self.config)
        stored = {r["source_key"]: r for r in self.store.list_sources()}
        out: list[dict[str, Any]] = []
        for d in discovered:
            st = stored.get(d.key) or {}
            adapted = bool(getattr(d, "adapted", True))
            status_hint = getattr(d, "status_hint", "") or ""
            detected_reason = getattr(d, "detected_reason", "") or ""
            enabled = bool(d.enabled) if adapted else False
            if not adapted:
                last_status = status_hint or "detected_unadapted"
            else:
                last_status = st.get("last_status") or (
                    "unsupported" if d.extra.get("unsupported_reason") else "ready" if d.exists else "missing"
                )
            out.append(
                {
                    "source_key": d.key,
                    "tool": d.tool,
                    "instance_name": d.instance_name,
                    "display_name": d.display_name,
                    "path": d.path,
                    "exists": d.exists,
                    "enabled": enabled,
                    "last_sync_at_ms": st.get("last_sync_at_ms"),
                    "last_status": last_status,
                    "last_error": st.get("last_error") or d.extra.get("unsupported_reason"),
                    "session_count": int(st.get("session_count") or 0),
                    "adapted": adapted,
                    "status_hint": status_hint,
                    "detected_reason": detected_reason,
                }
            )
        return out

    def set_source_enabled(self, source_key: str, enabled: bool) -> dict[str, Any]:
        reloaded = config_module.set_source_enabled(self.config, source_key, enabled)
        for field_info in fields(reloaded):
            setattr(self.config, field_info.name, getattr(reloaded, field_info.name))

        discovered = discover_sources(self.config)
        raw_key = str(source_key).strip().casefold()
        targets = [d for d in discovered if d.key.casefold() == raw_key]
        if not targets:
            targets = [d for d in discovered if d.adapted and d.tool.casefold() == raw_key]

        refreshed_keys: list[str] = []
        with self.store.batch() as conn:
            for desc in targets:
                if not desc.adapted:
                    continue
                refreshed_keys.append(desc.key)
                fallback_status = desc.status_hint or (
                    "unsupported"
                    if desc.extra.get("unsupported_reason")
                    else "ready" if desc.exists else "missing"
                )
                existing = conn.execute(
                    "SELECT last_status FROM sources WHERE source_key=?", (desc.key,)
                ).fetchone()
                if existing is None:
                    status = "disabled" if not desc.enabled else fallback_status
                    conn.execute(
                        """INSERT INTO sources(source_key, tool, instance_name, display_name, path,
                               exists_flag, enabled, last_status, session_count)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                        (
                            desc.key, desc.tool, desc.instance_name, desc.display_name,
                            desc.path, 1 if desc.exists else 0,
                            1 if desc.enabled else 0, status,
                        ),
                    )
                else:
                    previous = existing["last_status"]
                    if not desc.enabled:
                        status = "disabled"
                    elif previous and previous != "disabled":
                        status = previous
                    else:
                        status = fallback_status
                    conn.execute(
                        """UPDATE sources SET tool=?, instance_name=?, display_name=?, path=?,
                               exists_flag=?, enabled=?, last_status=? WHERE source_key=?""",
                        (
                            desc.tool, desc.instance_name, desc.display_name, desc.path,
                            1 if desc.exists else 0, 1 if desc.enabled else 0,
                            status, desc.key,
                        ),
                    )

        rows = self.list_sources()
        for row in rows:
            if row["source_key"] in refreshed_keys:
                return row
        for row in rows:
            if row["source_key"].casefold() == raw_key:
                return row
        raise ValueError(f"Unknown source after update: {source_key}")

    def get_archive_info(self, output_dir: str | Path | None = None) -> dict[str, Any]:
        return export_archive_module.get_archive_info(self.config, output_dir=output_dir)

    def export_archive(
        self,
        full: bool = False,
        output_dir: str | Path | None = None,
        source_keys: Iterable[str] | None = None,
        included_only: bool = True,
        max_tool_output_chars: int = 2000,
    ) -> dict[str, Any]:
        return export_archive_module.export_archive(
            self.store,
            self.config,
            output_dir=output_dir,
            full=full,
            source_keys=source_keys,
            included_only=included_only,
            max_tool_output_chars=max_tool_output_chars,
        )

    def doctor_storage(self, output_dir: str | Path | None = None) -> dict[str, Any]:
        archive_dir = export_archive_module.get_archive_dir(self.config, output_dir)
        return disk_hygiene_module.diagnose_storage(
            self.store, self.config, archive_dir=archive_dir
        )

    def compact_storage(self, clean_temp: bool = True, vacuum: bool = True) -> dict[str, Any]:
        return disk_hygiene_module.compact_storage(
            self.store, self.config, clean_temp=clean_temp, vacuum=vacuum
        )

    def get_runtime_info(self):
        from didwhat.runtime import runtime_info
        return runtime_info(self.config.db_path)

    def get_model_usage(self, **filters):
        from didwhat.model_usage import get_usage
        return get_usage(self, **filters)

    def _build_session_filter_sql(
        self,
        date_from: str | None,
        date_to: str | None,
        project: str | None = None,
        source: str | None = None,
        search: str | None = None,
        included_only: bool = False,
        project_id: str | None = None,
    ) -> tuple[str, list[Any]]:
        where: list[str] = ["1=1"]
        params: list[Any] = []

        if date_from and date_to:
            where.append(
                "EXISTS (SELECT 1 FROM session_dates sd WHERE sd.session_uid = s.uid AND sd.local_date BETWEEN ? AND ?)"
            )
            params.extend([date_from, date_to])

        if project:
            with self.store.connection() as conn:
                matches = conn.execute("SELECT DISTINCT project_id FROM sessions WHERE lower(project_name)=lower(?) LIMIT 2", (project.strip(),)).fetchall()
            if len(matches) > 1 and not project_id:
                raise ValueError(f"Project name is ambiguous: {project}; use project_id")
            where.append("LOWER(s.project_name) = LOWER(?)")
            params.append(project.strip())
        if project_id:
            where.append("s.project_id = ?")
            params.append(self.store.canonical_project_id(project_id))

        if source:
            clause, source_params = provenance_filter(source)
            where.append(f"EXISTS(SELECT 1 FROM session_provenance p WHERE p.session_uid=s.uid AND {clause})")
            params.extend(source_params)

        if included_only:
            where.append("s.included_in_report = 1")

        if search and search.strip():
            if "\x00" in search:
                raise ValueError("Search text must not contain NUL characters")
            q = search.strip().replace('"', '""')
            where.append("s.uid IN (SELECT uid FROM sessions_fts WHERE sessions_fts MATCH ?)")
            params.append(f'"{q}"')

        return " AND ".join(where), params

    def query_sessions(
        self,
        single_date: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        preset: str | None = None,
        project: str | None = None,
        source: str | None = None,
        search: str | None = None,
        included_only: bool = False,
        limit: int = 200,
        offset: int = 0,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        d_from, d_to = resolve_date_range(single_date, date_from, date_to, preset)
        with self.store.connection() as conn:
            where_sql, params = self._build_session_filter_sql(
                d_from, d_to, project=project, source=source, search=search, included_only=included_only, project_id=project_id
            )
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM sessions s WHERE {where_sql}", params).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT s.*, (SELECT count(*) FROM session_messages WHERE session_uid=s.uid) AS stored_message_count FROM sessions s
                WHERE {where_sql}
                ORDER BY s.ended_at_ms DESC
                LIMIT ? OFFSET ?
                """,
                params + [max(1, min(limit, 1000)), max(0, offset)],
            ).fetchall()

        return {
            "date_from": d_from,
            "date_to": d_to,
            "date_filter_scope": "active_sessions",
            "counter_scope": "session",
            "total": total,
            "sessions": [_row_to_session_summary(r) for r in rows],
        }

    def list_projects(
        self,
        single_date: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        preset: str | None = None,
        source: str | None = None,
        search: str | None = None,
        included_only: bool = False,
    ) -> dict[str, Any]:
        """Primary project-first review view: groups sessions by normalized project."""
        d_from, d_to = resolve_date_range(single_date, date_from, date_to, preset)
        where_sql, params = self._build_session_filter_sql(
            d_from, d_to, source=source, search=search, included_only=included_only
        )
        with self.store.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT s.*, (SELECT count(*) FROM session_messages WHERE session_uid=s.uid) AS stored_message_count FROM sessions s
                WHERE {where_sql}
                ORDER BY s.ended_at_ms DESC
                """,
                params,
            ).fetchall()

        groups: dict[str, dict[str, Any]] = {}
        source_totals: dict[str, int] = {}
        total_friction_errors = 0
        included_count = 0
        merged_count = 0

        for r in rows:
            s = _row_to_session_summary(r)
            pname = s["project_name"]
            identity = s["project_id"]
            if s["included_in_report"]:
                included_count += 1
            if s["is_merged"]:
                merged_count += 1
            for src_tag in s["sources"]:
                source_totals[src_tag] = source_totals.get(src_tag, 0) + 1

            f = s["friction"]
            errs = int(f.get("tool_error_count", 0)) + int(f.get("retry_count", 0))
            total_friction_errors += errs

            g = groups.get(identity)
            if g is None:
                g = {
                    "project_name": pname,
                    "project_key": s["project_key"],
                    "project_id": identity,
                    "session_count": 0,
                    "included_count": 0,
                    "turn_count": 0,
                    "tool_call_count": 0,
                    "friction_events": 0,
                    "files_changed": 0,
                    "additions": 0,
                    "deletions": 0,
                    "earliest_at_ms": s["started_at_ms"],
                    "latest_at_ms": s["ended_at_ms"],
                    "sources": set(),
                    "cwds": set(),
                    "branches": set(),
                    "sessions": [],
                }
                groups[identity] = g

            g["session_count"] += 1
            if s["included_in_report"]:
                g["included_count"] += 1
            g["turn_count"] += s["turn_count"]
            g["tool_call_count"] += s["tool_call_count"]
            g["friction_events"] += errs
            g["files_changed"] += int(f.get("files_changed", 0))
            g["additions"] += int(f.get("additions", 0))
            g["deletions"] += int(f.get("deletions", 0))
            if s["started_at_ms"] and s["started_at_ms"] < g["earliest_at_ms"]:
                g["earliest_at_ms"] = s["started_at_ms"]
            if s["ended_at_ms"] > g["latest_at_ms"]:
                g["latest_at_ms"] = s["ended_at_ms"]
            for st in s["sources"]:
                g["sources"].add(st)
            if s["cwd"]:
                g["cwds"].add(s["cwd"])
            if s["git_branch"]:
                g["branches"].add(s["git_branch"])
            g["sessions"].append(s)

        project_list: list[dict[str, Any]] = []
        for g in groups.values():
            g["sources"] = sorted(g["sources"])
            g["cwds"] = sorted(g["cwds"])
            g["branches"] = sorted(g["branches"])
            project_list.append(g)

        # Sort projects by session volume & recency
        project_list.sort(key=lambda x: (-x["session_count"], -x["latest_at_ms"]))

        return {
            "date_from": d_from,
            "date_to": d_to,
            "date_filter_scope": "active_sessions",
            "counter_scope": "session",
            "overview": {
                "project_count": len(project_list),
                "session_count": len(rows),
                "included_count": included_count,
                "merged_cross_source_count": merged_count,
                "friction_events": total_friction_errors,
                "source_distribution": dict(sorted(source_totals.items(), key=lambda kv: -kv[1])),
            },
            "projects": project_list,
        }

    def get_session_detail(
        self, uid: str, max_messages: int = 120, max_chars: int = 32000,
        offset: int = 0, char_offset: int = 0, source_id: str | None = None,
    ) -> dict[str, Any] | None:
        if not re.fullmatch(r"[0-9a-f]{1,20}", uid):
            raise ValueError("Session UID must be a hexadecimal ID or unique prefix")
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE uid=?", (uid,)).fetchone()
            if not row:
                redirect = conn.execute("SELECT session_uid FROM session_uid_redirects WHERE old_uid=?", (uid,)).fetchone()
                if redirect:
                    row = conn.execute("SELECT * FROM sessions WHERE uid=?", (redirect[0],)).fetchone()
            if not row:
                matches = conn.execute(
                    """SELECT uid FROM sessions WHERE uid LIKE ?
                       UNION SELECT session_uid FROM session_uid_redirects WHERE old_uid LIKE ? LIMIT 2""",
                    (uid + "%", uid + "%"),
                ).fetchall()
                if len(matches) > 1:
                    raise ValueError(f"Ambiguous session UID prefix: {uid}")
                if matches:
                    row = conn.execute("SELECT * FROM sessions WHERE uid=?", (matches[0][0],)).fetchone()
            if not row:
                return None
            summary = _row_to_session_summary(row)
            column_transcript = (
                row["transcript_source_id"] if "transcript_source_id" in row.keys() else None
            )
            selected_source = (
                source_id
                or column_transcript
                or summary["meta"].get("transcript_source_id")
            )
            provenance_rows = conn.execute(
                "SELECT * FROM session_provenance WHERE session_uid=? ORDER BY source_id", (row["uid"],)
            ).fetchall()
            provenance = []
            selected_payload = None
            for p in provenance_rows:
                payload = json.loads(p["payload_json"])
                count = conn.execute("SELECT count(*) FROM source_messages WHERE source_id=?", (p["source_id"],)).fetchone()[0]
                provenance.append({
                    "source_id": p["source_id"], "source_tool": p["source_tool"], "instance_name": p["instance_name"],
                    "native_session_id": p["native_session_id"], "raw_ref": payload.get("raw_ref"),
                    "stored_message_count": count, "evidence_incomplete": bool(payload.get("evidence_incomplete")),
                    "date_precision": payload.get("meta", {}).get("date_precision"),
                    "extraction": payload.get("meta", {}).get("extraction"),
                })
                if p["source_id"] == selected_source:
                    selected_payload = payload
            if source_id and selected_payload is None:
                raise ValueError("Evidence source does not belong to this session")
            if selected_source:
                table, column, value = "source_messages", "source_id", selected_source
            else:
                table, column, value = "session_messages", "session_uid", row["uid"]
            total = conn.execute(f"SELECT count(*) FROM {table} WHERE {column}=?", (value,)).fetchone()[0]
            limit = max(1, min(max_messages, 400))
            first = conn.execute(f"SELECT seq FROM {table} WHERE {column}=? ORDER BY seq LIMIT 1 OFFSET ?", (value, offset)).fetchone()
            first_seq = first[0] if first else None
            messages = [
                dict({k: m[k] for k in m.keys() if k != "meta_json"}, is_error=bool(m["is_error"]), meta=json.loads(m["meta_json"]))
                for m in conn.execute(
                    f"""SELECT seq, role, unicode_substr(content, CASE WHEN seq=? THEN ? ELSE 1 END, ?) AS content,
                        unicode_length(content) AS content_length, CASE WHEN seq=? THEN ? ELSE 0 END AS content_offset,
                        timestamp_ms, tool_name, is_error, meta_json
                        FROM {table} WHERE {column}=? ORDER BY seq LIMIT ? OFFSET ?""",
                    (first_seq, char_offset + 1, max_chars + 1, first_seq, char_offset, value, limit + 1, offset),
                )
            ]
            dates = [r[0] for r in conn.execute("SELECT local_date FROM session_dates WHERE session_uid=? ORDER BY local_date", (row["uid"],))]
        page = budget_page(messages, total, offset, char_offset, limit, max_chars)
        incomplete = bool((selected_payload or {}).get("evidence_incomplete")) or bool(summary["meta"].get("legacy_reindex_required"))
        summary.update(page)
        summary.update(
            active_dates=dates, raw_ref=row["raw_ref"], provenance=provenance,
            transcript_source_id=selected_source, transcript_raw_ref=(selected_payload or {}).get("raw_ref"),
            stored_message_count=total, evidence_incomplete=incomplete,
            messages_truncated=incomplete or offset > 0 or char_offset > 0 or page["has_more"] or len(page["messages"]) < total,
        )
        return summary

    def get_report_evidence(
        self, single_date: str | None = None, date_from: str | None = None, date_to: str | None = None,
        preset: str | None = None, timezone: str = "local", project_id: str | None = None,
        source: str | None = None, search: str | None = None, max_chars: int = 48000,
        offset: int = 0, char_offset: int = 0, *, _metadata_only: bool = False,
        _project_ids=None, _excluded_project_ids=(),
    ) -> dict[str, Any]:
        from didwhat.reporting import build_report_evidence

        start, end = resolve_date_range(single_date, date_from, date_to, preset, timezone=timezone)
        if not start or not end:
            raise ValueError("Choose an explicit date or date range for reporting")
        return build_report_evidence(self, start, end, timezone, project_id, source, search, max_chars, offset, char_offset,
                                     include_messages=not _metadata_only, project_ids=_project_ids, excluded_project_ids=_excluded_project_ids)


    def set_session_included(self, uid: str, included: bool) -> bool:
        return self.store.set_session_included(uid, included)

    def set_session_project(self, uid: str, project_name: str | None) -> bool:
        with self.store.batch():
            ok = self.store.set_session_project_override(uid, project_name)
            if ok and (not project_name or not project_name.strip()):
                recompute_projects(self.store, uid)
        return ok

    def rename_project(self, old_name: str, new_name: str, project_id: str | None = None) -> int:
        return self.store.rename_project(old_name, new_name, project_id)

    def list_project_rules(self) -> list[dict[str, Any]]:
        return [asdict(r) for r in self.store.list_project_rules()]

    def upsert_project_rule(
        self,
        pattern: str,
        match_type: str,
        project_name: str,
        priority: int = 100,
    ) -> dict[str, Any]:
        if match_type not in ("path_prefix", "repo", "keyword", "regex"):
            raise ValueError("match_type must be one of: path_prefix, repo, keyword, regex")
        if not pattern.strip() or not project_name.strip():
            raise ValueError("Pattern and project name cannot be empty")
        if match_type == "regex":
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Invalid regular expression: {exc}") from exc
        with self.store.batch():
            rid = self.store.upsert_project_rule(pattern.strip(), match_type, project_name.strip(), priority)
            recomputed = recompute_all_projects(self.store)
        return {"rule_id": rid, "recomputed_sessions": recomputed}

    def delete_project_rule(self, rule_id: int) -> dict[str, Any]:
        with self.store.batch():
            deleted = self.store.delete_project_rule(rule_id)
            recomputed = recompute_all_projects(self.store) if deleted else 0
        return {"deleted": deleted, "recomputed_sessions": recomputed}

    def get_report_settings(self) -> dict:
        return self.reports.public_settings()

    def list_report_projects(self) -> dict:
        with self.store.connection() as conn:
            return {"projects": [dict(row) for row in conn.execute("SELECT project_id,display_name AS project_name FROM projects WHERE merged_into IS NULL ORDER BY display_name,project_id")]}

    def configure_reports(self, settings: dict) -> dict:
        return self.reports.configure(settings)

    def list_report_providers(self) -> dict:
        return self.reports.list_providers()

    def upsert_report_provider(self, provider_id: str, config: dict, *, api_key: str | None = None, clear_api_key: bool = False, set_active: str | None = None) -> dict:
        return self.reports.upsert_provider(provider_id, config, api_key=api_key, clear_api_key=clear_api_key, set_active=set_active)

    def delete_report_provider(self, provider_id: str) -> dict:
        return self.reports.delete_provider(provider_id)

    def select_report_models(self, *, extraction_provider: str | None = None, extraction_model: str | None = None,
                             writing_provider: str | None = None, writing_model: str | None = None) -> dict:
        return self.reports.select_active_models(
            extraction_provider=extraction_provider,
            extraction_model=extraction_model,
            writing_provider=writing_provider,
            writing_model=writing_model,
        )

    def probe_report_models(self, request: dict) -> dict:
        return self.reports.probe_models(request)

    def test_report_provider(self, slot: str = "writing", provider_id: str | None = None, model_id: str | None = None) -> dict:
        return self.reports.test_provider(slot, provider_id=provider_id, model_id=model_id)

    def generate_report(self, wait: bool = False, work_key: str | None = None, **selection) -> dict:
        return self.reports.generate(selection, wait, work_key)

    def get_report_job(self, job_id: str) -> dict:
        return self.reports.repo.job(job_id)

    def list_report_jobs(self, limit: int = 100, date_from: str | None = None, date_to: str | None = None,
        offset: int = 0, timezone: str | None = None, source: str | None = None, search: str | None = None) -> dict:
        return self.reports.repo.job_page(limit, date_from, date_to, offset, timezone, source, search)

    def cancel_report_job(self, job_id: str) -> dict:
        return self.reports.repo.cancel(job_id)

    def retry_report_job(self, job_id: str, wait: bool = False, project_ids=None, mode="missing", approve_destination_change=False, expected_destinations=None, *, allow_local_preview=True) -> dict:
        return self.reports.retry(job_id, wait, project_ids, mode, approve_destination_change, expected_destinations, allow_local_preview=allow_local_preview)

    def preflight_report(self, **selection) -> dict:
        from didwhat.report_controls import ReportControls
        return ReportControls(self.reports).preflight(selection)

    def preprocess_report(self, wait: bool = False, **selection) -> dict:
        from didwhat.report_background import enqueue_preprocessing
        return enqueue_preprocessing(self.reports, selection, wait)

    def get_report_preprocessing(self) -> dict:
        from didwhat.report_controls import ReportControls
        return ReportControls(self.reports).preprocessing_status()

    def preview_report_resume(self, job_id: str, *, remember=True) -> dict:
        from didwhat.report_controls import ReportControls
        return ReportControls(self.reports).resume_preview(job_id, remember=remember)

    def pause_report_job(self, job_id: str) -> dict:
        from didwhat.report_controls import ReportControls
        return ReportControls(self.reports).pause(job_id)

    def get_report_job_projects(self, job_id: str, limit: int = 100, offset: int = 0) -> dict:
        from didwhat.report_v2_repository import ReportV2Repository
        return ReportV2Repository(self.reports.repo).project_page(job_id, limit, offset)

    def get_report_job_steps(self, job_id: str, limit: int = 100, offset: int = 0) -> dict:
        from didwhat.report_v2_repository import ReportV2Repository
        return ReportV2Repository(self.reports.repo).step_page(job_id, limit, offset)

    def export_partial_report(self, job_id: str) -> dict:
        from didwhat.report_v2_repository import ReportV2Repository
        return ReportV2Repository(self.reports.repo).partial_export(job_id)

    def get_report_diagnostics(self, job_id: str) -> dict:
        from didwhat.report_controls import ReportControls
        return ReportControls(self.reports).diagnostics(job_id)

    def get_report_facts(self, project_id: str, material_key: str, limit: int = 100, offset: int = 0) -> dict:
        from didwhat.report_v2_repository import ReportV2Repository
        return ReportV2Repository(self.reports.repo).facts_page(project_id, material_key, limit, offset)

    def get_report_dependents(self, material_key: str) -> dict:
        from didwhat.report_v2_repository import ReportV2Repository
        return {"dependents": ReportV2Repository(self.reports.repo).dependents(material_key)}

    def get_report(self, report_id: str) -> dict:
        return self.reports.get_report(report_id)

    def list_reports(self, date_from: str | None = None, date_to: str | None = None, limit: int = 100,
        offset: int = 0, timezone: str | None = None, source: str | None = None, search: str | None = None) -> dict:
        return self.reports.repo.report_page(date_from, date_to, limit, offset, timezone, source, search)

    def update_report(self, report_id: str, expected_revision: int, project_contents: dict | None = None, project_order: list | None = None) -> dict:
        return self.reports.update_report(report_id, expected_revision, project_contents, project_order)

    def rewrite_report(self, report_id: str, project_id: str, expected_revision: int, instruction: str = "", wait: bool = False) -> dict:
        return self.reports.rewrite(report_id, project_id, expected_revision, instruction, wait)

    def simplify_report(self, report_id: str, expected_revision: int, level: int, wait: bool = False) -> dict:
        return self.reports.simplify(report_id, expected_revision, level, wait)

    def save_snapshot(self, report_id: str, expected_revision: int, project_ids: list[str] | None = None) -> dict:
        return self.reports.save_snapshots(report_id, expected_revision, project_ids)

    def list_snapshots(self, date_from: str | None = None, date_to: str | None = None, project_id: str | None = None, timezone: str | None = None, limit: int = 50, offset: int = 0) -> dict:
        return self.reports.list_snapshots(date_from, date_to, project_id, timezone, limit, offset)

    def get_snapshot(self, snapshot_id: str) -> dict:
        return self.reports.get_snapshot(snapshot_id)

    def run_report_schedule(self, wait: bool = False) -> dict:
        result = self.reports.schedule_once()
        if result["due"]:
            if wait:
                return self.reports.wait(result["job"]["job_id"])
            self.reports.start()
        return result

    def list_backlog_items(self, reported: bool | None = None, project_name: str | None = None,
                           planned_date: str | None = None, search: str | None = None) -> dict:
        return self.backlog.list_items(reported=reported, project_name=project_name, planned_date=planned_date, search=search)

    def create_backlog_item(self, project_name: str, text: str, project_id: str | None = None,
                            work_status: str = "completed", source_date: str | None = None,
                            planned_date: str | None = None, tags: list[str] | None = None) -> dict:
        return self.backlog.create_item(
            project_name=project_name, text=text, project_id=project_id,
            work_status=work_status, source_date=source_date, planned_date=planned_date, tags=tags,
        )

    def import_report_to_backlog(self, report_id: str, project_ids: list[str] | None = None) -> dict:
        return self.backlog.import_from_report(report_id, project_ids=project_ids)

    def update_backlog_item(self, item_id: str, changes: dict) -> dict:
        return self.backlog.update_item(item_id, changes)

    def batch_update_backlog(self, item_ids: list[str], reported: bool | None = None,
                             reported_date: str | None = None, planned_date: str | None = None,
                             clear_planned_date: bool = False) -> dict:
        return self.backlog.batch_update(
            item_ids, reported=reported, reported_date=reported_date,
            planned_date=planned_date, clear_planned_date=clear_planned_date,
        )

    def delete_backlog_items(self, item_ids: list[str]) -> dict:
        return self.backlog.delete_items(item_ids)

    def compose_backlog_markdown(self, item_ids: list[str], title: str | None = None,
                                 report_date: str | None = None, mark_reported: bool = False) -> dict:
        return self.backlog.compose_markdown(item_ids, title=title, report_date=report_date, mark_reported=mark_reported)

    def plan_backlog_spread(self, target_dates: list[str], item_ids: list[str] | None = None,
                            style: str = "balanced", instruction: str = "", apply: bool = False) -> dict:
        return self.backlog.plan_spread(
            target_dates=target_dates, item_ids=item_ids, style=style, instruction=instruction, apply=apply,
        )

    def apply_backlog_plan(self, plan_id: str) -> dict:
        return self.backlog.apply_plan(plan_id)
