"""Synthetic cold-report benchmark; never opens the user's index or harness files."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [os.environ.get("DIDWHAT_BENCH_SOURCE", str(ROOT / "src")), str(ROOT / "tests")]
from report_fixtures import ms, put, seeded
from didwhat.models import NormalizedMessage
from didwhat import generation, report_freshness, report_manager


def measure(projects, history, long_history=False):
    (ROOT / ".local/review-fix/tmp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".local/review-fix/tmp") as directory, pytest.MonkeyPatch.context() as patch:
        service, supplier, _, initial = seeded(Path(directory), patch)
        ts = ms("2026-12-08T10:00:00Z")
        for p in range(projects):
            if long_history:
                historical = [NormalizedMessage(h + 1, "assistant", "Historical " + "x" * 2000, ts - 86400000 * (h % 30 + 1)) for h in range(history)]
                if p:
                    put(service, f"project-{p}", historical + [NormalizedMessage(history + 1, "assistant", "Verified", ts)], f"P{p}", f"p{p}")
                else:
                    for index, message in enumerate(initial.messages, history + 1):
                        message.seq = index
                    initial.messages = historical + initial.messages
                    service.store.upsert_session(initial, "core", "Core", None)
            elif p:
                put(service, f"project-{p}", [NormalizedMessage(1, "assistant", "Verified", ts)], f"P{p}", f"p{p}")
            for h in range(0 if long_history else history):
                put(service, f"history-{p}-{h}", [NormalizedMessage(1, "assistant", "Historical " + "x" * 2000, ts - 86400000 * (h + 1))],
                    "Core" if p == 0 else f"P{p}", "core" if p == 0 else f"p{p}")
        stats = dict(sql_selects=0, source_stats=0, evidence_body_reads=0, semantic_body_scans=0,
                     evidence_calls=0, metadata_seconds=0.0, evidence_seconds=0.0)
        connect = service.store.connect

        def trace(sql):
            normalized = " ".join(sql.split()).lower()
            if normalized.startswith(("select", "with")):
                stats["sql_selects"] += 1
            if "sum(unicode_length(content))" in normalized:
                stats["source_stats"] += 1
            if "unicode_substr(content" in normalized:
                stats["evidence_body_reads"] += 1
            if "m.content from source_messages" in normalized:
                stats["semantic_body_scans"] += 1

        def observed():
            conn = connect()
            conn.set_trace_callback(trace)
            return conn

        service.store.connect = observed
        evidence = service.get_report_evidence

        depth = 0
        def scoped(function):
            def wrapped(*args, **kwargs):
                nonlocal depth
                outer = depth == 0
                start = time.perf_counter()
                depth += 1
                try:
                    return function(*args, **kwargs)
                finally:
                    depth -= 1
                    if outer:
                        stats["evidence_seconds"] += time.perf_counter() - start
            return wrapped

        def timed(*args, **kwargs):
            start = time.perf_counter()
            try:
                return scoped(evidence)(*args, **kwargs)
            finally:
                stats["evidence_calls"] += 1
                stats["metadata_seconds"] += time.perf_counter() - start

        service.get_report_evidence = timed
        capture = scoped(generation.capture_input)
        identity = scoped(generation.identity_manifest)
        semantic = scoped(report_freshness.semantic_manifest)
        patch.setattr(generation, "capture_input", capture)
        patch.setattr(report_freshness, "capture_input", capture)
        patch.setattr(generation, "identity_manifest", identity)
        patch.setattr(report_manager, "identity_manifest", identity)
        patch.setattr(report_freshness, "semantic_manifest", semantic)
        patch.setattr(report_manager, "semantic_manifest", semantic)
        patch.setattr(generation.GenerationPipeline, "day_sessions", scoped(generation.GenerationPipeline.day_sessions))
        rows = generation.GenerationPipeline.evidence_rows
        def timed_rows(*args, **kwargs):
            iterator = rows(*args, **kwargs)
            while True:
                try:
                    event = scoped(next)(iterator)
                except StopIteration:
                    return
                yield event
        patch.setattr(generation.GenerationPipeline, "evidence_rows", timed_rows)
        start = time.perf_counter()
        report = service.generate_report(date="2026-12-08", timezone="UTC", wait=True)
        stats["total_seconds"] = time.perf_counter() - start
        assert len(report["projects"]) == projects
        stats.update(projects=projects, history_per_project=history, long_history=long_history, model_calls=len(supplier.calls),
            report_projects=len(report["projects"]), report_items=sum(len(p["items"]) for p in report["projects"]))
        return stats


if __name__ == "__main__":
    output = Path(sys.argv[1])
    results = [measure(p, h, long) for h, long, counts in [(0, False, [2, 4, 8, 16]), (30, False, [2, 4, 8]), (500, True, [2, 4, 8])] for p in counts for _ in range(3)]
    output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    for h, p in sorted({(r["history_per_project"], r["projects"]) for r in results}):
        rows = [r for r in results if r["projects"] == p and r["history_per_project"] == h]
        print(json.dumps({k: round(sum(r[k] for r in rows) / len(rows), 6) for k in rows[0]}, ensure_ascii=False))


