"""Summarize retained offline evidence; never open an index or call a model."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import statistics
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/report-engine-v2/fixes-2026-12-13"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def junit(name):
    suite = ET.parse(EVIDENCE / name).getroot().find("testsuite")
    return {k: int(suite.get(k)) for k in ("tests", "failures", "errors", "skipped")} | {"seconds": float(suite.get("time"))}


def printed(name, label):
    result = []
    for line in (EVIDENCE / name).read_text(encoding="utf-8").splitlines():
        line = line.lstrip(". ")
        if line.startswith(label + " "):
            value = line[len(label):].strip()
            try:
                result.append(json.loads(value))
            except json.JSONDecodeError:
                result.append(ast.literal_eval(value))
    return result


def median_rows(value):
    result = {}
    for scenario in sorted({r["scenario"] for r in value["rows"]}):
        rows = [r for r in value["rows"] if r["scenario"] == scenario]
        result[scenario] = {"samples": len(rows), "median_ms": statistics.median(r["elapsed_ms"] for r in rows),
            "max_ms": max(r["elapsed_ms"] for r in rows),
            "first_project_ms": statistics.median(r["first_project_readable_ms"] for r in rows) if all(r["first_project_readable_ms"] is not None for r in rows) else None,
            "extract_calls": [r["extract_calls"] for r in rows], "write_calls": [r["write_calls"] for r in rows],
            "body_rows": [r["body_rows"] for r in rows], "body_bytes": [r["body_bytes"] for r in rows],
            "selects": [r["selects"] for r in rows], "cache_hits": [r["cache_hits"] for r in rows],
            "body_stat_queries": [r["source_body_stat_queries"] for r in rows],
            "retries": [r["retries"] for r in rows],
            "draft_hits": [r["writing_cache_hits"] for r in rows],
            "period_hits": [r["period_summary_hits"] for r in rows],
            "summary_hits": [r["summary_cache_hits"] for r in rows],
            "known_input_tokens": [r["known_input_tokens"] for r in rows],
            "known_output_tokens": [r["known_output_tokens"] for r in rows],
            "unknown_usage_attempts": [r["usage_unknown_attempts"] for r in rows],
            "complete": sum(r["complete_success"] for r in rows), "denominator": len(rows),
            "max_rss_bytes": max(r["peak_rss_bytes"] for r in rows)}
    return result


def comparison(before, after):
    old, new = median_rows(before), median_rows(after)
    return {name: {"before_median_ms": old[name]["median_ms"], "after_median_ms": new[name]["median_ms"],
        "elapsed_change_percent": round((new[name]["median_ms"] / old[name]["median_ms"] - 1) * 100, 2)}
        for name in sorted(old.keys() & new.keys())}


def browser_summary():
    directory = EVIDENCE / "browser"
    partial = read_json(directory / "03-partial-state.json")
    restart = read_json(directory / "07-restart-no-send.json")
    pending = read_json(directory / "10-zero-before-confirm.json")
    deferred = read_json(directory / "11-defer-no-send.json")
    recovered = read_json(directory / "12-recovery-state.json")
    reread = read_json(directory / "13-reread-state.json")
    final = read_json(directory / "14-complete-report.json")
    cancelled = read_json(directory / "17-state.json")
    assert partial["extract_calls"] == 8 and partial["write_calls"] == 7 and not partial["reports"]
    assert partial["jobs"][0]["project_summary"]["written"] == 7
    assert restart["extract_calls"] == restart["write_calls"] == 0
    assert pending["extract_calls"] == pending["write_calls"] == deferred["write_calls"] == 0
    assert recovered["extract_calls"] == 0 and recovered["write_calls"] == 1 and len(recovered["reports"]) == 1
    assert recovered["requests"] == [{"stage": "write", "project": "P7"}]
    assert reread["write_calls"] == recovered["write_calls"] and len(final["projects"]) == 8 and not final["stale"]
    partial_md = (directory / "05-partial.md").read_text(encoding="utf-8-sig")
    assert all(p["content_md"] in partial_md for p in final["projects"] if p["project_name"] != "P7")
    assert cancelled["jobs"][0]["state"] == "cancelled" and cancelled["jobs"][0]["report_id"] is None
    assert len(cancelled["reports"]) == 2  # Recovery + a separate technical-style draft, not two in the recovery chain.
    exports = [read_json(directory / name) for name in ("04-partial-export.json", "14-complete-export.json")]
    assert all(r["ok"] and r["result"]["effects"]["downloads"] for r in exports)
    return {"simulation_only": True, "partial_projects": 7, "missing_project": "P7", "no_auto_send_after_restart": True,
        "no_send_before_destination_confirmation": True, "deferred_confirmation_sends": 0,
        "resume_extract_calls": 0, "resume_write_calls": 1, "actual_written_projects": ["P7"], "complete_projects": 8,
        "reports_in_recovery_chain": 1, "reread_additional_model_calls": 0, "retained_prior_project_text": True,
        "exports": ["partial_markdown", "complete_markdown"], "copy": "UI success and complete preview; OS clipboard contents not read",
        "cancelled_new_task_report": None, "separate_style_draft_count": 1,
        "automation_notes": "First cancel ref expired after the separate style job completed; rapid same-batch trusted UI clicks cancelled the next task. Chinese wait text mismatched the existing English cancelled message; live state and DOM confirmed cancellation.",
        "isolated_service_stopped": True}


if __name__ == "__main__":
    suites = {name: junit(name + ".xml") for name in ("before", "batch1-probes", "batch2-probes", "batch3-probes",
        "backend-release", "targeted-final", "compatibility-final", "send-final", "sql-fix", "handoff-probes")}
    assert suites["before"]["failures"] == 11
    assert all(not suites[name]["failures"] and not suites[name]["errors"] for name in suites if name != "before")
    assert not suites["backend-release"]["skipped"]
    browser = browser_summary()
    (EVIDENCE / "browser/acceptance.json").write_text(json.dumps(browser, ensure_ascii=False, indent=2), encoding="utf-8")
    performance = read_json(EVIDENCE / "v2-performance.json")
    long = read_json(EVIDENCE / "v2-long-performance.json")
    dense = read_json(EVIDENCE / "dense-performance.json")
    old = read_json(ROOT / "docs/report-engine-v2/v2-final.json")
    old_long = read_json(ROOT / "docs/report-engine-v2/v2-long-periods.json")
    m0 = read_json(ROOT / "docs/report-engine-v2/baseline-final.json")
    sends = printed("handoff-probes.txt", "DESTINATIONS")
    selected = printed("handoff-probes.txt", "PREPARE")
    dense_coverage = printed("targeted-final.txt", "DENSE")
    warnings = printed("targeted-final.txt", "WARNINGS")
    assert len(sends) == 5 and len(selected) == 1
    assert all(set(r["sent_to"]) == {"second-new.invalid"} for r in sends)
    assert all(set(r["actual"]) == {r["selected"]} and r["error"] == "project_not_retried" for r in selected)
    assert [r["cited"] for r in dense_coverage] == [40, 480, 480]
    assert len(warnings) == 1 and len(warnings[0]) == 3
    assert all(r["warnings"] == series[0]["warnings"] for series in warnings for r in series)
    targets = {"weekly_after_explicit_preprocessing": 60, "monthly_124_facts_ready_new_style": 180,
        "yearly_760_facts_ready_new_style": 300}
    targets = {name: {"seconds_target": limit, "median_seconds": long["summaries"][name]["median_ms"] / 1000,
        "max_seconds": long["summaries"][name]["max_ms"] / 1000,
        "passes_simulated_samples": long["summaries"][name]["max_ms"] <= limit * 1000}
        for name, limit in targets.items()}
    summary = {"offline": True, "suites": suites, "remaining_review_defects": [], "review_defects_fixed": list(range(1, 10)),
        "rename_policy": "Historical reads retain the saved name; an explicit rewrite uses the current display name.",
        "actual_sends": sends, "selected_preprocessing_sends": selected,
        "independent_provider_sends": printed("handoff-probes.txt", "INDEPENDENT_DESTINATIONS"),
        "destinations_before_confirmation": printed("targeted-final.txt", "REWRITE"),
        "subset_continuation": printed("compatibility-final.txt", "SUBSET"),
        "dense_coverage": dense_coverage, "dense_resume": printed("combined.txt", "DENSE_RESUME"),
        "known_insufficient_budget": printed("combined.txt", "KNOWN_BUDGET"),
        "warnings": warnings, "policy_recovery": printed("combined.txt", "POLICY_RECOVERY"),
        "rename_rewrite": printed("targeted-final.txt", "RENAME_REWRITE"),
        "version_connections": printed("handoff-probes.txt", "VERSION_LOOKUPS"),
        "comparison": {"retained_pre_recheck_v2": median_rows(old), "fixed_v2": median_rows(performance)},
        "same_input_changes": comparison(old, performance), "m0_to_fixed_changes": comparison(m0, performance),
        "long_comparison": {"retained_pre_recheck_v2": median_rows(old_long), "fixed_v2": median_rows(long)},
        "long_same_input_changes": comparison(old_long, long),
        "chain_rates": performance["chain_rates"], "long_chain_rates": long["chain_rates"],
        "dense_performance": median_rows(dense), "simulated_targets": targets, "browser": browser,
        "artifact_inventory": read_json(EVIDENCE / "artifact-inventory.json"),
        "real_provider_targets": "Not measured; requires separate scope/cost authorization.",
        "schema": 6, "policy_revision": "decisions-timeline-v2", "writer_revision": "reference-groups-v1"}
    (EVIDENCE / "actual-sends.json").write_text(json.dumps({k: summary[k] for k in ("actual_sends",
        "independent_provider_sends", "selected_preprocessing_sends", "destinations_before_confirmation",
        "subset_continuation")}, ensure_ascii=False, indent=2), encoding="utf-8")
    (EVIDENCE / "acceptance.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"suites": suites, "browser": browser, "fixed_performance": summary["comparison"]["fixed_v2"],
        "long_performance": summary["long_comparison"]["fixed_v2"], "dense_performance": summary["dense_performance"],
        "simulated_targets": targets}, ensure_ascii=False, indent=2))
