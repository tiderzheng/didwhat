"""Isolated v5/v6 migration and old-source CLI rollback drill; no personal index."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from didwhat.report_freshness import legacy_semantic_manifest
from didwhat.service import DidWhatService
from report_v2_fixtures import dataset
from test_report_v2_migration import legacy_v5


def measure():
    baseline = ROOT / ".local/report-v2/baseline-source/src"
    if not (baseline / "didwhat/cli.py").is_file():
        raise RuntimeError("Restore the retained M0 baseline source before the rollback drill")
    temporary = ROOT / ".local/report-v2/tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    os.environ["DIDWHAT_TEST_KEY"] = "synthetic-migration-only"
    with tempfile.TemporaryDirectory(prefix="migration-", dir=temporary) as directory:
        path = Path(directory)
        assert path.resolve().is_relative_to(temporary.resolve())
        service, supplier, _ = dataset(path, projects=1, days=1)
        original = service.generate_report(date="2026-12-04", timezone="UTC", wait=True)
        pid = original["projects"][0]["project_id"]
        original["period_manifest"] = legacy_semantic_manifest(service, original["request"])
        original["day_manifests"][pid + ":2026-12-04"] = legacy_semantic_manifest(
            service, dict(original["request"], project_ids=[pid]), True)
        original = service.reports.repo.update_report(original, original["revision"])
        snapshot = service.save_snapshot(original["report_id"], original["revision"])["snapshots"][0]
        service.configure_reports(dict(service.reports.settings(), allow_outbound=False))
        service.reports.stop()
        legacy_v5(service)
        before = len(supplier.calls)
        upgraded = DidWhatService(service.config)
        upgraded.reports.provider_factory = supplier.provider
        assert len(supplier.calls) == before
        assert upgraded.get_report(original["report_id"])["content_md"] == original["content_md"]
        assert not upgraded.get_snapshot(snapshot["snapshot_id"])["stale"]
        upgraded.configure_reports(dict(upgraded.reports.settings(), allow_outbound=True))
        newer = upgraded.generate_report(date_from="2026-01-01", date_to="2026-12-31",
            report_type="yearly", timezone="UTC", wait=True)
        upgraded.configure_reports(dict(upgraded.reports.settings(), engine_v2=False, allow_outbound=False))
        assert upgraded.get_report(newer["report_id"])["content_md"] == newer["content_md"]
        upgraded.reports.stop()
        backup = path / "index.db.pre-v6.bak"
        recovered = path / "recovered-v5.db"
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(recovered)) as destination:
            source.backup(destination)
        with closing(sqlite3.connect(recovered)) as conn:
            assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "5"
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        environment = dict(os.environ, PYTHONPATH=str(baseline), DIDWHAT_HOME=str(path / "old-cli-home"),
            DIDWHAT_DB=str(recovered), PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        command = [sys.executable, "-c", "from didwhat.cli import main; raise SystemExit(main())"]
        read = subprocess.run(command + ["--db", str(recovered), "reports", "--show", original["report_id"], "--json"],
            cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert read.returncode == 0, read.stderr
        old = json.loads(read.stdout)
        assert old["content_md"] == original["content_md"] and old["revision"] == original["revision"]
        rejected = subprocess.run(command + ["--db", str(path / "index.db"), "reports", "--json"],
            cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert rejected.returncode != 0 and "newer" in rejected.stderr.lower(), rejected.stderr
        assert len(upgraded.list_reports()["reports"]) == 2
        return {"synthetic_only": True, "offline": True, "baseline_source": str(baseline),
            "migration_model_calls": 0, "backup_schema": 5, "upgraded_schema": 6,
            "confirmed_snapshot_preserved": True, "same_version_fallback_history_readable": True,
            "old_cli_restored_exit_code": read.returncode, "old_cli_original_content_and_revision_preserved": True,
            "old_cli_v6_rejected_exit_code": rejected.returncode, "recovered_original_reports": 1,
            "upgraded_reports_retained": 2}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = measure()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
