from __future__ import annotations

import json
import re
import time
from dataclasses import fields
from typing import Any

from didwhat.models import NormalizedSession
from didwhat.schema import delete_fts, ensure_project, upsert_fts
from didwhat.tool_results import execution_result


_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_TOOLS = {"codex", "pi", "opencode", "zcode", "dsh", "agy", "orca", "claude"}


def source_identity(tool: str, instance: str, native_id: str) -> str:
    return json.dumps([tool, instance, native_id], separators=(",", ":"))


def alias_keys(sess: NormalizedSession) -> list[str]:
    keys = [source_identity(sess.source_tool, sess.instance_name, sess.native_session_id)]
    keys.extend(source_identity(sess.source_tool, sess.instance_name, value)
        for value in sess.meta.get("equivalent_native_ids", []))
    global_codex = sess.source_tool == "codex" and bool(_UUID.fullmatch(sess.native_session_id))
    if sess.instance_name == "default" or global_codex:
        keys.append(f"{sess.source_tool}:{sess.native_session_id}")
    for link in sess.linked_ids:
        tool, sep, native_id = str(link).partition(":")
        if tool == "antigravity":
            tool = "agy"
        if not sep or tool not in _TOOLS or not native_id:
            continue
        if tool == sess.source_tool:
            # Ordinary source IDs are instance-scoped. Cross-instance Codex UUIDs are documented identities.
            if sess.instance_name != "default" and not (tool == "codex" and _UUID.fullmatch(native_id)):
                continue
        keys.append(f"{tool}:{native_id}")
    return list(dict.fromkeys(keys))


