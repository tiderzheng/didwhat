"""Same-input cold/hot, first-window and runtime recovery comparison; Mock only.

DIDWHAT_BENCH_SOURCE selects a retained Python source tree, without installing it.
"""
import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [os.environ.get("DIDWHAT_BENCH_SOURCE", str(ROOT / "src")), str(ROOT / "tests")]
from benchmark_report_v2 import restart, run
from benchmark_report_v2_recheck import DelayedCompactWriter
from didwhat.models import NormalizedMessage
from report_fixtures import ms, put
from report_v2_fixtures import configured
from test_report_runtime_merges import RuntimeSupplier, fourteen, WEEK


YEAR = dict(date_from="2026-01-01", date_to="2026-12-31", report_type="yearly", timezone="UTC")


class DelayedRuntimeSupplier(RuntimeSupplier):
    def __init__(self, delay):
        super().__init__()
        self.delay = delay

    def handle(self, request):
        if self.delay:
            time.sleep(self.delay)
        return super().handle(request)


def measure(samples, delay):
    directory = ROOT / ".local/report-v2/fix-10-15-2026-12-13/benchmark-temp"
    directory.mkdir(parents=True, exist_ok=True)
    rows, requests = [], []
    for sample in range(samples):
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            s, m = configured(Path(tmp), supplier=DelayedCompactWriter(delay))
            try:
                start = ms("2026-01-01T10:00:00Z")
                messages = [NormalizedMessage(n+1, "assistant", f"Check {n:03d} " + "x"*685,
                    start+(n//5)*14*86400000+n) for n in range(117)]
                _, session = put(s, "boundary", messages[:116])

                def measured(label, request=YEAR, action=None):
                    before = len(m.calls)
                    result = run(s, m, request, label, action=action, trace=False)
                    result["sample"] = sample
                    rows.append(result)
                    requests.append({"sample": sample, "case": label, "requests": m.calls[before:]})

                measured("year_116_cold")
                s = restart(s, m)
                measured("year_116_hot_after_restart")
                measured("year_116_facts_ready_new_style", dict(YEAR, style="tech"))
                for label in ("year_117_first_cross_window", "year_118_same_day", "year_119_next_day"):
                    if label == "year_117_first_cross_window":
                        session.messages.append(messages[-1])
                    else:
                        stamp = messages[-1].timestamp_ms+(100 if label == "year_118_same_day" else 86400000)
                        session.messages.append(NormalizedMessage(len(session.messages)+1, "assistant", label+" "+"x"*685, stamp))
                    s.store.upsert_session(session, "core", "Core", None)
                    measured(label+"_preprocess", action=lambda: s.preprocess_report(**YEAR, wait=True))
                    preview = s.preflight_report(**YEAR)
                    measured(label)
                    rows[-1]["estimated_calls"] = preview["estimated_calls"]
                    report = s.get_report(s.list_reports()["reports"][0]["report_id"])
                    rows[-1]["unique_citations"] = len({r["seq"] for i in report["projects"][0]["items"] for r in i["references"]})
                    if label == "year_117_first_cross_window":
                        s = restart(s, m)
                        measured("year_117_hot_after_restart")
            finally:
                s.reports.stop()
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            s, m = configured(Path(tmp), supplier=DelayedRuntimeSupplier(delay))
            try:
                fourteen(s)
                s.preprocess_report(**WEEK, wait=True)
                s.configure_reports(dict(s.reports.settings(), max_calls=3))
                before = len(m.calls)
                initial = run(s, m, WEEK, "runtime_context_stop", trace=False)
                rows.append(dict(initial, sample=sample))
                requests.append({"sample": sample, "case": "runtime_context_stop", "requests": m.calls[before:]})
                job = s.list_report_jobs()["jobs"][0]
                s = restart(s, m)
                s.configure_reports(dict(s.reports.settings(), max_calls=1))
                before = len(m.calls)
                recovered = run(s, m, WEEK, "runtime_context_resume", action=lambda: s.retry_report_job(job["job_id"], wait=True), trace=False)
                rows.append(dict(recovered, sample=sample))
                requests.append({"sample": sample, "case": "runtime_context_resume", "requests": m.calls[before:]})
                if recovered["complete_success"]:
                    report = s.get_report(s.list_reports()["reports"][0]["report_id"])
                    items = report["projects"][0]["items"]
                    rows[-1].update(unique_citations=len({r["seq"] for i in items for r in i["references"]}),
                        item_count=len(items), statuses=[i["status"] for i in items])
            finally:
                s.reports.stop()
    return rows, requests


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--delay", type=float, default=0.1)
    args = parser.parse_args()
    os.environ["DIDWHAT_TEST_KEY"] = "offline-benchmark-only"
    rows, requests = measure(args.samples, args.delay)
    summary = {}
    for case in sorted({r["scenario"] for r in rows}):
        group = [r for r in rows if r["scenario"] == case]
        summary[case] = {"samples": len(group), "median_ms": statistics.median(r["elapsed_ms"] for r in group),
            "max_ms": max(r["elapsed_ms"] for r in group), "complete": sum(r["complete_success"] for r in group),
            "denominator": len(group), "extract_calls": [r["extract_calls"] for r in group],
            "write_calls": [r["write_calls"] for r in group], "max_rss_bytes": max(r["peak_rss_bytes"] for r in group)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"offline": True, "source": os.environ.get("DIDWHAT_BENCH_SOURCE", str(ROOT / "src")),
        "input": "one project, 24 active days; 116/117 facts of about 695 characters; runtime: 14 facts, 7 themes with rollback",
        "samples": args.samples, "delay_seconds_per_call": args.delay, "concurrency": 1, "trace": False,
        "rows": rows, "summary": summary, "requests": requests}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
