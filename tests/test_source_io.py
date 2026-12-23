from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
import zstandard

from didwhat.source_io import SourceReadError, iter_jsonl, open_sqlite_readonly, sqlite_revision


def test_wal_without_shm_is_read_from_private_snapshot(tmp_path: Path):
    writer_path = tmp_path / "writer.db"
    writer = sqlite3.connect(writer_path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("CREATE TABLE work(value TEXT)")
    writer.execute("INSERT INTO work VALUES ('committed in WAL')")
    writer.commit()
    source = tmp_path / "source.db"
    shutil.copyfile(writer_path, source)
    shutil.copyfile(str(writer_path) + "-wal", str(source) + "-wal")
    writer.close()
    before = {p.name: p.read_bytes() for p in tmp_path.glob("source.db*")}
    conn = open_sqlite_readonly(source, tmp_path / "snapshots")
    private = Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent
    assert conn.execute("SELECT value FROM work").fetchone()[0] == "committed in WAL"
    conn.close()
    assert not private.exists()
    assert before == {p.name: p.read_bytes() for p in tmp_path.glob("source.db*")}
    assert not Path(str(source) + "-shm").exists()


def test_live_wal_commit_revision_and_uncommitted_tail(tmp_path: Path):
    source = tmp_path / "live.db"
    writer = sqlite3.connect(source)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("PRAGMA cache_size=5")
        writer.execute("CREATE TABLE work(value TEXT)")
        writer.execute("INSERT INTO work VALUES ('first')")
        writer.commit()
        first = sqlite_revision(source)
        writer.execute("INSERT INTO work VALUES ('second')")
        writer.commit()
        assert sqlite_revision(source) != first
        writer.execute("BEGIN")
        writer.executemany("INSERT INTO work VALUES (?)", [("uncommitted" * 1000,)] * 40)
        conn = open_sqlite_readonly(source, tmp_path / "snapshots")
        try:
            assert conn.execute("SELECT count(*) FROM work").fetchone()[0] == 2
        finally:
            conn.close()
        writer.rollback()
    finally:
        writer.close()


def test_rollback_journal_is_an_explicit_safe_read_failure(tmp_path: Path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE work(value)")
    conn.commit()
    conn.close()
    Path(str(source) + "-journal").write_bytes(b"active journal")
    with pytest.raises(SourceReadError, match="rollback journal"):
        open_sqlite_readonly(source, tmp_path / "snapshots")
    assert not list((tmp_path / "snapshots").iterdir())


@pytest.mark.parametrize("compressed", [False, True])
def test_jsonl_streams_tail_and_reports_resource_or_parse_failure(tmp_path: Path, compressed: bool):
    data = b'{"message":"first"}\n' + b'{"message":"' + b"x" * 300000 + b'"}\n{"message":"final evidence"}'
    path = tmp_path / ("log.jsonl.zst" if compressed else "log.jsonl")
    path.write_bytes(zstandard.ZstdCompressor().compress(data) if compressed else data)
    assert list(iter_jsonl(path))[-1] == '{"message":"final evidence"}'
    with pytest.raises(SourceReadError, match="exceeds"):
        list(iter_jsonl(path, max_bytes=1000))
    with pytest.raises(SourceReadError, match="record"):
        list(iter_jsonl(path, max_record=1000))
    path.write_bytes(zstandard.ZstdCompressor().compress(b'{"bad":') if compressed else b'{"bad":')
    with pytest.raises(SourceReadError, match="Invalid JSONL"):
        list(iter_jsonl(path))


def test_normal_large_harness_record_fits_the_documented_budget(tmp_path: Path):
    path = tmp_path / "large.jsonl.zst"
    data = b'{"message":"' + b"x" * (5 * 1024 * 1024) + b'"}\n'
    path.write_bytes(zstandard.ZstdCompressor().compress(data))
    assert len(next(iter_jsonl(path))) == len(data) - 1
    with pytest.raises(SourceReadError, match="record"):
        list(iter_jsonl(path, max_record=4 * 1024 * 1024))
