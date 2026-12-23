"""Optional raw evidence capture from explicitly constructed synthetic services only."""
import json
import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def record_mock_evidence(monkeypatch, request):
    target = os.environ.get("DIDWHAT_ACCEPTANCE_EVIDENCE_DIR")
    if not target:
        yield
        return
    original = request.module.configured
    created = []

    def recorded(*args, **kwargs):
        service, supplier = original(*args, **kwargs)
        created.append((service, supplier))
        return service, supplier

    monkeypatch.setattr(request.module, "configured", recorded)
    yield
    runs = []
    for service, supplier in created:
        with service.store.connection() as conn:
            reports = [service.reports.repo._report(row) for row in conn.execute("SELECT * FROM reports ORDER BY created_at_ms")]
            jobs = [dict(r) for r in conn.execute("SELECT job_id,kind,state,error_code,progress_json FROM report_jobs ORDER BY created_at_ms")]
            nodes = [dict(r) for r in conn.execute("SELECT cache_key,kind,payload_json FROM report_materials WHERE kind IN ('summary','reference_group','reference_history','split_plan') ORDER BY created_at_ms")]
            receipts = [dict(r) for r in conn.execute("SELECT job_id,call_number,project_id,stage,requested_model,state FROM report_call_reservations ORDER BY job_id,call_number")]
        runs.append({"requests": supplier.calls, "writing_urls": getattr(supplier, "urls", []),
            "outputs": getattr(supplier, "outputs", []), "reports": reports, "jobs": jobs, "nodes": nodes,
            "receipts": receipts, "extract_calls": sum("evidence" in c for c in supplier.calls),
            "write_calls": sum("facts" in c for c in supplier.calls)})
    directory = Path(target)
    directory.mkdir(parents=True, exist_ok=True)
    name = request.node.name.replace("[", "-").replace("]", "")
    (directory / (name + ".json")).write_text(json.dumps({"synthetic": True, "test": request.node.nodeid,
        "runs": runs}, ensure_ascii=False, indent=2), encoding="utf-8")
