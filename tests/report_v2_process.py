"""Two independent OS processes exercise budget stop and hard exit, on a synthetic DB."""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from didwhat.config import DidWhatConfig
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from report_fixtures import Supplier
from report_v2_fixtures import dataset

action, directory, mode = sys.argv[1:]
path = Path(directory)
marker = path / "synthetic-v2-fixture.json"
os.environ["DIDWHAT_TEST_KEY"] = "synthetic-process-only"
supplier = Supplier()
log = path / "requests.jsonl"
def record():
    data = supplier.calls[-1]
    with log.open("a", encoding="utf-8") as output:
        output.write(json.dumps({"stage": "extract" if "evidence" in data else "write"}) + "\n")
supplier.on_request = record
week = {"date_from": "2026-12-01", "date_to": "2026-12-07", "timezone": "UTC"}

if action == "seed":
    if (path / "index.db").exists():
        raise RuntimeError("Refusing to seed an existing database")
    path.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"synthetic":true}', encoding="utf-8")
    service, _, _ = dataset(path, projects=8, days=1, supplier=supplier, max_calls=15 if mode == "budget" else 20)
    if mode == "hard_exit":
        from didwhat.report_v2_repository import ReportV2Repository
        finish = ReportV2Repository.finish_step
        def exit_after_eight_extractions(self, key, stage, *args, **kwargs):
            finish(self, key, stage, *args, **kwargs)
            if stage == "facts":
                with self.store.connection() as conn:
                    count = conn.execute("SELECT count(*) FROM report_project_results WHERE job_id=? AND state='written'", (self.job_id,)).fetchone()[0]
                if count == 7:
                    os._exit(73)
        ReportV2Repository.finish_step = exit_after_eight_extractions
    try:
        service.generate_report(**week, wait=True)
    except ReportError as error:
        job = service.get_report_job(error.job_id)
        print(json.dumps({"written": job["project_summary"]["written"], "extract_calls": sum("evidence" in c for c in supplier.calls),
            "write_calls": sum("facts" in c for c in supplier.calls)}))
    service.reports.stop()
elif action in {"resume", "repeat"}:
    if not marker.exists() or json.loads(marker.read_text())["synthetic"] is not True:
        raise RuntimeError("Only synthetic fixture databases are allowed")
    service = DidWhatService(DidWhatConfig(data_dir=path, db_path=path / "index.db"))
    service.reports.provider_factory = supplier.provider
    if action == "resume":
        # Simulate expiry, not a takeover of a live worker. The previous process has exited.
        with service.store.batch() as conn:
            conn.execute("UPDATE report_runtime_leases SET expires_at_ms=0")
        service.reports._run_next()
        job = service.list_report_jobs()["jobs"][0]
        assert not supplier.calls
        service.configure_reports(dict(service.reports.settings(), max_calls=20))
        report = service.retry_report_job(job["job_id"], wait=True)
    else:
        report = service.generate_report(**week, wait=True)
    service.reports.stop()
    print(json.dumps({"extract_calls": sum("evidence" in c for c in supplier.calls), "write_calls": sum("facts" in c for c in supplier.calls),
        "projects": len(report["projects"]), "reports": len(service.list_reports()["reports"])}))
else:
    raise ValueError(action)
