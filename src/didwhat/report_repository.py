from __future__ import annotations

import json
import time
import uuid

from didwhat.report_models import ReportError, json_text


def now_ms() -> int:
    return int(time.time() * 1000)


class ReportRepository:
    def __init__(self, store):
        self.store = store

    def settings(self):
        with self.store.connection() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='report_settings'").fetchone()
            return json.loads(row[0]) if row else None

    def save_settings(self, settings):
        with self.store.batch() as conn:
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('report_settings',?)", (json_text(settings),))

    def cached(self, key):
        with self.store.connection() as conn:
            row = conn.execute("SELECT payload_json FROM report_extraction_cache WHERE cache_key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    def cache(self, key, payload):
        with self.store.batch() as conn:
            conn.execute("INSERT OR REPLACE INTO report_extraction_cache VALUES (?,?,?)", (key, json_text(payload), now_ms()))

    @staticmethod
    def _report(row):
        value = json.loads(row["payload_json"])
        value.update(report_id=row["report_id"], revision=row["revision"], created_at_ms=row["created_at_ms"], updated_at_ms=row["updated_at_ms"])
        return value

    def report(self, report_id):
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM reports WHERE report_id=?", (report_id,)).fetchone()
            if not row:
                raise ReportError("report_not_found", "Report not found.", 404)
            return self._report(row)

    def report_page(self, date_from=None, date_to=None, limit=100, offset=0, timezone=None, source=None, search=None):
        where, params = [], []
        if date_from:
            where.append("date_to>=?"); params.append(date_from)
        if date_to:
            where.append("date_from<=?"); params.append(date_to)
        for name, value in (("timezone", timezone), ("source", source), ("search", search)):
            if value is not None:
                field = "timezone" if name == "timezone" else f"COALESCE(json_extract(payload_json,'$.request.{name}'),'')"
                where.append(field + "=?"); params.append(value)
        sql = "SELECT report_id,report_type,date_from,date_to,timezone,revision,created_at_ms,updated_at_ms," + \
            "json_extract(payload_json,'$.style') AS style FROM reports" + (" WHERE " + " AND ".join(where) if where else "")
        rows, total = self._history_page(sql, params, limit, offset, "created_at_ms DESC,report_id DESC")
        return {"reports": [dict(row) for row in rows], **self._page_metadata(total, offset, len(rows))}

    def list_reports(self, date_from=None, date_to=None, limit=100, offset=0, timezone=None, source=None, search=None):
        return self.report_page(date_from, date_to, limit, offset, timezone, source, search)["reports"]

    def _history_page(self, sql, params, limit, offset, order):
        if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or offset < 0:
            raise ReportError("invalid_pagination", "Use a limit from 1 to 1,000 and a nonnegative offset.")
        with self.store.connection() as conn:
            total = conn.execute("SELECT count(*) FROM (" + sql + ")", params).fetchone()[0]
            rows = conn.execute(sql + " ORDER BY " + order + " LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()
            return rows, total

    @staticmethod
    def _page_metadata(total, offset, count):
        more = offset + count < total
        return {"total": total, "has_more": more, "next_offset": offset + count if more else None}

    def update_report(self, report, expected_revision):
        with self.store.batch() as conn:
            changed = conn.execute("UPDATE reports SET payload_json=?,revision=revision+1,updated_at_ms=? WHERE report_id=? AND revision=?",
                (json_text(report), now_ms(), report["report_id"], expected_revision)).rowcount
            if not changed:
                raise ReportError("revision_conflict", "Report changed in another operation; reload before saving.", 409)
        return self.report(report["report_id"])

    @staticmethod
    def _job(row):
        request = json.loads(row["request_json"])
        progress = json.loads(row["progress_json"])
        checkpoint = progress.get("sync_checkpoint")
        selection = request if row["kind"] in {"generate", "preprocess"} else json.loads(row["selection_json"]) if "selection_json" in row.keys() and row["selection_json"] else None
        return {"job_id": row["job_id"], "kind": row["kind"], "state": row["state"],
            "selection": {key: selection.get(key) for key in ("date_from", "date_to", "timezone", "report_type", "style", "source", "search", "project_ids")} if selection else None,
            "target_report_id": request.get("report_id"),
            "ok": row["state"] not in ("failed", "cancelled", "interrupted"),
            "progress": progress, "cancel_requested": bool(row["cancel_requested"]),
            "chain_id": progress.get("chain_id", row["job_id"]),
            "can_resume": row["state"] in {"failed", "cancelled", "interrupted"},
            "project_summary": progress.get("project_summary", {}),
            "partial_available": sum(progress.get("project_summary", {}).get(k, 0) for k in ("written", "stale")) > 0 and row["state"] != "succeeded",
            "runtime": progress.get("runtime"),
            "recovery": {"action": "retry", "resume_stage": "validate_sync" if checkpoint else "sync" if request.get("sync_before") else "generate",
                "sync_checkpoint_available": bool(checkpoint)} if row["state"] in {"failed", "cancelled", "interrupted"} else None,
            "error": {"code": row["error_code"], "message": row["error_message"]} if row["error_code"] else None,
            "report_id": row["report_id"], "created_at_ms": row["created_at_ms"], "updated_at_ms": row["updated_at_ms"]}

    def job(self, job_id, internal=False):
        with self.store.connection() as conn:
            row = conn.execute("SELECT j.*,json_extract(r.payload_json,'$.request') AS selection_json FROM report_jobs j "
                "LEFT JOIN reports r ON r.report_id=json_extract(j.request_json,'$.report_id') WHERE j.job_id=?", (job_id,)).fetchone()
            if not row:
                raise ReportError("job_not_found", "Report job not found.", 404)
            value = self._job(row)
            if internal:
                request = json.loads(row["request_json"])
                request.pop("_client_request", None)
                value.update(request=request, settings=json.loads(row["settings_json"]), owner=row["owner"])
            return value

    def job_page(self, limit=100, date_from=None, date_to=None, offset=0, timezone=None, source=None, search=None, kind=None):
        where, params = [], []
        if kind is not None:
            where.append("j.kind=?"); params.append(kind)
        for name, operator, value in (("date_to", ">=", date_from), ("date_from", "<=", date_to), ("timezone", "=", timezone)):
            if value is not None:
                where.append(f"COALESCE(json_extract(j.request_json,'$.{name}'),json_extract(r.payload_json,'$.{name}')){operator}?")
                params.append(value)
        for name, value in (("source", source), ("search", search)):
            if value is not None:
                where.append(f"COALESCE(json_extract(j.request_json,'$.{name}'),json_extract(r.payload_json,'$.request.{name}'),'')=?")
                params.append(value)
        sql = "SELECT j.*,json_extract(r.payload_json,'$.request') AS selection_json FROM report_jobs j " + \
            "LEFT JOIN reports r ON r.report_id=json_extract(j.request_json,'$.report_id')" + (" WHERE " + " AND ".join(where) if where else "")
        rows, total = self._history_page(sql, params, limit, offset, "j.created_at_ms DESC,j.job_id DESC")
        return {"jobs": [self._job(row) for row in rows], **self._page_metadata(total, offset, len(rows))}

    def list_jobs(self, limit=100, **filters):
        return self.job_page(limit, **filters)["jobs"]

    def work_job(self, work_key):
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM report_jobs WHERE work_key=?", (work_key,)).fetchone()
            return self._job(row) if row else None

    def _replayed_job(self, row, kind, client_request):
        stored = json.loads(row["request_json"])
        original = stored.pop("_client_request", None)
        if original is None:
            # Pre-repair jobs stored only their effective request. An omitted caller revision
            # must not turn their automatically captured revision into a new precondition.
            original = stored
            if client_request.get("expected_input_revision") is None and "expected_input_revision" in original:
                original["expected_input_revision"] = None
        if row["kind"] != kind or original != client_request:
            raise ReportError("idempotency_conflict", "The idempotency key already belongs to a different report request.", 409)
        return self._job(row)

    def replay(self, kind, client_request, work_key):
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM report_jobs WHERE work_key=?", (work_key,)).fetchone()
            return self._replayed_job(row, kind, client_request) if row else None

    def enqueue(self, kind, request, settings, work_key=None, *, client_request=None, initial_progress=None):
        timestamp = now_ms()
        job_id = uuid.uuid4().hex
        identity = request if client_request is None else client_request
        with self.store.batch() as conn:
            if work_key:
                existing = conn.execute("SELECT * FROM report_jobs WHERE work_key=?", (work_key,)).fetchone()
                if existing:
                    return self._replayed_job(existing, kind, identity)
            payload = dict(request, _client_request=identity) if work_key else request
            conn.execute("""INSERT INTO report_jobs(job_id,work_key,kind,request_json,settings_json,state,progress_json,created_at_ms,updated_at_ms)
                VALUES(?,?,?,?,?,'queued',?,?,?)""", (job_id, work_key, kind, json_text(payload), json_text(settings),
                json_text(initial_progress or {}), timestamp, timestamp))
        return self.job(job_id)

    def has_queued_jobs(self):
        with self.store.connection() as conn:
            return bool(conn.execute("SELECT 1 FROM report_jobs WHERE state='queued' LIMIT 1").fetchone())

    def has_orphaned_jobs(self):
        with self.store.connection() as conn:
            return bool(conn.execute("""SELECT 1 FROM report_jobs WHERE state='running'
                AND NOT EXISTS(SELECT 1 FROM report_runtime_leases WHERE name='generation' AND expires_at_ms>?) LIMIT 1""", (now_ms(),)).fetchone())

    def acquire_lease(self, owner, ttl_ms):
        timestamp = now_ms()
        with self.store.batch() as conn:
            row = conn.execute("SELECT * FROM report_runtime_leases WHERE name='generation'").fetchone()
            if row and row["owner"] != owner and row["expires_at_ms"] > timestamp:
                return False
            conn.execute("INSERT OR REPLACE INTO report_runtime_leases VALUES ('generation',?,?)", (owner, timestamp + ttl_ms))
            return True

    def release_lease(self, owner):
        with self.store.batch() as conn:
            conn.execute("DELETE FROM report_runtime_leases WHERE name='generation' AND owner=?", (owner,))

    def recover_running(self, owner):
        with self.store.batch() as conn:
            conn.execute("""UPDATE report_steps SET state='interrupted',error_code='result_unconfirmed',
                error_message='Previous worker stopped before confirming this step.' WHERE state='running'
                AND job_id IN (SELECT job_id FROM report_jobs WHERE state='running' AND owner!=?)""", (owner,))
            conn.execute("""UPDATE report_call_reservations SET state=CASE state WHEN 'reserved' THEN 'not_sent' ELSE 'uncertain' END
                WHERE state IN ('reserved','sent') AND job_id IN (SELECT job_id FROM report_jobs WHERE state='running' AND owner!=?)""", (owner,))
            return conn.execute("""UPDATE report_jobs SET state='interrupted',error_code='interrupted',
                error_message='Previous worker stopped. Validated extraction and project drafts are saved; continue explicitly.',updated_at_ms=?
                WHERE state='running' AND owner!=?""", (now_ms(), owner)).rowcount

    def claim(self, owner, job_id=None):
        with self.store.batch() as conn:
            lease = conn.execute("SELECT owner FROM report_runtime_leases WHERE name='generation' AND expires_at_ms>?", (now_ms(),)).fetchone()
            if not lease or lease[0] != owner:
                return None
            row = conn.execute("SELECT job_id FROM report_jobs WHERE state='queued'" + (" AND job_id=?" if job_id else "") +
                " ORDER BY (kind='preprocess'),created_at_ms,job_id LIMIT 1", [job_id] if job_id else []).fetchone()
            if not row:
                return None
            conn.execute("UPDATE report_jobs SET state='running',owner=?,updated_at_ms=? WHERE job_id=? AND state='queued'", (owner, now_ms(), row[0]))
        return self.job(row[0], internal=True)

    @staticmethod
    def _owned_running(conn, job_id, owner, timestamp):
        row = conn.execute("""SELECT l.owner AS lease_owner,l.expires_at_ms,j.state,j.cancel_requested,j.progress_json
            FROM report_runtime_leases l LEFT JOIN report_jobs j ON j.job_id=? AND j.owner=? WHERE l.name='generation'""",
            (job_id, owner)).fetchone()
        if not row or row["lease_owner"] != owner or row["expires_at_ms"] <= timestamp:
            raise ReportError("worker_lease_lost", "Generation worker lost ownership; retry explicitly.", 409)
        if row["state"] != "running" or row["cancel_requested"]:
            raise ReportError("cancelled", "Generation was cancelled.", 409)
        return row

    def heartbeat(self, job_id, owner, ttl_ms):
        with self.store.batch() as conn:
            timestamp = now_ms()
            self._owned_running(conn, job_id, owner, timestamp)
            conn.execute("UPDATE report_runtime_leases SET expires_at_ms=? WHERE name='generation' AND owner=?", (timestamp + ttl_ms, owner))
            conn.execute("UPDATE report_jobs SET progress_json=json_set(progress_json,'$.heartbeat_at_ms',?),updated_at_ms=? WHERE job_id=? AND owner=?",
                (timestamp, timestamp, job_id, owner))

    def progress(self, job_id, owner, progress, ttl_ms):
        with self.store.batch() as conn:
            timestamp = now_ms()
            row = self._owned_running(conn, job_id, owner, timestamp)
            value = json.loads(row["progress_json"])
            value.update(progress, heartbeat_at_ms=timestamp)
            conn.execute("UPDATE report_runtime_leases SET expires_at_ms=? WHERE name='generation' AND owner=?", (timestamp + ttl_ms, owner))
            conn.execute("UPDATE report_jobs SET progress_json=?,updated_at_ms=? WHERE job_id=? AND owner=?", (json_text(value), timestamp, job_id, owner))

    def fail(self, job_id, owner, error, state="failed"):
        with self.store.batch() as conn:
            conn.execute("""UPDATE report_project_results SET state='failed',error_code=?,error_message=?
                WHERE job_id=? AND state='pending' AND EXISTS(SELECT 1 FROM report_jobs j WHERE j.job_id=? AND j.owner=? AND j.state='running')""",
                (error.code, str(error), job_id, job_id, owner))
            counts = {r[0]: r[1] for r in conn.execute("SELECT state,count(*) FROM report_project_results WHERE job_id=? GROUP BY state", (job_id,))}
            if counts:
                conn.execute("UPDATE report_jobs SET progress_json=json_set(progress_json,'$.project_summary',json(?)) WHERE job_id=? AND owner=?",
                    (json_text(counts), job_id, owner))
            reservations = conn.execute("SELECT count(*) FROM report_call_reservations WHERE job_id=?", (job_id,)).fetchone()[0]
            if reservations:
                actual = conn.execute("SELECT count(*) FROM report_call_reservations WHERE job_id=? AND state IN ('sent','finished','uncertain')", (job_id,)).fetchone()[0]
                conn.execute("UPDATE report_jobs SET progress_json=json_set(progress_json,'$.calls',?,'$.calls_reserved',?) WHERE job_id=? AND owner=?",
                    (actual, reservations, job_id, owner))
            conn.execute("UPDATE report_jobs SET state=?,error_code=?,error_message=?,updated_at_ms=? WHERE job_id=? AND owner=? AND state='running'",
                (state, error.code, str(error), now_ms(), job_id, owner))

    def cancel(self, job_id):
        with self.store.batch() as conn:
            row = conn.execute("SELECT state FROM report_jobs WHERE job_id=?", (job_id,)).fetchone()
            if not row:
                raise ReportError("job_not_found", "Report job not found.", 404)
            if row[0] == "queued":
                conn.execute("UPDATE report_jobs SET state='cancelled',cancel_requested=1,error_code='cancelled',error_message='Cancelled before generation.',updated_at_ms=? WHERE job_id=?", (now_ms(), job_id))
            elif row[0] == "running":
                conn.execute("UPDATE report_jobs SET cancel_requested=1,updated_at_ms=? WHERE job_id=?", (now_ms(), job_id))
        return self.job(job_id)

    def complete(self, job_id, owner, report, check):
        with self.store.batch() as conn:
            row = conn.execute("SELECT state,cancel_requested,progress_json FROM report_jobs WHERE job_id=? AND owner=?", (job_id, owner)).fetchone()
            lease = conn.execute("SELECT owner FROM report_runtime_leases WHERE name='generation' AND expires_at_ms>?", (now_ms(),)).fetchone()
            if not row or row["state"] != "running" or row["cancel_requested"] or not lease or lease[0] != owner:
                raise ReportError("cancelled", "Generation cannot commit after cancellation or loss of worker ownership.", 409)
            if json.loads(row["progress_json"]).get("pause_requested"):
                raise ReportError("paused", "已暂停，项目成果保留；明确继续后发布完整稿。", 409)
            check()
            timestamp = now_ms()
            report_id = report.get("report_id") or uuid.uuid4().hex
            if report.get("report_id"):
                changed = conn.execute("UPDATE reports SET payload_json=?,revision=revision+1,updated_at_ms=? WHERE report_id=? AND revision=?",
                    (json_text(report), timestamp, report_id, report["revision"])).rowcount
                if not changed:
                    raise ReportError("revision_conflict", "Report changed while rewriting; reload before retrying.", 409)
            else:
                conn.execute("INSERT INTO reports VALUES (?,?,?,?,?,?,1,?,?)", (report_id, report["report_type"], report["date_from"],
                    report["date_to"], report["timezone"], json_text(report), timestamp, timestamp))
            conn.execute("UPDATE report_jobs SET state='succeeded',report_id=?,updated_at_ms=? WHERE job_id=? AND owner=?", (report_id, timestamp, job_id, owner))
        return self.report(report_id)

    def simplification(self, report_id, level, project_id):
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM report_simplifications WHERE report_id=? AND level=? AND project_id=?",
                (report_id, level, project_id)).fetchone()
            return dict(row) if row else None

    def simplifications(self, report_id):
        with self.store.connection() as conn:
            rows = conn.execute("SELECT * FROM report_simplifications WHERE report_id=?", (report_id,)).fetchall()
        result = {}
        for row in rows:
            result.setdefault(row["level"], {})[row["project_id"]] = dict(row)
        return result

    def save_simplification(self, report_id, level, project_id, spec_digest, source_digest, text, meta):
        with self.store.batch() as conn:
            conn.execute("""INSERT INTO report_simplifications(report_id,level,project_id,spec_digest,source_digest,text,meta_json,created_at_ms)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(report_id,level,project_id) DO UPDATE SET spec_digest=excluded.spec_digest,
                source_digest=excluded.source_digest,text=excluded.text,meta_json=excluded.meta_json,created_at_ms=excluded.created_at_ms""",
                (report_id, level, project_id, spec_digest, source_digest, text, json_text(meta), now_ms()))

    def complete_simplify(self, job_id, owner, report_id, check):
        with self.store.batch() as conn:
            row = conn.execute("SELECT state,cancel_requested FROM report_jobs WHERE job_id=? AND owner=?",
                (job_id, owner)).fetchone()
            lease = conn.execute("SELECT owner FROM report_runtime_leases WHERE name='generation' AND expires_at_ms>?", (now_ms(),)).fetchone()
            if not row or row["state"] != "running" or row["cancel_requested"] or not lease or lease[0] != owner:
                raise ReportError("cancelled", "Simplification cannot commit after cancellation or loss of worker ownership.", 409)
            check()
            timestamp = now_ms()
            conn.execute("UPDATE report_jobs SET state='succeeded',report_id=?,updated_at_ms=? WHERE job_id=? AND owner=?",
                (report_id, timestamp, job_id, owner))
        return self.report(report_id)

    def complete_preprocess(self, job_id, owner, result, check):
        with self.store.batch() as conn:
            self._owned_running(conn, job_id, owner, now_ms())
            check()
            conn.execute("UPDATE report_jobs SET state='succeeded',progress_json=json_set(progress_json,'$.preprocessed',1),updated_at_ms=? WHERE job_id=? AND owner=?", (now_ms(), job_id, owner))

    def requeue(self, job_id, owner):
        with self.store.batch() as conn:
            self._owned_running(conn, job_id, owner, now_ms())
            conn.execute("UPDATE report_jobs SET state='queued',updated_at_ms=? WHERE job_id=? AND owner=?", (now_ms(), job_id, owner))

    @staticmethod
    def _snapshot(row):
        value = json.loads(row["payload_json"])
        value.update({key: row[key] for key in ("snapshot_id", "project_id", "project_name", "date_from", "date_to", "report_type", "timezone", "state", "revision", "confirmed_at_ms", "updated_at_ms")})
        return value

    def snapshots(self, date_from=None, date_to=None, project_id=None, timezone=None, limit=50, offset=0):
        where, params = [], []
        for clause, value in (("date_to>=?", date_from), ("date_from<=?", date_to), ("project_id=?", project_id), ("timezone=?", timezone)):
            if value is not None:
                where.append(clause); params.append(value)
        with self.store.connection() as conn:
            clause = " WHERE " + " AND ".join(where) if where else ""
            total = conn.execute("SELECT count(*) FROM report_snapshots" + clause, params).fetchone()[0]
            rows = conn.execute("""SELECT snapshot_id,project_id,project_name,date_from,date_to,report_type,timezone,state,revision,
                confirmed_at_ms,updated_at_ms,json_extract(payload_json,'$.input_manifest') AS input_manifest,
                json_extract(payload_json,'$.source_uids') AS source_uids FROM report_snapshots""" + clause +
                " ORDER BY date_from DESC,project_name,snapshot_id LIMIT ? OFFSET ?", params + [max(1, min(limit, 100)), max(0, offset)]).fetchall()
            summaries = [dict(row, input_manifest=json.loads(row["input_manifest"]) if row["input_manifest"] else None,
                source_uids=json.loads(row["source_uids"]) if row["source_uids"] else []) for row in rows]
            return summaries, total

    def snapshot(self, snapshot_id):
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM report_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
            if not row:
                raise ReportError("snapshot_not_found", "Snapshot not found.", 404)
            return self._snapshot(row)

    def confirmed_snapshot(self, day, project_id, timezone):
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM report_snapshots WHERE date_from=? AND project_id=? AND timezone=? AND state='confirmed' AND report_type='daily'",
                (day, project_id, timezone)).fetchone()
            return self._snapshot(row) if row else None

    def confirmed_snapshots(self, day, project_id, timezone):
        with self.store.connection() as conn:
            rows = conn.execute("SELECT * FROM report_snapshots WHERE date_from=? AND timezone=? AND state='confirmed' AND report_type='daily' ORDER BY confirmed_at_ms DESC",
                (day, timezone)).fetchall()
            return [self._snapshot(row) for row in rows if self.store.canonical_project_id(row["project_id"]) == project_id]

    @staticmethod
    def _snapshot_scope(request):
        clause = """state='confirmed' AND report_type='daily' AND timezone=? AND date_from>=? AND date_from<=?
            AND LOWER(COALESCE(json_extract(payload_json,'$.input_manifest.source'),''))=?
            AND COALESCE(json_extract(payload_json,'$.input_manifest.search'),'')=?"""
        return clause, [request["timezone"], request["date_from"], request["date_to"],
                        (request.get("source") or "").lower(), request.get("search") or ""]

    def _selected_snapshots(self, rows, request):
        selected = None if request.get("project_ids") is None else {self.store.canonical_project_id(i) for i in request["project_ids"]}
        excluded = {self.store.canonical_project_id(i) for i in request.get("excluded_project_ids", [])}
        return [row for row in rows if (pid := self.store.canonical_project_id(row["project_id"])) not in excluded and
                (selected is None or pid in selected)]

    def candidate_snapshots(self, request):
        if request.get("report_type") not in {"weekly", "monthly", "quarterly", "yearly"}:
            return []
        clause, params = self._snapshot_scope(request)
        with self.store.connection() as conn:
            rows = conn.execute("SELECT * FROM report_snapshots WHERE " + clause + " ORDER BY confirmed_at_ms DESC,snapshot_id", params).fetchall()
            return [self._snapshot(row) for row in self._selected_snapshots(rows, request)]

    def snapshot_project_ids(self, request):
        clause, params = self._snapshot_scope(request)
        with self.store.connection() as conn:
            rows = conn.execute("SELECT DISTINCT project_id FROM report_snapshots WHERE " + clause, params).fetchall()
            return {self.store.canonical_project_id(row["project_id"]) for row in self._selected_snapshots(rows, request)}

    def snapshot_registry(self, request):
        if request.get("report_type") not in {"weekly", "monthly", "quarterly", "yearly"}:
            return []
        clause, params = self._snapshot_scope(request)
        with self.store.connection() as conn:
            rows = conn.execute("SELECT snapshot_id,revision,project_id FROM report_snapshots WHERE " + clause + " ORDER BY snapshot_id", params).fetchall()
            return [[row["snapshot_id"], row["revision"]] for row in self._selected_snapshots(rows, request)]

    def save_snapshot(self, report, project, manifest):
        timestamp = now_ms()
        payload = {"content_md": project["content_md"], "facts": project["facts"], "items": project["items"],
            "input_manifest": manifest, "source_uids": sorted({ref["uid"] for fact in project["facts"] for ref in fact["references"] if ref.get("uid")}),
            "manual_decision": project.get("manual_decision"),
            "provenance": {"report_id": report["report_id"], "report_revision": report["revision"], "generation": report["generation"], "edited": project.get("edited", False)}}
        with self.store.batch() as conn:
            row = conn.execute("SELECT snapshot_id FROM report_snapshots WHERE date_from=? AND project_id=? AND timezone=? AND state='confirmed' AND report_type='daily'",
                (report["date_from"], project["project_id"], report["timezone"])).fetchone()
            snapshot_id = row[0] if row else uuid.uuid4().hex
            if row:
                conn.execute("UPDATE report_snapshots SET project_name=?,payload_json=?,revision=revision+1,confirmed_at_ms=?,updated_at_ms=? WHERE snapshot_id=?",
                    (project["project_name"], json_text(payload), timestamp, timestamp, snapshot_id))
            else:
                conn.execute("""INSERT INTO report_snapshots(snapshot_id,project_id,project_name,date_from,date_to,report_type,timezone,state,
                    payload_json,confirmed_at_ms,updated_at_ms) VALUES(?,?,?,?,?,'daily',?,'confirmed',?,?,?)""",
                    (snapshot_id, project["project_id"], project["project_name"], report["date_from"], report["date_to"],
                     report["timezone"], json_text(payload), timestamp, timestamp))
        return self.snapshot(snapshot_id)
