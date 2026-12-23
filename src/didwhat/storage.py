from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import time
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from didwhat.config import get_archive_dir
from didwhat.models import ProjectRule, SourceDescriptor
from didwhat.session_store import SessionStore


from didwhat.schema import ensure_project, initialize_schema, update_fts_project


def ms_to_local_date(ts_ms: int) -> str:
    try:
        dt = datetime.fromtimestamp(ts_ms / 1000.0)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")


def make_session_uid(source_tool: str, native_session_id: str, instance_name: str = "default") -> str:
    source = source_tool if instance_name == "default" else f"{source_tool}:{instance_name}"
    raw = f"{source}:{native_session_id}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


class DidWhatStore(SessionStore):
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.write_lock = threading.RLock()
        self.sync_lock = threading.RLock()
        self._init_db()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        # SQLite's built-in TEXT length/substr stop at NUL; evidence offsets count all code points.
        conn.create_function("unicode_length", 1, len, deterministic=True)
        conn.create_function("unicode_substr", 3, lambda text, start, count: text[start - 1:start - 1 + count], deterministic=True)
        return conn

    @contextmanager
    def reuse_connection(self):
        """Reuse a handle on this worker only, never a transaction across calls."""
        if getattr(self._local, "worker_db", None) is not None:
            yield
            return
        conn = self.connect()
        self._local.worker_db = conn
        try:
            yield
        finally:
            self._local.worker_db = None
            conn.close()

    @property
    def transaction_token(self):
        return getattr(self._local, "transaction_token", None)

    @contextmanager
    def _tx(self, *, write=False) -> Iterator[sqlite3.Connection]:
        active = getattr(self._local, "connection", None)
        if active is not None:
            yield active
            return
        worker = getattr(self._local, "worker_db", None)
        conn = worker if worker is not None else self.connect()
        self._local.connection = conn
        self._local.transaction_token = object()
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn
        finally:
            self._local.connection = None
            self._local.transaction_token = None
            if worker is None:
                conn.close()

    @contextmanager
    def batch(self) -> Iterator[sqlite3.Connection]:
        """One writer and a transaction scoped to its owning thread."""
        with self.write_lock, self._tx(write=True) as conn:
            yield conn

    def connection(self):
        """A closing connection context; connect() remains available for explicit caller ownership."""
        return self._tx()

    def canonical_project_id(self, project_id: str) -> str:
        with self.connection() as conn:
            while True:
                row = conn.execute("SELECT merged_into FROM projects WHERE project_id=?", (project_id,)).fetchone()
                if not row or not row[0]:
                    return project_id
                project_id = row[0]

    def _init_db(self) -> None:
        with self.write_lock, self.connection() as conn:
            has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
            version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() if has_meta else None
            backup_suffixes = {1: ".pre-v2.bak", 2: ".pre-v5.bak", 3: ".pre-v5.bak",
                               4: ".pre-v5.bak", 5: ".pre-v6.bak", 6: ".pre-v7.bak"}
            if version and int(version[0]) in backup_suffixes:
                old_version = int(version[0])
                suffix = backup_suffixes[old_version]
                backup_path = self.db_path.with_name(self.db_path.name + suffix)
                if not backup_path.exists():
                    backup = sqlite3.connect(str(backup_path))
                    try:
                        conn.backup(backup)
                    finally:
                        backup.close()
                    size_mb = backup_path.stat().st_size / (1024 * 1024)
                    print(
                        f"DidWhat: created schema v{old_version} backup at {backup_path} ({size_mb:.2f} MB)",
                        file=sys.stderr,
                    )
            initialize_schema(conn)

    def get_revision(self, source_key: str, item_key: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute("SELECT revision FROM sync_cursors WHERE source_key=? AND item_key=?", (source_key, item_key)).fetchone()
            return row[0] if row else None

    def set_revision(self, source_key: str, item_key: str, revision: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE sync_cursors SET revision=? WHERE source_key=? AND item_key=?", (revision, source_key, item_key))

    # --- Sync cursors ---

    def get_cursor(self, source_key: str, item_key: str) -> tuple[int, int, int] | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT mtime_ns, size, updated_at_ms FROM sync_cursors WHERE source_key=? AND item_key=?",
                (source_key, item_key),
            ).fetchone()
            if not row:
                return None
            return int(row["mtime_ns"]), int(row["size"]), int(row["updated_at_ms"])

    def set_cursor(
        self, source_key: str, item_key: str, mtime_ns: int = 0, size: int = 0, updated_at_ms: int = 0
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO sync_cursors(source_key, item_key, mtime_ns, size, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_key, item_key) DO UPDATE SET
                    mtime_ns=excluded.mtime_ns,
                    size=excluded.size,
                    updated_at_ms=excluded.updated_at_ms
                """,
                (source_key, item_key, mtime_ns, size, updated_at_ms),
            )

    def clear_cursors(self, source_key: str | None = None) -> None:
        with self.connection() as conn:
            if source_key:
                conn.execute("DELETE FROM sync_cursors WHERE source_key=?", (source_key,))
            else:
                conn.execute("DELETE FROM sync_cursors")

    # --- Sources ---

    def upsert_source_status(
        self,
        desc: SourceDescriptor,
        status: str,
        error: str | None = None,
    ) -> None:
        now_ms = int(time.time() * 1000)
        with self.batch() as conn:
            cnt_row = conn.execute(
                "SELECT COUNT(DISTINCT session_uid) AS c FROM session_provenance WHERE source_tool=? AND instance_name=?",
                (desc.tool, desc.instance_name),
            ).fetchone()
            cnt = int(cnt_row["c"]) if cnt_row else 0
            conn.execute(
                """
                INSERT INTO sources(source_key, tool, instance_name, display_name, path, exists_flag, enabled,
                                    last_sync_at_ms, last_status, last_error, session_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key) DO UPDATE SET
                    display_name=excluded.display_name,
                    path=excluded.path,
                    exists_flag=excluded.exists_flag,
                    enabled=excluded.enabled,
                    last_sync_at_ms=COALESCE(excluded.last_sync_at_ms, sources.last_sync_at_ms),
                    last_status=excluded.last_status,
                    last_error=excluded.last_error,
                    session_count=excluded.session_count
                """,
                (
                    desc.key,
                    desc.tool,
                    desc.instance_name,
                    desc.display_name,
                    desc.path,
                    1 if desc.exists else 0,
                    1 if desc.enabled else 0,
                    now_ms if status == "ok" else None,
                    status,
                    error,
                    cnt,
                ),
            )

    def list_sources(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM sources ORDER BY tool, instance_name"
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Project rules ---

    def list_project_rules(self) -> list[ProjectRule]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM project_rules ORDER BY priority ASC, id ASC"
            ).fetchall()
            return [
                ProjectRule(
                    id=int(r["id"]),
                    pattern=r["pattern"],
                    match_type=r["match_type"],
                    project_name=r["project_name"],
                    priority=int(r["priority"]),
                    enabled=bool(r["enabled"]),
                )
                for r in rows
            ]

    def upsert_project_rule(
        self,
        pattern: str,
        match_type: str,
        project_name: str,
        priority: int = 100,
    ) -> int:
        now_ms = int(time.time() * 1000)
        with self.connection() as conn:
            existing = conn.execute(
                "SELECT id FROM project_rules WHERE pattern=? AND match_type=?",
                (pattern, match_type),
            ).fetchone()
            if existing:
                rid = int(existing["id"])
                conn.execute(
                    "UPDATE project_rules SET project_name=?, priority=?, enabled=1 WHERE id=?",
                    (project_name, priority, rid),
                )
                return rid
            cur = conn.execute(
                """
                INSERT INTO project_rules(pattern, match_type, project_name, priority, enabled, created_at_ms)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (pattern, match_type, project_name, priority, now_ms),
            )
            return int(cur.lastrowid)

    def delete_project_rule(self, rule_id: int) -> bool:
        with self.connection() as conn:
            cur = conn.execute("DELETE FROM project_rules WHERE id=?", (rule_id,))
            return cur.rowcount > 0


    # --- User mutations (review workflow) ---

    def set_session_included(self, uid: str, included: bool) -> bool:
        with self.batch() as conn:
            redirect = conn.execute("SELECT session_uid FROM session_uid_redirects WHERE old_uid=?", (uid,)).fetchone()
            if redirect:
                uid = redirect[0]
            cur = conn.execute(
                "UPDATE sessions SET included_in_report=? WHERE uid=?",
                (1 if included else 0, uid),
            )
            return cur.rowcount > 0

    def set_session_project_override(self, uid: str, project_name: str | None) -> bool:
        with self.batch() as conn:
            redirect = conn.execute("SELECT session_uid FROM session_uid_redirects WHERE old_uid=?", (uid,)).fetchone()
            if redirect:
                uid = redirect[0]
            row = conn.execute("SELECT * FROM sessions WHERE uid=?", (uid,)).fetchone()
            if not row:
                return False
            pn = project_name.strip() if project_name else None
            if pn:
                key = f"override:{pn.casefold()}"
                existing_identity = conn.execute("SELECT project_id FROM project_identities WHERE project_key=?", (key,)).fetchone()
                if not existing_identity:
                    targets = conn.execute("SELECT project_id FROM projects WHERE lower(display_name)=lower(?) AND merged_into IS NULL", (pn,)).fetchall()
                    if len(targets) > 1:
                        raise ValueError(f"Project name is ambiguous: {pn}; rename the target project first")
                    if targets:
                        conn.execute("INSERT INTO project_identities VALUES (?, ?)", (key, targets[0][0]))
                project_id, display = ensure_project(conn, key, pn)
            else:
                pn = None
                key = row["base_project_key"]
                project_id, display = ensure_project(conn, key, row["base_project_name"])
            conn.execute(
                "UPDATE sessions SET project_override=?, project_id=?, project_key=?, project_name=?, evidence_revision=evidence_revision+1 WHERE uid=?",
                (pn, project_id, key, display, uid),
            )
            update_fts_project(conn, [uid], display)
            return True

    def rename_project(self, old_name: str, new_name: str, project_id: str | None = None) -> int:
        nn = new_name.strip()
        if not nn:
            raise ValueError("Project name cannot be empty")
        with self.batch() as conn:
            if project_id:
                rows = conn.execute("SELECT * FROM projects WHERE project_id=? AND merged_into IS NULL", (project_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM projects WHERE lower(display_name)=lower(?) AND merged_into IS NULL", (old_name.strip(),)).fetchall()
            if not rows:
                return 0
            if len(rows) > 1:
                raise ValueError(f"Project name is ambiguous: {old_name}; supply project_id")
            current = rows[0]
            source_id = current["project_id"]
            targets = [] if nn.casefold() == current["display_name"].casefold() else conn.execute(
                "SELECT project_id FROM projects WHERE lower(display_name)=lower(?) AND merged_into IS NULL AND project_id!=?", (nn, source_id)
            ).fetchall()
            if len(targets) > 1:
                raise ValueError(f"Merge target name is ambiguous: {nn}")
            if targets:
                target_id = targets[0][0]
                conn.execute("UPDATE project_identities SET project_id=? WHERE project_id=?", (target_id, source_id))
                conn.execute("UPDATE projects SET merged_into=? WHERE project_id=?", (target_id, source_id))
            else:
                target_id = source_id
                conn.execute("UPDATE projects SET display_name=?, user_named=1 WHERE project_id=?", (nn, source_id))
            changed = conn.execute(
                """UPDATE sessions SET project_id=?, project_name=?, evidence_revision=evidence_revision+1,
                   project_override=CASE WHEN project_override IS NULL THEN NULL ELSE ? END WHERE project_id=?""",
                (target_id, nn, nn, source_id),
            ).rowcount
            uids = [r[0] for r in conn.execute("SELECT uid FROM sessions WHERE project_id=?", (target_id,)).fetchall()]
            update_fts_project(conn, uids, nn)
            return changed


def get_storage_report(config, archive_dir=None):
    from didwhat.disk_hygiene import diagnose_storage

    if archive_dir is None:
        archive_dir = get_archive_dir(config)
    return diagnose_storage(None, config, archive_dir=archive_dir)


def compact_storage(config, clean_temp: bool = True, vacuum: bool = True):
    from didwhat.disk_hygiene import compact_storage as _compact_storage

    store = DidWhatStore(config.db_path)
    return _compact_storage(store, config, clean_temp=clean_temp, vacuum=vacuum)
