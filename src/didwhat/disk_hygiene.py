from __future__ import annotations

import os
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from didwhat.config import get_archive_dir
from didwhat.schema import SCHEMA_VERSION
from didwhat.source_io import cleanup_stale_snapshots


COUNTED_TABLES = (
    "sessions",
    "session_provenance",
    "source_messages",
    "sessions_fts_map",
    "report_materials",
    "report_facts",
)

SNAPSHOT_MAX_AGE_SECONDS = 3600


def _resolve_db_path(store, config) -> Path:
    if store is not None and getattr(store, "db_path", None) is not None:
        return Path(store.db_path)
    if config is not None and getattr(config, "db_path", None) is not None:
        return Path(config.db_path)
    raise ValueError("A store or config with db_path is required")


def _file_bytes(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _footprint_bytes(db_path: Path) -> int:
    return _file_bytes(db_path) + _file_bytes(Path(str(db_path) + "-wal"))


def _snapshot_root() -> Path:
    return Path(tempfile.gettempdir()) / "didwhat-source-snapshots"


def _snapshot_stats(root: Path) -> tuple[int, int]:
    try:
        if not root.is_dir():
            return 0, 0
        with os.scandir(root) as entries:
            children = list(entries)
    except OSError:
        return 0, 0
    cutoff = time.time() - SNAPSHOT_MAX_AGE_SECONDS
    count = 0
    total = 0
    for entry in children:
        if not entry.name.startswith("didwhat-source-"):
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                continue
        except OSError:
            continue
        count += 1
        try:
            for child in Path(entry.path).rglob("*"):
                if child.is_file():
                    total += _file_bytes(child)
        except OSError:
            continue
    return count, total


def _archive_stats(archive_dir: Path) -> dict[str, Any]:
    exists = archive_dir.is_dir()
    file_count = 0
    total = 0
    if exists:
        try:
            for child in archive_dir.rglob("*"):
                if child.is_file():
                    file_count += 1
                    total += _file_bytes(child)
        except OSError:
            pass
    return {"dir": str(archive_dir), "exists": exists, "file_count": file_count, "bytes": total}


def _backup_files(db_path: Path) -> list[dict[str, Any]]:
    parent = db_path.parent
    if not parent.is_dir():
        return []
    result = []
    try:
        candidates = sorted(parent.glob("*.bak"), key=lambda path: str(path))
    except OSError:
        return []
    for path in candidates:
        if path.is_file():
            result.append({"path": str(path), "bytes": _file_bytes(path)})
    return result


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite for diagnosis without writing to the database.

    A settled database (no non-empty ``-wal``) is opened with
    ``mode=ro&immutable=1`` so SQLite creates zero ``-wal``/``-shm`` sidecars
    and takes no write locks. When a non-empty ``-wal`` exists, those committed
    WAL pages must still be inspected accurately, so we open with ``mode=ro``
    plus ``PRAGMA query_only = ON`` instead of copying a potentially huge live
    database. SQLite may create or require a ``-shm`` WAL-index (and the
    directory must be writable) when reading an active WAL database this way;
    database and WAL contents are never modified.
    """
    wal_path = Path(str(db_path) + "-wal")
    wal_bytes = _file_bytes(wal_path)
    resolved = quote(db_path.resolve().as_posix(), safe="/:")
    if wal_bytes == 0:
        uri = f"file:{resolved}?mode=ro&immutable=1"
    else:
        uri = f"file:{resolved}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _object_exists(conn: sqlite3.Connection, name: str, kind: str = "table") -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type=? AND name=?", (kind, name)
        ).fetchone()
    )


def diagnose_storage(store, config, *, archive_dir: Path | None = None) -> dict[str, Any]:
    """Inspect storage without writing, migrating, checkpointing, or touching user content."""
    db_path = _resolve_db_path(store, config)
    archive_path = Path(archive_dir) if archive_dir is not None else get_archive_dir(config)
    snapshot_root = _snapshot_root()
    backups = _backup_files(db_path)
    stale_count, stale_bytes = _snapshot_stats(snapshot_root)

    db_bytes = _file_bytes(db_path)
    wal_bytes = _file_bytes(Path(str(db_path) + "-wal"))
    page_size = page_count = freelist_count = 0
    schema_version: int | None = None
    table_counts = {name: 0 for name in COUNTED_TABLES}
    largest: list[dict[str, Any]] = []
    if db_path.is_file():
        conn = _connect_readonly(db_path)
        try:
            page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
            page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
            freelist_count = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            if _object_exists(conn, "meta"):
                row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if row:
                    try:
                        schema_version = int(row[0])
                    except (TypeError, ValueError):
                        schema_version = None
            for name in COUNTED_TABLES:
                if _object_exists(conn, name):
                    table_counts[name] = int(conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0])
            if _object_exists(conn, "source_messages"):
                rows = conn.execute(
                    """SELECT role, tool_name, length(CAST(content AS BLOB)) AS bytes
                       FROM source_messages ORDER BY bytes DESC LIMIT 5"""
                ).fetchall()
                largest = [
                    {"bytes": int(row["bytes"] or 0), "role": row["role"], "tool_name": row["tool_name"]}
                    for row in rows
                ]
        finally:
            conn.close()

    freelist_bytes = freelist_count * page_size
    recommendations: list[str] = []
    if schema_version is not None and schema_version < SCHEMA_VERSION:
        recommendations.append(
            f"Index schema {schema_version} is older than {SCHEMA_VERSION}; open DidWhat to migrate and create a backup."
        )
    if freelist_count > 0:
        recommendations.append(
            f"Reclaim {freelist_bytes} bytes of free pages with compact_storage() (VACUUM)."
        )
    if stale_count > 0:
        recommendations.append(
            f"Remove {stale_count} stale source snapshot directories ({stale_bytes} bytes) "
            "with compact_storage(clean_temp=True)."
        )
    if backups:
        recommendations.append(
            f"Review {len(backups)} migration backup files ({sum(item['bytes'] for item in backups)} bytes); "
            "they are never deleted automatically."
        )
    if wal_bytes > 32 * 1024 * 1024:
        recommendations.append(
            f"WAL is {wal_bytes} bytes; compact_storage() checkpoints and truncates it."
        )
    if largest and largest[0]["bytes"] > 1024 * 1024:
        recommendations.append(
            "Large tool output remains in source_messages but is excluded from the bounded search index."
        )
    if not recommendations:
        recommendations.append("Storage is healthy; no maintenance is required.")

    return {
        "db_path": str(db_path),
        "db_bytes": db_bytes,
        "wal_bytes": wal_bytes,
        "page_size": page_size,
        "page_count": page_count,
        "freelist_count": freelist_count,
        "freelist_bytes": freelist_bytes,
        "schema_version": schema_version,
        "table_counts": table_counts,
        "largest_messages_bytes": largest,
        "backup_files": backups,
        "stale_snapshots": {"dir": str(snapshot_root), "count": stale_count, "bytes": stale_bytes},
        "archive": _archive_stats(archive_path),
        "recommendations": recommendations,
    }


def compact_storage(store, config, *, clean_temp: bool = True, vacuum: bool = True) -> dict[str, Any]:
    db_path = _resolve_db_path(store, config)
    before_bytes = _footprint_bytes(db_path)
    cleaned_snapshots = 0
    if clean_temp:
        cleaned_snapshots = cleanup_stale_snapshots(
            _snapshot_root(), max_age_seconds=SNAPSHOT_MAX_AGE_SECONDS
        )
    if not db_path.is_file():
        return {
            "before_bytes": before_bytes,
            "after_bytes": _footprint_bytes(db_path),
            "reclaimed_bytes": 0,
            "cleaned_snapshots": cleaned_snapshots,
            "vacuumed": False,
            "wal_checkpointed": False,
        }
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        if _object_exists(conn, "sessions_fts"):
            conn.execute("INSERT INTO sessions_fts(sessions_fts) VALUES('optimize')")
        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        wal_checkpointed = bool(checkpoint is not None and int(checkpoint[0]) == 0)
        vacuumed = False
        if vacuum:
            conn.execute("VACUUM")
            vacuumed = True
            checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            wal_checkpointed = wal_checkpointed and bool(checkpoint is not None and int(checkpoint[0]) == 0)
    finally:
        conn.close()
    after_bytes = _footprint_bytes(db_path)
    return {
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
        "reclaimed_bytes": max(0, before_bytes - after_bytes),
        "cleaned_snapshots": cleaned_snapshots,
        "vacuumed": vacuumed,
        "wal_checkpointed": wal_checkpointed,
    }
