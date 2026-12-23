"""Loopback Web fixture: synthetic SQLite and an in-process Mock, never local adapters."""
import argparse
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from didwhat.config import DidWhatConfig
from didwhat.models import NormalizedMessage
from didwhat.service import DidWhatService
from report_fixtures import ms, put
from report_v2_fixtures import CompleteSupplier


class CapturedSupplier(CompleteSupplier):
    def __init__(self, output):
        super().__init__(0.1)
        self.output, self.urls = output, []

    def handle(self, request):
        self.urls.append(str(request.url))
        try:
            return super().handle(request)
        finally:
            self.output.write_text(json.dumps({"synthetic": True, "requests": self.calls, "urls": self.urls,
                "extract_calls": sum("evidence" in c for c in self.calls),
                "write_calls": sum("facts" in c for c in self.calls)}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mode", choices=["weekly", "scope"], default="weekly")
    parser.add_argument("--port", type=int, default=3903)
    parser.add_argument("--static", type=Path, required=True)
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--budget", type=int, default=15)
    parser.add_argument("--destination", default="https://supplier.invalid/v1")
    args = parser.parse_args()
    directory = args.directory.resolve()
    if not directory.is_relative_to(ROOT / ".local/report-v2"):
        raise SystemExit("Fixture database must be inside .local/report-v2")
    marker = directory / "SYNTHETIC_FIXTURE"
    if args.reuse:
        if not marker.is_file():
            raise SystemExit("Only an existing marked synthetic fixture may be resumed")
    else:
        if (directory / "index.db").exists():
            raise SystemExit("Refusing to reseed an existing database")
        directory.mkdir(parents=True, exist_ok=True)
        marker.write_text("independent-acceptance Mock only", encoding="utf-8")
    static = args.static.resolve(strict=True)
    if not (static / "index.html").is_file():
        raise SystemExit("Build the isolated frontend first")
    args.requests.parent.mkdir(parents=True, exist_ok=True)
    os.environ["DIDWHAT_TEST_KEY"] = "offline-browser-only"
    os.environ.pop("DIDWHAT_HTTP_TOKEN", None)
    service = DidWhatService(DidWhatConfig(data_dir=directory, db_path=directory / "index.db", port=args.port))
    service.list_sources = lambda: []

    def no_sync(*args, **kwargs):
        raise ValueError("Synthetic Web fixture never discovers or syncs local harnesses")

    service.sync = no_sync
    service.configure_reports({"allow_outbound": True, "base_url": args.destination, "api_key_env": "DIDWHAT_TEST_KEY",
        "extraction_model": "extract", "writing_model": "write", "max_calls": args.budget, "concurrency": 1})
    supplier = CapturedSupplier(args.requests)
    service.reports.provider_factory = supplier.provider
    if not args.reuse:
        ts = ms("2026-12-04T10:00:00Z")
        if args.mode == "weekly":
            for p in range(8):
                put(service, f"web-p{p}", [NormalizedMessage(1, "assistant", f"P{p} verified delivery", ts)], f"P{p}", f"p{p}")
        else:
            uid, _ = put(service, "excluded", [NormalizedMessage(1, "assistant", "OMIT_731 delivered", ts)], "P0", "p0")
            put(service, "kept", [NormalizedMessage(1, "assistant", "Public check", ts+1)], "P0", "p0")
            daily = service.generate_report(date="2026-12-04", timezone="UTC", wait=True)
            pid = daily["projects"][0]["project_id"]
            edit = service.update_report(daily["report_id"], daily["revision"], {pid: "OMIT_731 delivered. Public check. Updated wording."})
            snapshot = service.save_snapshot(edit["report_id"], edit["revision"])["snapshots"][0]
            service.set_session_included(uid, False)
            put(service, "healthy", [NormalizedMessage(1, "assistant", "Other project check", ts)], "P1", "p1")
            (directory / "seed.json").write_text(json.dumps({"snapshot_id": snapshot["snapshot_id"],
                "historical_report_id": edit["report_id"], "excluded_uid": uid, "seed_calls": len(supplier.calls)}), encoding="utf-8")
    import didwhat.api as api
    api._find_web_dist = lambda: static
    app = api.create_app(service)
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=args.port)