class SessionStore:
    """Canonical sessions backed by independently refreshable source identities and evidence."""

    def _join_sessions(self, conn, uids: set[str]) -> str:
        placeholders = ",".join("?" for _ in uids)
        rows = conn.execute(
            f"SELECT * FROM sessions WHERE uid IN ({placeholders}) ORDER BY synced_at_ms, uid", list(uids)
        ).fetchall()
        overrides = {r["project_id"] for r in rows if r["project_override"]}
        if len(overrides) > 1:
            raise ValueError("Linked sessions have conflicting manual project assignments: " + ", ".join(sorted(uids)))
        canonical = rows[0]["uid"]
        manual = next((r for r in rows if r["project_override"]), rows[0])
        conn.execute(
            "UPDATE sessions SET included_in_report=?, project_override=?, project_id=?, project_name=?, project_key=? WHERE uid=?",
            (int(all(r["included_in_report"] for r in rows)), manual["project_override"],
             manual["project_id"], manual["project_name"], manual["project_key"], canonical),
        )
        for row in rows[1:]:
            old = row["uid"]
            conn.execute("UPDATE session_provenance SET session_uid=? WHERE session_uid=?", (canonical, old))
            conn.execute("UPDATE session_aliases SET session_uid=? WHERE session_uid=?", (canonical, old))
            conn.execute("UPDATE session_uid_redirects SET session_uid=? WHERE session_uid=?", (canonical, old))
            conn.execute("INSERT OR REPLACE INTO session_uid_redirects VALUES (?, ?)", (old, canonical))
            delete_fts(conn, old)
            conn.execute("DELETE FROM sessions WHERE uid=?", (old,))
        return canonical

    def delete_provenance_session(self, tool: str, instance_name: str, native_session_id: str) -> bool:
        source_id = source_identity(tool, instance_name, native_session_id)
        with self.batch() as conn:
            row = conn.execute("SELECT session_uid FROM session_provenance WHERE source_id=?", (source_id,)).fetchone()
            if not row:
                return False
            uid = row[0]
            conn.execute("DELETE FROM session_provenance WHERE source_id=?", (source_id,))
            remaining = conn.execute(
                "SELECT 1 FROM session_provenance WHERE session_uid=? LIMIT 1", (uid,)
            ).fetchone()
            if remaining:
                self._refresh_session(conn, uid)
            else:
                delete_fts(conn, uid)
                conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
            return True

    def _refresh_fts(self, conn, uid: str) -> None:
        upsert_fts(conn, uid)

    def upsert_session(self, sess: NormalizedSession, project_key: str, project_name: str,
                       resolved_git_repo: str | None) -> tuple[str, bool]:
        from didwhat.storage import make_session_uid

        keys = alias_keys(sess)
        with self.batch() as conn:
            uids = {
                row[0] for key in keys
                if (row := conn.execute("SELECT session_uid FROM session_aliases WHERE alias_key=?", (key,)).fetchone())
            }
            legacy_uid = make_session_uid(sess.source_tool, sess.native_session_id)
            legacy = conn.execute(
                """SELECT * FROM sessions WHERE uid=? AND EXISTS(
                    SELECT 1 FROM session_provenance WHERE session_uid=? AND source_id LIKE 'legacy:%')""",
                (legacy_uid, legacy_uid),
            ).fetchone()
            if legacy and (
                (legacy["primary_source_tool"] == sess.source_tool and legacy["primary_instance"] == sess.instance_name)
                or (sess.source_tool == "codex" and _UUID.fullmatch(sess.native_session_id))
                or (sess.source_tool == "orca" and sess.instance_name == "default"
                    and (legacy["raw_ref"] or "").endswith(":agent_session_records:" + sess.native_session_id))
            ):
                # A v1 Orca-first row can have a native primary tool but its original Orca UID.
                # Reconcile it even when the now-correct native identity already has another row.
                uids.add(legacy_uid)
            if uids:
                uid = self._join_sessions(conn, uids) if len(uids) > 1 else next(iter(uids))
                before = json.loads(conn.execute("SELECT sources_json FROM sessions WHERE uid=?", (uid,)).fetchone()[0])
                merged = sess.source_tag not in before or len(uids) > 1
            else:
                uid = make_session_uid(sess.source_tool, sess.native_session_id, sess.instance_name)
                if conn.execute("SELECT 1 FROM sessions WHERE uid=?", (uid,)).fetchone():
                    raise ValueError(f"Session identity collision: {sess.source_tool}/{sess.instance_name}/{sess.native_session_id}")
                else:
                    data = {
                        "uid": uid, "primary_source_tool": sess.source_tool, "primary_instance": sess.instance_name,
                        "native_session_id": sess.native_session_id, "sources_json": "[]",
                        "started_at_ms": sess.started_at_ms, "ended_at_ms": sess.ended_at_ms,
                        "primary_date": "", "project_key": project_key, "project_name": project_name,
                        "title": "", "first_user_prompt": "", "summary": "", "friction_json": "{}",
                        "meta_json": "{}", "synced_at_ms": int(time.time() * 1000),
                    }
                    conn.execute(
                        f"INSERT INTO sessions({','.join(data)}) VALUES ({','.join('?' for _ in data)})", list(data.values())
                    )
                merged = False

            # Discard only the legacy selected transcript whose actual identity has now been refreshed.
            for legacy in conn.execute(
                "SELECT source_id, payload_json FROM session_provenance WHERE session_uid=? AND source_id LIKE 'legacy:%'", (uid,)
            ).fetchall():
                payload = json.loads(legacy["payload_json"])
                old_uid = legacy["source_id"].removeprefix("legacy:")
                if (
                    (payload["source_tool"] == sess.source_tool and payload["native_session_id"] == sess.native_session_id)
                    or old_uid == make_session_uid(sess.source_tool, sess.native_session_id)
                ):
                    conn.execute("DELETE FROM session_provenance WHERE source_id=?", (legacy["source_id"],))

            for message in sess.messages:
                if message.role == "tool" and not message.is_error and message.meta.get("event") != "tool_call":
                    failed, _ = execution_result(message.content, message.meta)
                    if failed:
                        message.is_error = True
                        sess.friction.tool_error_count += 1
            payload = {f.name: getattr(sess, f.name) for f in fields(sess) if f.name not in {"messages", "friction", "usage_events"}}
            payload.update(
                friction=sess.friction.to_dict(), project_key=project_key, project_name=project_name,
                git_repo=resolved_git_repo, message_count=len(sess.messages),
                evidence_incomplete=bool(sess.meta.get("evidence_incomplete")),
                usage_collected=True,
                report_stats={"count": sum(m.role != "system" for m in sess.messages),
                              "chars": sum(len(m.content) for m in sess.messages if m.role != "system")},
            )
            source_id = source_identity(sess.source_tool, sess.instance_name, sess.native_session_id)
            previous = conn.execute("SELECT payload_json FROM session_provenance WHERE source_id=?", (source_id,)).fetchone()
            retained = json.loads(previous[0]) if previous else None
            retain_evidence = bool(payload["evidence_incomplete"] and not sess.messages and retained and
                                   retained.get("message_count") and not retained.get("legacy_index"))
            if retain_evidence:
                # Temporary metadata-only degradation preserves the most recent transcript and usage.
                payload = dict(retained, evidence_incomplete=True,
                    meta=dict(retained.get("meta", {}), **sess.meta))
            for equivalent in sess.meta.get("equivalent_native_ids", []):
                if equivalent != sess.native_session_id:
                    conn.execute(
                        "DELETE FROM session_provenance WHERE session_uid=? AND source_tool=? AND instance_name=? AND native_session_id=?",
                        (uid, sess.source_tool, sess.instance_name, equivalent),
                    )
            conn.execute(
                """INSERT INTO session_provenance VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(source_id) DO UPDATE SET session_uid=excluded.session_uid, payload_json=excluded.payload_json""",
                (source_id, uid, sess.source_tool, sess.instance_name, sess.native_session_id, json.dumps(payload, ensure_ascii=False)),
            )
            from didwhat.usage_metrics import TOKEN_FIELDS
            if not retain_evidence:
                conn.execute("DELETE FROM source_model_usage WHERE source_id=?", (source_id,))
                columns = ("event_id", "timestamp_ms", "model", "failed", *TOKEN_FIELDS)
                conn.executemany(f"INSERT INTO source_model_usage(source_id,{','.join(columns)}) VALUES({','.join('?' for _ in range(len(columns)+1))})",
                    [(source_id, *(event.get(name) for name in columns)) for event in sess.usage_events])
                conn.execute("DELETE FROM source_messages WHERE source_id=?", (source_id,))
                conn.executemany(
                    "INSERT INTO source_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ((source_id, m.seq, m.role, m.content, m.timestamp_ms, m.tool_name,
                      int(m.is_error),
                      json.dumps(m.meta, ensure_ascii=False)) for m in sess.messages),
                )
                from didwhat.report_versions import index_messages
                index_messages(conn, source_id, sess.messages)
            for key in keys:
                conn.execute(
                    "INSERT INTO session_aliases VALUES (?, ?) ON CONFLICT(alias_key) DO UPDATE SET session_uid=excluded.session_uid",
                    (key, uid),
                )
            self._refresh_session(conn, uid)
            return uid, merged

    def _refresh_session(self, conn, uid: str) -> None:
        from didwhat.storage import ms_to_local_date

        row = conn.execute("SELECT * FROM sessions WHERE uid=?", (uid,)).fetchone()
        inputs = []
        for provenance in conn.execute("SELECT * FROM session_provenance WHERE session_uid=?", (uid,)).fetchall():
            payload = json.loads(provenance["payload_json"])
            payload["source_id"] = provenance["source_id"]
            stat = conn.execute(
                """SELECT count(*) AS messages, COALESCE(sum(unicode_length(content)), 0) AS chars,
                   COALESCE(sum(CASE WHEN role='assistant' THEN unicode_length(content) ELSE 0 END), 0) AS response_chars
                   FROM source_messages WHERE source_id=?""", (provenance["source_id"],),
            ).fetchone()
            payload["stats"] = dict(stat)
            inputs.append(payload)
        primary = max(inputs, key=lambda p: (
            not p.get("legacy_index"), p["source_tool"] != "orca", p["ended_at_ms"],
            p["stats"]["chars"], p["source_id"],
        ))
        transcript = max(inputs, key=lambda p: (
            p["stats"]["messages"] > 0, not p.get("legacy_index"), not p.get("evidence_incomplete"),
            p["stats"]["response_chars"], p["stats"]["chars"], p["stats"]["messages"], p["source_tool"] != "orca",
        ))
        title = primary["title"] or primary["first_user_prompt"][:80]
        orca_title = next((p["title"] for p in inputs if p["source_tool"] == "orca" and p["title"]), None)
        if orca_title and (len(title) < 4 or "prior Orca session" in title[:120] or "saved chat history below" in title[:120]):
            title = orca_title
        title = title or f"Session {primary['native_session_id'][:8]}"
        project_id, project_name = ensure_project(conn, primary["project_key"], primary["project_name"])
        project_key = primary["project_key"]
        if row["project_override"]:
            project_id = row["project_id"]
            project_name = conn.execute("SELECT display_name FROM projects WHERE project_id=?", (project_id,)).fetchone()[0]
            project_key = row["project_key"]
        friction = {
            key: max(int(p["friction"].get(key, 0)) for p in inputs)
            for key in ("tool_error_count", "retry_count", "diff_count", "files_changed", "additions", "deletions", "subagent_tasks")
        }
        friction["highlights"] = list(dict.fromkeys(h for p in inputs for h in p["friction"].get("highlights", [])))[:20]
        meta = dict(primary.get("meta") or {})
        meta.update(
            transcript_source_id=transcript["source_id"], evidence_incomplete=bool(transcript.get("evidence_incomplete")),
            legacy_reindex_required=any(p.get("legacy_index") for p in inputs),
        )
        for p in inputs:
            if p["source_tool"] == "orca":
                meta["orca_conversation_name"] = p["title"]
                meta.update(p.get("meta") or {})
        positive_starts = [p["started_at_ms"] for p in inputs if p["started_at_ms"] > 0]
        started = min(positive_starts) if positive_starts else 0
        ended = max(p["ended_at_ms"] for p in inputs)
        dates = {d for p in inputs for d in p.get("active_dates", [])}
        dates.update(ms_to_local_date(ts) for p in inputs for ts in (p["started_at_ms"], p["ended_at_ms"]) if ts > 0)
        dates.update(ms_to_local_date(r[0]) for r in conn.execute(
            """SELECT m.timestamp_ms FROM source_messages m JOIN session_provenance p ON p.source_id=m.source_id
               WHERE p.session_uid=? AND m.timestamp_ms>0""", (uid,),
        ))
        if not dates:
            dates.add(ms_to_local_date(int(time.time() * 1000)))
            meta["activity_date_inferred"] = True
        updates = {
            "primary_source_tool": primary["source_tool"], "primary_instance": primary["instance_name"],
            "native_session_id": primary["native_session_id"], "raw_ref": primary.get("raw_ref"),
            "sources_json": json.dumps(sorted({p["source_tool"] + (":" + p["instance_name"] if p["instance_name"] != "default" else "") for p in inputs}), ensure_ascii=False),
            "started_at_ms": started, "ended_at_ms": ended, "primary_date": max(dates),
            "cwd": primary.get("cwd"), "git_repo": primary.get("git_repo"), "git_branch": primary.get("git_branch"),
            "project_id": project_id, "project_key": project_key, "project_name": project_name,
            "base_project_key": primary["project_key"], "base_project_name": primary["project_name"],
            "title": title, "first_user_prompt": primary["first_user_prompt"], "summary": primary["summary"],
            "model": primary.get("model"), "turn_count": max(p["turn_count"] for p in inputs),
            "message_count": transcript["stats"]["messages"], "tool_call_count": max(p["tool_call_count"] for p in inputs),
            "tokens_used": max(p["tokens_used"] for p in inputs), "friction_json": json.dumps(friction, ensure_ascii=False),
            "meta_json": json.dumps(meta, ensure_ascii=False), "synced_at_ms": int(time.time() * 1000),
            "evidence_revision": int(row["evidence_revision"]) + 1,
            "transcript_source_id": transcript["source_id"],
        }
        conn.execute("UPDATE sessions SET " + ",".join(f"{key}=?" for key in updates) + " WHERE uid=?", [*updates.values(), uid])
        conn.execute("DELETE FROM session_dates WHERE session_uid=?", (uid,))
        conn.executemany("INSERT INTO session_dates VALUES (?, ?)", ((uid, d) for d in sorted(dates)))
        upsert_fts(conn, uid)
