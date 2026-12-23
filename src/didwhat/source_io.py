from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

import zstandard

try:
    import orjson as _orjson
except ImportError:
    _orjson = None


class SourceReadError(RuntimeError):
    """A source could not be read completely; its revision must not be acknowledged."""


@dataclass
class JsonlDeltaResult:
    reset: bool
    records: Iterator[Any]
    new_offset: int
    prefix_sha256: str
    dev: int
    ino: int


def file_revision(path: Path) -> list[int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return [st.st_mtime_ns, st.st_size, st.st_dev, st.st_ino]


def sqlite_revision(path: Path) -> str:
    """Fingerprint every file participating in committed SQLite state, without opening SQLite."""
    return json.dumps(
        [
            *(file_revision(Path(str(path) + suffix)) for suffix in ("", "-wal", "-journal")),
            _prefix(path, 100).hex(), _prefix(Path(str(path) + "-wal"), 32).hex(),
            _prefix(Path(str(path) + "-shm"), 100).hex(),
        ],
        separators=(",", ":"),
    )


def _prefix(path: Path, size: int) -> bytes:
    try:
        # A buffered read can prefetch the Windows WAL lock bytes at 120..127.
        # Read only the requested header, never the mandatory-lock region.
        with path.open("rb", buffering=0) as file:
            return file.read(size)
    except FileNotFoundError:
        return b""


def _copy_committed_wal(source: Path, target: Path, revision: str) -> bool:
    info = json.loads(revision)
    wal_header, shm = bytes.fromhex(info[4]), bytes.fromhex(info[5])
    if not wal_header:
        return True
    if len(wal_header) != 32:
        return False
    length = None
    if shm:
        if len(shm) < 96 or shm[:48] != shm[48:96] or shm[12] != 1:
            return False
        frames = struct.unpack("=I", shm[16:20])[0]
        if frames == 0:
            return True
        if shm[32:40] != wal_header[16:24]:
            return False
        page_size = struct.unpack(">I", wal_header[8:12])[0]
        length = 32 + frames * (24 + page_size)
        if length > source.stat().st_size:
            return False
    # Use the WAL-index's committed prefix; standalone DB+WAL exports without SHM are
    # recovered by SQLite from their stable, checksum-valid commit records.
    with source.open("rb") as file, target.open("wb") as copy:
        if length is None:
            shutil.copyfileobj(file, copy, 64 * 1024)
        else:
            remaining = length
            while remaining:
                block = file.read(min(remaining, 64 * 1024))
                if not block:
                    return False
                copy.write(block)
                remaining -= len(block)
    return True


class _SnapshotConnection(sqlite3.Connection):
    snapshot: tempfile.TemporaryDirectory | None = None
    source_revision: str = ""

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self.snapshot is not None:
                self.snapshot.cleanup()
                self.snapshot = None


def open_sqlite_readonly(db_path: Path, snapshot_dir: Path | None = None) -> sqlite3.Connection:
    """Read a stable private copy of DB+WAL. Never open a harness DB through SQLite.

    A copy is accepted only if source file revisions stayed unchanged throughout the copy.
    WAL recovery and SHM creation happen exclusively inside the temporary directory.
    A busy or rollback-journal source fails explicitly and remains eligible for the next sync.
    """
    db_path = db_path.resolve(strict=True)
    if snapshot_dir is not None:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        snapshot = tempfile.TemporaryDirectory(prefix="didwhat-source-", dir=snapshot_dir)
        try:
            before = sqlite_revision(db_path)
            journal = Path(str(db_path) + "-journal")
            if journal.exists() and journal.stat().st_size:
                raise SourceReadError(f"Source has an active rollback journal: {db_path}")
            target = Path(snapshot.name) / "source.db"
            shutil.copyfile(db_path, target)
            wal = Path(str(db_path) + "-wal")
            try:
                wal_size = wal.stat().st_size if wal.is_file() else 0
            except FileNotFoundError:
                wal_size = 0
            if wal_size > 0:
                if not _copy_committed_wal(wal, Path(str(target) + "-wal"), before):
                    snapshot.cleanup()
                    continue
            if before != sqlite_revision(db_path):
                snapshot.cleanup()
                continue
            uri = f"file:{quote(target.as_posix(), safe='/:')}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5.0, factory=_SnapshotConnection)
            conn.snapshot = snapshot
            conn.source_revision = before
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("BEGIN")
                conn.execute("PRAGMA schema_version").fetchone()
            except Exception:
                conn.close()
                raise
            return conn
        except Exception:
            snapshot.cleanup()
            raise
    raise SourceReadError(f"Source changed while being copied: {db_path}; retry sync when writes settle")


def cleanup_stale_snapshots(snapshot_dir: Path, max_age_seconds: int = 3600) -> int:
    """Remove only stale didwhat-source-* snapshot directories inside snapshot_dir."""
    snapshot_dir = Path(snapshot_dir)
    try:
        if not snapshot_dir.is_dir():
            return 0
        with os.scandir(snapshot_dir) as entries:
            children = list(entries)
    except FileNotFoundError:
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for entry in children:
        if not entry.name.startswith("didwhat-source-"):
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                continue
            shutil.rmtree(entry.path)
            removed += 1
        except FileNotFoundError:
            continue
        except OSError:
            continue
    return removed


def _loads_json(line: str) -> Any:
    return _orjson.loads(line) if _orjson is not None else json.loads(line)


def _decode_validate_jsonl(raw: bytes, line_number: int, path: Path) -> tuple[str, Any]:
    try:
        line = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceReadError(f"Invalid JSONL record {line_number} in {path}: {exc}") from exc
    try:
        parsed = _loads_json(line)
    except (ValueError, TypeError, RecursionError) as exc:
        raise SourceReadError(f"Invalid JSONL record {line_number} in {path}: {exc}") from exc
    return line, parsed


def _iter_jsonl_raw(path: Path, max_bytes: int, max_record: int) -> Iterator[tuple[int, bytes]]:
    def records(stream) -> Iterator[tuple[int, bytes]]:
        pending = bytearray()
        consumed = 0
        line_number = 0
        while chunk := stream.read(64 * 1024):
            consumed += len(chunk)
            if consumed > max_bytes:
                raise SourceReadError(f"Decompressed transcript exceeds {max_bytes} bytes: {path}")
            pending.extend(chunk)
            while (end := pending.find(b"\n")) >= 0:
                raw = bytes(pending[:end])
                del pending[: end + 1]
                line_number += 1
                if len(raw) > max_record:
                    raise SourceReadError(f"JSONL record {line_number} exceeds {max_record} bytes: {path}")
                if raw.strip():
                    yield line_number, raw
            if len(pending) > max_record:
                raise SourceReadError(f"JSONL record exceeds {max_record} bytes: {path}")
        if pending.strip():
            yield line_number + 1, bytes(pending)

    try:
        with path.open("rb") as file:
            if path.suffix.lower() in (".zst", ".zstd"):
                with zstandard.ZstdDecompressor().stream_reader(file) as reader:
                    yield from records(reader)
            else:
                yield from records(file)
    except (OSError, zstandard.ZstdError) as exc:
        raise SourceReadError(f"Cannot read transcript {path}: {exc}") from exc


def iter_jsonl(path: Path, max_bytes: int = 1024 * 1024 * 1024, max_record: int = 64 * 1024 * 1024) -> Iterator[str]:
    """Stream plain/zstd JSONL with explicit resource and parse failures, including the final record."""
    for line_number, raw in _iter_jsonl_raw(path, max_bytes, max_record):
        line, _ = _decode_validate_jsonl(raw, line_number, path)
        yield line


def iter_jsonl_objects(
    path: Path,
    max_bytes: int = 1024 * 1024 * 1024,
    max_record: int = 64 * 1024 * 1024,
) -> Iterator[Any]:
    """Stream plain/zstd JSONL as parsed objects with exactly one JSON parse per record."""
    for line_number, raw in _iter_jsonl_raw(path, max_bytes, max_record):
        _, parsed = _decode_validate_jsonl(raw, line_number, path)
        yield parsed


def _reset_delta() -> JsonlDeltaResult:
    return JsonlDeltaResult(True, iter(()), 0, "", 0, 0)


def iter_jsonl_delta(
    path: Path,
    offset: int,
    prefix_sha256: str,
    dev: int,
    ino: int,
    max_bytes: int = 1024 * 1024 * 1024,
    max_record: int = 64 * 1024 * 1024,
) -> JsonlDeltaResult:
    """Validate a plain JSONL file tail cursor and stream only newly appended records.

    Any identity, truncation, boundary, or prefix mismatch returns reset=True so the caller
    can re-parse this single file from the beginning instead of rescanning the whole source.
    """
    if offset < 0:
        return _reset_delta()
    try:
        with path.open("rb") as file:
            fst = os.fstat(file.fileno())
            if fst.st_dev != dev or fst.st_ino != ino or fst.st_size < offset:
                return _reset_delta()
            if path.suffix.lower() in (".zst", ".zstd"):
                return _reset_delta()
            size = fst.st_size
            if offset > 0:
                file.seek(offset - 1)
                if file.read(1) != b"\n":
                    return _reset_delta()
            file.seek(0)
            head = file.read(min(4096, size))
            current_dev, current_ino = int(fst.st_dev), int(fst.st_ino)
    except OSError as exc:
        raise SourceReadError(f"Cannot read transcript {path}: {exc}") from exc

    check_len = min(4096, offset)
    if len(head) < check_len:
        return _reset_delta()
    expected_prefix = hashlib.sha256(head[:check_len]).hexdigest()
    if offset == 0:
        if prefix_sha256 not in ("", expected_prefix):
            return _reset_delta()
    elif expected_prefix != prefix_sha256:
        return _reset_delta()

    new_offset = size
    new_prefix = hashlib.sha256(head[: min(4096, new_offset)]).hexdigest()

    def delta_records() -> Iterator[Any]:
        pending = bytearray()
        consumed = 0
        line_number = 0
        seen = 0
        try:
            with path.open("rb") as file:
                fst = os.fstat(file.fileno())
                if fst.st_dev != dev or fst.st_ino != ino or fst.st_size < new_offset:
                    raise SourceReadError(f"Transcript changed while reading delta: {path}")
                file.seek(offset)
                remaining = new_offset - offset
                while remaining > 0:
                    chunk = file.read(min(64 * 1024, remaining))
                    if not chunk:
                        raise SourceReadError(f"Transcript shortened while reading delta: {path}")
                    seen += len(chunk)
                    remaining -= len(chunk)
                    consumed += len(chunk)
                    if consumed > max_bytes:
                        raise SourceReadError(f"JSONL delta exceeds {max_bytes} bytes: {path}")
                    pending.extend(chunk)
                    while (end := pending.find(b"\n")) >= 0:
                        raw = bytes(pending[:end])
                        del pending[: end + 1]
                        line_number += 1
                        if len(raw) > max_record:
                            raise SourceReadError(f"JSONL record {line_number} exceeds {max_record} bytes: {path}")
                        if raw.strip():
                            _, parsed = _decode_validate_jsonl(raw, line_number, path)
                            yield parsed
                    if len(pending) > max_record:
                        raise SourceReadError(f"JSONL record exceeds {max_record} bytes: {path}")
                if seen != new_offset - offset:
                    raise SourceReadError(f"Transcript changed while reading delta: {path}")
                if pending.strip():
                    line_number += 1
                    if len(pending) > max_record:
                        raise SourceReadError(f"JSONL record {line_number} exceeds {max_record} bytes: {path}")
                    _, parsed = _decode_validate_jsonl(bytes(pending), line_number, path)
                    yield parsed
        except OSError as exc:
            raise SourceReadError(f"Cannot read transcript {path}: {exc}") from exc

    return JsonlDeltaResult(False, delta_records(), new_offset, new_prefix, current_dev, current_ino)
