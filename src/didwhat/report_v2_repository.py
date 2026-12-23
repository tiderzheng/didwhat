"""Durable materials, owned steps and project checkpoints shared by all entry points."""
from __future__ import annotations

import json
import threading

from didwhat.report_models import ReportError, json_text
from didwhat import report_repository as timestamps


def now_ms():
    return timestamps.now_ms()


class ReportV2Repository:
    def __init__(self, repo, job_id=None, owner=None):
        self.repo, self.store, self.job_id, self.owner = repo, repo.store, job_id, owner
        self._local = threading.local()

    def __getattr__(self, name):
        return getattr(self.repo, name)

    def owned(self, conn):
        if self.job_id is not None:
            # Nested writes in one short transaction share one ownership snapshot.
            token = self.store.transaction_token
            if token is None or getattr(self._local, "checked_transaction", None) is not token:
                self._local.row = self.repo._owned_running(conn, self.job_id, self.owner, now_ms())
                self._local.checked_transaction = token
            return self._local.row

    def cache(self, key, payload):
        with self.store.batch() as conn:
            self.owned(conn)
            self.repo.cache(key, payload)

    def material(self, key):
        with self.store.connection() as conn:
            row = conn.execute("SELECT payload_json FROM report_materials WHERE cache_key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    def save_material(self, key, kind, project_id, request, scope, spec, payload, dependencies=()):
        with self.store.batch() as conn:
            self.owned(conn)
            conn.execute("INSERT OR IGNORE INTO report_materials VALUES (?,?,?,?,?,?,?,?,?)", (key, kind, project_id,
                request["date_from"], request["date_to"], json_text(scope), json_text(spec), json_text(payload), now_ms()))
            conn.executemany("INSERT OR IGNORE INTO report_material_dependencies VALUES (?,?)", ((key, child) for child in set(dependencies)))
            if kind == "facts":
                for fact in payload["facts"]:
                    observed = max((ref.get("timestamp_ms") or 0 for ref in fact["references"]), default=0) or None
                    conn.execute("INSERT OR IGNORE INTO report_facts VALUES (?,?,?,?,?,?)",
                        (key, fact["fact_id"], project_id, observed, fact["status"], json_text(fact)))

    def begin_step(self, key, stage, input_key, project_id=None):
        if self.job_id is None:
            return
        with self.store.batch() as conn:
            self.owned(conn)
            conn.execute("""INSERT INTO report_steps(job_id,step_key,project_id,stage,input_key,state,owner,attempts,started_at_ms)
                VALUES(?,?,?,?,?,'running',?,1,?) ON CONFLICT(job_id,step_key) DO UPDATE SET
                state='running',attempts=attempts+1,owner=excluded.owner,started_at_ms=excluded.started_at_ms,
                finished_at_ms=NULL,duration_ms=NULL,error_code=NULL,error_message=NULL""",
                (self.job_id, key, project_id, stage, input_key, self.owner, now_ms()))

    def finish_step(self, key, stage, input_key, project_id=None, result_key=None, error=None, reused=False):
        if self.job_id is None:
            return
        with self.store.batch() as conn:
            self.owned(conn)
            timestamp = now_ms()
            conn.execute("""INSERT OR IGNORE INTO report_steps(job_id,step_key,project_id,stage,input_key,state,owner,started_at_ms)
                VALUES(?,?,?,?,?,'running',?,?)""", (self.job_id, key, project_id, stage, input_key, self.owner, timestamp))
            conn.execute("""UPDATE report_steps SET state=?,result_key=?,error_code=?,error_message=?,finished_at_ms=?,
                duration_ms=?-started_at_ms WHERE job_id=? AND step_key=? AND owner=?""",
                ("failed" if error else "reused" if reused else "succeeded", result_key, getattr(error, "code", None),
                 str(error) if error else None, timestamp, timestamp, self.job_id, key, self.owner))

    def initialize_projects(self, projects):
        with self.store.batch() as conn:
            self.owned(conn)
            conn.executemany("""INSERT OR IGNORE INTO report_project_results VALUES (?,?,?,'pending','',NULL,NULL,NULL,?)""",
                ((self.job_id, p["project_id"], p["project_name"], now_ms()) for p in projects))
            conn.execute("UPDATE report_jobs SET progress_json=json_set(progress_json,'$.project_total',?) WHERE job_id=?",
                (len(projects), self.job_id))

    def project_result(self, project, input_key, state, result_key=None, error=None):
        with self.store.batch() as conn:
            row = self.owned(conn)
            timestamp = now_ms()
            conn.execute("""UPDATE report_project_results SET project_name=?,state=?,input_key=?,result_key=?,error_code=?,error_message=?,updated_at_ms=?
                WHERE job_id=? AND project_id=?""", (project["project_name"], state, input_key, result_key,
                getattr(error, "code", None), str(error) if error else None, timestamp, self.job_id, project["project_id"]))
            counts = {r[0]: r[1] for r in conn.execute("SELECT state,count(*) FROM report_project_results WHERE job_id=? GROUP BY state", (self.job_id,))}
            progress = json.loads(row["progress_json"])
            progress.update(project_current=sum(v for k, v in counts.items() if k != "pending"), project_summary=counts)
            if state == "written" and "first_project_ms" not in progress:
                created = conn.execute("SELECT created_at_ms FROM report_jobs WHERE job_id=?", (self.job_id,)).fetchone()[0]
                progress["first_project_ms"] = timestamp - created
            conn.execute("UPDATE report_jobs SET progress_json=?,updated_at_ms=? WHERE job_id=?",
                (json_text(progress), timestamp, self.job_id))

    def resume_result(self, chain_id, project_id, input_key, snapshots=()):
        with self.store.connection() as conn:
            row = conn.execute("""SELECT p.result_key FROM report_project_results p JOIN report_jobs j ON j.job_id=p.job_id
                WHERE COALESCE(json_extract(j.progress_json,'$.chain_id'),j.job_id)=? AND p.project_id=? AND p.input_key=?
                AND p.state='written' AND j.job_id!=? ORDER BY p.updated_at_ms DESC LIMIT 1""",
                (chain_id, project_id, input_key, self.job_id)).fetchone()
            if row:
                from didwhat.report_fact_policy import compatible_draft
                payload = self.material(row[0])
                if payload is not None and compatible_draft(payload, snapshots):
                    return row[0], payload
            return None, None

    def reserve_call(self, number, project_id, stage, model):
        with self.store.batch() as conn:
            self.owned(conn)
            conn.execute("INSERT INTO report_call_reservations VALUES (?,?,?,?,?,'reserved',?,NULL)",
                (self.job_id, number, project_id, stage, model, now_ms()))

    def sent_call(self, number):
        with self.store.batch() as conn:
            self.owned(conn)
            conn.execute("UPDATE report_call_reservations SET state='sent' WHERE job_id=? AND call_number=? AND state='reserved'",
                (self.job_id, number))

    def material_facts(self, keys):
        with self.store.connection() as conn:
            return [json.loads(row[0]) for row in conn.execute("SELECT payload_json FROM report_facts WHERE material_key IN (SELECT value FROM json_each(?)) ORDER BY material_key,fact_id", (json_text(sorted(keys)),))]

    def finish_call(self, number, *, uncertain=False):
        # Usage receipts remain useful even after cancellation/lease loss. They cannot publish a step.
        with self.store.batch() as conn:
            conn.execute("""UPDATE report_call_reservations SET state=CASE WHEN state='reserved' THEN 'not_sent' ELSE ? END,
                finished_at_ms=? WHERE job_id=? AND call_number=?""", ("uncertain" if uncertain else "finished", now_ms(), self.job_id, number))

    def project_page(self, job_id, limit=100, offset=0):
        with self.store.connection() as conn:
            self.repo.job(job_id)
            sql = "SELECT * FROM report_project_results WHERE job_id=?"
            rows, total = self.repo._history_page(sql, [job_id], limit, offset, "project_name,project_id")
            values = []
            for row in rows:
                value = {key: row[key] for key in ("project_id", "project_name", "state", "updated_at_ms")}
                value["error"] = {"code": row["error_code"], "message": row["error_message"]} if row["error_code"] else None
                material = self.material(row["result_key"]) if row["result_key"] else None
                value["project"] = material.get("project") if material else None
                values.append(value)
            return {"projects": values, **self.repo._page_metadata(total, offset, len(values))}

    def project_outcomes(self, job_id):
        with self.store.connection() as conn:
            rows = conn.execute("SELECT project_id,project_name,state,error_code,error_message FROM report_project_results WHERE job_id=? ORDER BY project_name,project_id", (job_id,))
            return [{"project_id": r["project_id"], "project_name": r["project_name"], "state": r["state"],
                "error": {"code": r["error_code"], "message": r["error_message"]} if r["error_code"] else None} for r in rows]

    def step_page(self, job_id, limit=100, offset=0):
        self.repo.job(job_id)
        rows, total = self.repo._history_page("SELECT * FROM report_steps WHERE job_id=?", [job_id], limit, offset, "started_at_ms,step_key")
        return {"steps": [dict(row) for row in rows], **self.repo._page_metadata(total, offset, len(rows))}

    def facts_page(self, project_id, material_key, limit=100, offset=0):
        rows, total = self.repo._history_page("SELECT fact_id,status,payload_json FROM report_facts WHERE project_id=? AND material_key=?",
            [project_id, material_key], limit, offset, "occurred_at_ms,fact_id")
        return {"facts": [json.loads(row["payload_json"]) for row in rows], **self.repo._page_metadata(total, offset, len(rows))}

    def dependents(self, material_key):
        with self.store.connection() as conn:
            return [row[0] for row in conn.execute("""WITH RECURSIVE parents(key) AS (
                SELECT parent_key FROM report_material_dependencies WHERE child_key=? UNION
                SELECT d.parent_key FROM report_material_dependencies d JOIN parents p ON d.child_key=p.key)
                SELECT key FROM parents""", (material_key,))]

    def partial_export(self, job_id):
        job = self.repo.job(job_id)
        projects, offset = [], 0
        while True:
            page = self.project_page(job_id, 100, offset)
            projects.extend(page["projects"])
            if not page["has_more"]:
                break
            offset = page["next_offset"]
        missing = [p for p in projects if p["state"] in {"pending", "failed", "stale"}]
        parts = ["# 部分报告 · 尚未完整生成", f"已成稿 {sum(p['state'] == 'written' for p in projects)} / {len(projects)} 个项目"]
        if missing:
            parts.append("## 尚缺项目\n\n" + "\n".join(f"- {p['project_name']}：{(p['error'] or {}).get('message', '尚未执行')}" for p in missing))
        for p in projects:
            if p["project"]:
                parts += ["## " + p["project_name"] + (" · 旧版本需复核" if p["state"] == "stale" else ""), p["project"]["content_md"]]
            elif p["state"] in {"no_facts", "material_gap"}:
                parts.append(f"## {p['project_name']}\n\n" + ("材料缺口，无当期可报告事实。" if p["state"] == "material_gap" else "已核对，无可报告事实。"))
        return {"job_id": job_id, "partial": True, "can_confirm": False, "report_id": job["report_id"],
            "missing_projects": [{"project_id": p["project_id"], "project_name": p["project_name"], "error": p["error"]} for p in missing],
            "content_md": "\n\n".join(parts) + "\n"}
