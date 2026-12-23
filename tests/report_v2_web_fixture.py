"""Isolated real-browser fixture. All model requests use a mock transport.

python tests/report_v2_web_fixture.py --port 3897 --dist .local/report-v2/build-copy/web/dist
Only .local/report-v2/browser-fixture may be used; personal indexes are never opened.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from didwhat import api as api_module
from didwhat.service import DidWhatService
from didwhat.config import DidWhatConfig
from report_v2_fixtures import CompleteSupplier, dataset
from fastapi import Request
from fastapi.responses import JSONResponse
import uvicorn


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=3897)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--fixture-name", help="Use another retained synthetic fixture; an existing name resumes its data.")
    args = parser.parse_args()
    if args.fixture_name and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.fixture_name):
        parser.error("fixture-name must contain only lowercase letters, digits, underscores and hyphens")
    fixture_root = ROOT / ".local/report-v2"
    directory = fixture_root / ("browser-fixture" + ("-" + args.fixture_name if args.fixture_name else ""))
    if not directory.resolve().is_relative_to(fixture_root.resolve()):
        raise RuntimeError("Refusing a fixture outside the synthetic task directory")
    marker = directory / "synthetic-only.json"
    if directory.exists() and (not marker.exists() or json.loads(marker.read_text(encoding="utf-8")).get("synthetic") is not True):
        raise RuntimeError("Refusing an existing unmarked directory")
    directory.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"synthetic":true}', encoding="utf-8")
    os.environ["DIDWHAT_TEST_KEY"] = "synthetic-web-only"
    supplier = CompleteSupplier(0.05)
    if (directory / "index.db").exists():
        service = DidWhatService(DidWhatConfig(data_dir=directory, db_path=directory / "index.db", port=args.port))
        service.reports.provider_factory = supplier.provider
    else:
        service, supplier, _ = dataset(directory, projects=8, days=1, supplier=supplier, max_calls=15)
        service.config.port = args.port
    # GUI source discovery/sync are stubbed too, so even an accidental click stays isolated.
    service.list_sources = lambda: []
    service.sync = lambda **kwargs: {"ok": True, "status": "ok", "total_upserted": 0, "total_merged": 0, "sources": [], "full_sync": False}
    api_module._find_web_dist = lambda: args.dist.resolve()
    app = api_module.create_app(service)
    faults = {"read_failures": 0}

    @app.middleware("http")
    async def reading_fault(request: Request, call_next):
        path = request.url.path
        if request.method == "GET" and path.startswith("/api/reports/") and len(path.split("/")) == 4 and faults["read_failures"]:
            faults["read_failures"] -= 1
            return JSONResponse({"detail": "Synthetic report-read failure; retry GET only"}, 503)
        return await call_next(request)

    @app.get("/__test/state")
    def state():
        jobs = service.list_report_jobs()["jobs"]
        reports = service.list_reports()["reports"]
        return {"synthetic": True, "extract_calls": sum("evidence" in c for c in supplier.calls),
            "write_calls": sum("facts" in c for c in supplier.calls), "requests": [{"stage": "extract" if "evidence" in c else "write", "project": c["project_name"]} for c in supplier.calls],
            "jobs": jobs, "reports": reports}

    # create_app's SPA fallback is a catch-all GET route. Keep this diagnostic ahead of it.
    app.router.routes.insert(0, app.router.routes.pop())

    @app.post("/__test/faults")
    async def inject(request: Request):
        values = await request.json()
        if "delay" in values:
            supplier.delay = max(0, min(float(values["delay"]), 3))
        if "read_failures" in values:
            faults["read_failures"] = int(values["read_failures"])
        return {"synthetic": True, "delay": supplier.delay, **faults}

    print("Synthetic V2 browser fixture; discovery disabled, mock provider only", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
