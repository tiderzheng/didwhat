"""Dense single-project performance after the V2 recheck fixes; offline only.

Run after other builds/tests finish. Databases are temporary and suppliers mocked.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from benchmark_report_v2 import run, restart
from didwhat.models import NormalizedMessage
from report_fixtures import ms
from report_v2_fixtures import configured
from test_report_reference_groups import dense, YEAR
from test_report_v2_recheck import CompactWriter


class DelayedCompactWriter(CompactWriter):
    def handle(self, request):
        import time
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        if "facts" in data and self.delay:
            time.sleep(self.delay)
        return super().handle(request)


def measure(samples, delay):
    temporary = ROOT / ".local/report-v2/recheck-benchmark-temp"
    temporary.mkdir(parents=True, exist_ok=True)
    rows = []
    for _ in range(samples):
        with tempfile.TemporaryDirectory(dir=temporary) as directory:
            supplier = DelayedCompactWriter(delay)
            service, _ = configured(Path(directory), supplier=supplier)
            dense(service)
            rows.append(run(service, supplier, YEAR, "dense_year_default_cold", trace=False))
            service.configure_reports(dict(service.reports.settings(), input_chars=5000))
            small = dict(YEAR, style="tech")
            preview = service.preflight_report(**small)
            ready = run(service, supplier, small, "dense_year_facts_ready_small_window", trace=False)
            ready["estimated_calls"] = preview["estimated_calls"]
            rows.append(ready)
            service = restart(service, supplier)
            rows.append(run(service, supplier, small, "dense_year_draft_hit_after_restart_small_window", trace=False))
            with service.store.connection() as conn:
                material = conn.execute("SELECT cache_key FROM report_materials WHERE kind='facts' AND date_from='2026-01-04'").fetchone()[0]
            # Reconstruct only this synthetic session, not an adapter or personal log.
            from didwhat.models import NormalizedSession
            with service.store.connection() as conn:
                messages = [NormalizedMessage(row["seq"], row["role"], row["content"], row["timestamp_ms"])
                    for row in conn.execute("SELECT seq,role,content,timestamp_ms FROM source_messages ORDER BY seq")]
            messages.append(NormalizedMessage(481, "assistant", "Regression check 481 passed.", ms("2026-12-04T11:00:00Z")))
            value = NormalizedSession("codex", "default", "regression", messages[0].timestamp_ms, messages[-1].timestamp_ms,
                title="regression", messages=messages, raw_ref="synthetic/regression.jsonl")
            service.store.upsert_session(value, "core", "Core", None)
            before = len(supplier.calls)
            increment = run(service, supplier, small, "dense_year_single_day_increment_small_window", trace=False)
            increment["extracted_dates"] = sorted({c["date"] for c in supplier.calls[before:] if "evidence" in c})
            increment["protected_unchanged_material"] = material
            rows.append(increment)
            service.reports.stop()
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--delay", type=float, default=0.1)
    args = parser.parse_args()
    os.environ["DIDWHAT_TEST_KEY"] = "synthetic-benchmark-only"
    rows = measure(args.samples, args.delay)
    summary = {}
    for scenario in sorted({r["scenario"] for r in rows}):
        group = [r for r in rows if r["scenario"] == scenario]
        summary[scenario] = {"samples": len(group), "median_ms": statistics.median(r["elapsed_ms"] for r in group),
            "max_ms": max(r["elapsed_ms"] for r in group), "complete": sum(r["complete_success"] for r in group),
            "denominator": len(group), "extract_calls": [r["extract_calls"] for r in group], "write_calls": [r["write_calls"] for r in group],
            "max_rss_bytes": max(r["peak_rss_bytes"] for r in group)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"offline": True, "input": "one project, 12 active days, 40 messages/day, 480 references",
        "delay_seconds_per_call": args.delay, "concurrency": 1, "trace": False, "python": sys.version,
        "rows": rows, "summary": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
