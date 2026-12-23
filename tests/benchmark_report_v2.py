"""Offline same-input M0/V2 benchmark; only temporary SQLite and mocked suppliers.

DIDWHAT_BENCH_SOURCE selects the retained pre-upgrade src for a comparable baseline.
All databases are created below .local/report-v2/tmp. No personal sources are discovered.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [os.environ.get("DIDWHAT_BENCH_SOURCE", str(ROOT / "src")), str(ROOT / "tests")]
from didwhat.models import NormalizedMessage
from didwhat.report_models import ReportError
from didwhat.service import DidWhatService
from report_fixtures import Supplier, ms
from report_v2_fixtures import CompleteSupplier, ReadObserver, dataset
from report_v2_memory import MemoryObserver

WEEK = {"date_from": "2026-12-01", "date_to": "2026-12-07", "timezone": "UTC"}


def run(service, supplier, request, label, action=None, trace=True):
    observer = ReadObserver(service.store).install()
    start_calls = len(supplier.calls)
    with service.store.connection() as conn:
        db_before = conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    memory = MemoryObserver()
    memory.start()
    if trace:
        tracemalloc.start()
    started_ms = int(time.time() * 1000)
    started = time.perf_counter()
    report = error = None
    try:
        report = action() if action else service.generate_report(**request, wait=True)
    except ReportError as exc:
        error = exc.code
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    peak = tracemalloc.get_traced_memory()[1] if trace else None
    if trace:
        tracemalloc.stop()
    memory_stats = memory.finish()
    service.store.connect = observer.original
    calls = supplier.calls[start_calls:]
    job = service.list_report_jobs()["jobs"][0]
    progress = job["progress"]
    with service.store.connection() as conn:
        usage = conn.execute("""SELECT count(*) AS attempts,sum(input_tokens) AS input,sum(output_tokens) AS output,
            sum(input_tokens IS NULL OR output_tokens IS NULL) AS unknown FROM report_model_usage WHERE job_id=?""", (job["job_id"],)).fetchone()
        db_after = conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    formal = bool(report and report.get("report_id"))
    generation = (report or {}).get("generation", progress)
    first = progress["first_project_ms"] + job["created_at_ms"] - started_ms if "first_project_ms" in progress else elapsed_ms if formal else None
    return {"scenario": label, "elapsed_ms": elapsed_ms, "first_project_readable_ms": first,
        "first_project_basis": "durable_project_checkpoint" if "first_project_ms" in progress else "complete_report_only",
        "extract_calls": sum("evidence" in c for c in calls), "write_calls": sum("facts" in c for c in calls),
        "retries": sum(progress.get(k, 0) for k in ("provider_retries", "json_retries", "validation_retries")),
        "cache_hits": generation.get("cache_hits", 0), "writing_cache_hits": generation.get("writing_cache_hits", 0),
        "fact_unit_hits": generation.get("fact_unit_hits", 0), "fact_units": generation.get("fact_units", 0),
        "period_summary_hits": generation.get("period_summary_hits", 0), "summary_cache_hits": generation.get("summary_cache_hits", 0),
        "active_project_days": generation.get("active_project_days"), "peak_python_bytes": peak, **memory_stats,
        "report_projects": len((report or {}).get("projects", [])), "complete_success": formal,
        "task_success": job["state"] == "succeeded", "error": error, "partial_projects": job.get("project_summary", {}).get("written", 0),
        "known_input_tokens": usage["input"], "known_output_tokens": usage["output"], "usage_unknown_attempts": usage["unknown"] or 0,
        "ledger_attempts": usage["attempts"], "db_bytes": db_after, "db_growth_bytes": db_after - db_before,
        "saved_reports": len(service.list_reports()["reports"]), "supplier_peak_concurrency": getattr(supplier, "peak_active", None),
        **observer.stats}


def restart(service, supplier):
    service.reports.stop()
    fresh = DidWhatService(service.config)
    fresh.reports.provider_factory = supplier.provider
    return fresh


def period_series(path, rows, request, label, projects, days, delay, concurrency, trace, annual=False):
    service, supplier, values = dataset(path, projects=projects, days=days, supplier=CompleteSupplier(delay), annual=annual, concurrency=concurrency)
    rows.append(run(service, supplier, request, label + "_cold", trace=trace))
    service = restart(service, supplier)
    rows.append(run(service, supplier, request, label + "_draft_hit_after_restart", trace=trace))
    rows.append(run(service, supplier, dict(request, style="tech"), label + "_facts_ready_new_style", trace=trace))
    _, value = values[0]
    when = value.messages[0].timestamp_ms + 1 if annual else ms("2026-12-05T11:00:00Z")
    value.messages.append(NormalizedMessage(days + 1, "assistant", "Single day incremental verification", when))
    service.store.upsert_session(value, "v2-p0", "P0", None)
    rows.append(run(service, supplier, request, label + "_single_day_increment", trace=trace))
    service.reports.stop()


def measure(samples=3, delay=0, annual=False, concurrency=1, long_periods=False, trace=True, faults=False):
    temporary = ROOT / ".local/report-v2/tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    rows = []
    for _ in range(samples):
        with tempfile.TemporaryDirectory(dir=temporary) as directory:
            period_series(Path(directory), rows, WEEK, "weekly", 4, 7, delay, concurrency, trace)
        with tempfile.TemporaryDirectory(dir=temporary) as directory:
            supplier = Supplier()
            if delay:
                supplier.on_request = lambda: time.sleep(delay)
            service, supplier, _ = dataset(Path(directory), projects=8, days=1, supplier=supplier, max_calls=15)
            rows.append(run(service, supplier, WEEK, "eight_projects_budget_stop", trace=trace))
            job = service.list_report_jobs()["jobs"][0]
            service = restart(service, supplier)
            service.configure_reports(dict(service.reports.settings(), max_calls=20))
            rows.append(run(service, supplier, WEEK, "eight_projects_resume", action=lambda: service.retry_report_job(job["job_id"], wait=True), trace=trace))
            service.reports.stop()
        for projects in (2, 4, 8):
            with tempfile.TemporaryDirectory(dir=temporary) as directory:
                service, supplier, _ = dataset(Path(directory), projects=projects, days=1, supplier=CompleteSupplier(delay), concurrency=concurrency)
                rows.append(run(service, supplier, {"date": "2026-12-04", "timezone": "UTC"}, f"r12_{projects}_projects", trace=trace))
                service.reports.stop()
        if long_periods:
            monthly = {"date_from": "2026-12-01", "date_to": "2026-12-31", "timezone": "UTC", "report_type": "monthly"}
            with tempfile.TemporaryDirectory(dir=temporary) as directory:
                period_series(Path(directory), rows, monthly, "monthly_124", 4, 31, delay, concurrency, trace)
            with tempfile.TemporaryDirectory(dir=temporary) as directory:
                service, supplier, _ = dataset(Path(directory), supplier=CompleteSupplier(delay), concurrency=concurrency)
                rows.append(run(service, supplier, WEEK, "weekly_explicit_preprocessing", action=lambda: service.preprocess_report(**WEEK, wait=True), trace=trace))
                rows.append(run(service, supplier, WEEK, "weekly_after_explicit_preprocessing", trace=trace))
                service.reports.stop()
        if annual:
            yearly = {"date_from": "2024-01-01", "date_to": "2024-12-31", "timezone": "UTC", "report_type": "yearly"}
            with tempfile.TemporaryDirectory(dir=temporary) as directory:
                period_series(Path(directory), rows, yearly, "yearly_760", 20, 38, delay, concurrency, trace, annual=True)
        if faults:
            with tempfile.TemporaryDirectory(dir=temporary) as directory:
                import httpx
                service, supplier, _ = dataset(Path(directory), projects=4, days=1, supplier=CompleteSupplier(delay), concurrency=concurrency)
                original = supplier.handle
                failing = [True]
                def timeout_one_project(request):
                    data = json.loads(json.loads(request.read())["messages"][-1]["content"])
                    if failing[0] and data["project_name"] == "P1" and "facts" in data:
                        with supplier.lock:
                            supplier.calls.append(data)
                        if delay:
                            time.sleep(delay)
                        raise httpx.ReadTimeout("Synthetic persistent project timeout", request=request)
                    return original(request)
                supplier.transport = httpx.MockTransport(timeout_one_project)
                fault = run(service, supplier, WEEK, "single_supplier_project_failure", trace=trace)
                fault["fault_injection"] = "persistent_read_timeout_P1_writer"
                assert fault["error"] == "provider_timeout" and fault["partial_projects"] == 3
                rows.append(fault)
                job = service.list_report_jobs()["jobs"][0]
                failing[0] = False
                service = restart(service, supplier)
                resumed = run(service, supplier, WEEK, "single_supplier_project_resume", action=lambda: service.retry_report_job(job["job_id"], wait=True), trace=trace)
                assert resumed["complete_success"] and resumed["extract_calls"] == 0 and resumed["write_calls"] == 1
                rows.append(resumed)
                service.reports.stop()
    return rows


def summarize(rows):
    summaries = {}
    for scenario in sorted({r["scenario"] for r in rows}):
        group = [r for r in rows if r["scenario"] == scenario]
        summaries[scenario] = {"n": len(group), "median_ms": statistics.median(r["elapsed_ms"] for r in group),
            "max_ms": max(r["elapsed_ms"] for r in group), "complete_numerator": sum(r["complete_success"] for r in group), "denominator": len(group),
            "median_first_project_ms": statistics.median(r["first_project_readable_ms"] for r in group) if all(r["first_project_readable_ms"] is not None for r in group) else None,
            "max_rss_bytes": max((r["peak_rss_bytes"] for r in group if r["peak_rss_bytes"] is not None), default=None)}
    return summaries


def chain_rates(rows):
    initial = [r for r in rows if not r["scenario"].endswith("_resume") and r["scenario"] != "weekly_explicit_preprocessing"]
    recovered = [r for r in rows if r["scenario"].endswith("_resume")]
    first = sum(r["complete_success"] for r in initial)
    return {"valid_report_chains": len(initial), "first_complete": first,
        "complete_after_one_explicit_resume": first + sum(r["complete_success"] for r in recovered),
        "initial_partial_available": sum(not r["complete_success"] and r["partial_projects"] > 0 for r in initial),
        "cancelled_chains": 0, "basis": "synthetic_report_submissions; preprocessing_excluded; paired_fault_resume_counted_once"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--annual", action="store_true")
    parser.add_argument("--long-periods", action="store_true")
    parser.add_argument("--faults", action="store_true")
    parser.add_argument("--no-trace", action="store_true", help="Disable Python allocation tracing; working-set and SQL sampling remain enabled.")
    parser.add_argument("--concurrency", type=int, default=1)
    args = parser.parse_args()
    os.environ["DIDWHAT_TEST_KEY"] = "synthetic-test-only"
    rows = measure(args.samples, args.delay, args.annual, args.concurrency, args.long_periods, not args.no_trace, args.faults)
    summaries = summarize(rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"offline": True, "python": sys.version, "platform": platform.platform(),
        "source": os.environ.get("DIDWHAT_BENCH_SOURCE", str(ROOT / "src")), "delay_seconds_per_call": args.delay,
        "concurrency": args.concurrency, "samples": args.samples, "tracemalloc": not args.no_trace,
        "latency_basis": "submission_to_readable_result_including_queue_and_validation", "chain_rates": chain_rates(rows), "rows": rows, "summaries": summaries}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summaries, ensure_ascii=False, indent=2))
