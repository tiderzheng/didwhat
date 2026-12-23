"""Retain real OS-process recovery evidence, using marked synthetic databases only."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def measure():
    temporary = ROOT / ".local/report-v2/tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    worker = Path(__file__).with_name("report_v2_process.py")
    rows = []
    for mode in ("budget", "hard_exit"):
        with tempfile.TemporaryDirectory(prefix="process-", dir=temporary) as directory:
            def run(action):
                return subprocess.run([sys.executable, str(worker), action, directory, mode],
                    capture_output=True, text=True, encoding="utf-8", timeout=60)
            first = run("seed")
            assert first.returncode == (0 if mode == "budget" else 73), first.stderr
            with closing(sqlite3.connect(Path(directory) / "index.db")) as conn:
                written = conn.execute("SELECT count(*) FROM report_project_results WHERE state='written'").fetchone()[0]
                reports_before = conn.execute("SELECT count(*) FROM reports").fetchone()[0]
            assert written == 7 and reports_before == 0
            resumed = run("resume")
            assert resumed.returncode == 0, resumed.stderr
            result = json.loads(resumed.stdout)
            assert result == {"extract_calls": 0, "write_calls": 1, "projects": 8, "reports": 1}
            repeated = run("repeat")
            assert repeated.returncode == 0, repeated.stderr
            hot = json.loads(repeated.stdout)
            assert hot == {"extract_calls": 0, "write_calls": 0, "projects": 8, "reports": 2}
            rows.append({"mode": mode, "independent_os_processes": True, "seed_exit_code": first.returncode,
                "dead_process_lease_expiry_injected": True, "lease_ttl_seconds": 120,
                "seed_stdout": json.loads(first.stdout) if first.stdout.strip() else None,
                "written_before_resume": written, "reports_before_resume": reports_before,
                "resume_exit_code": resumed.returncode, "resume": result, "hot_restart_exit_code": repeated.returncode,
                "hot_restart": hot, "hot_restart_is_an_independent_new_draft": True})
    return {"offline": True, "synthetic_only": True, "python": sys.version, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = measure()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
