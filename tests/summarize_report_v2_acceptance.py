"""Summarize preserved Mock records by job, without counting seed sends as new sends."""
import argparse
import json
from pathlib import Path


def summarize(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    values = []
    for run in data["runs"]:
        requests, position, jobs = run["requests"], 0, []
        urls = run.get("urls", [])
        writing_urls = iter(run.get("writing_urls", []))
        request_urls = urls if len(urls) == len(requests) else [next(writing_urls, None) if "facts" in c else None for c in requests]
        for job in run["jobs"]:
            progress = json.loads(job["progress_json"])
            calls = progress.get("calls", 0)
            selected = requests[position:position+calls]
            jobs.append({"kind": job["kind"], "state": job["state"], "error": job["error_code"],
                "extract": sum("evidence" in c for c in selected), "write": sum("facts" in c for c in selected),
                "request_sizes": [len(c["facts"]) for c in selected if "facts" in c],
                "projects": sorted({c.get("project_name", "") for c in selected}), "urls": request_urls[position:position+calls]})
            position += calls
        reports = []
        for report in run["reports"]:
            reports.append({"period": [report["date_from"], report["date_to"]], "type": report["report_type"],
                "revision": report["revision"], "projects": [{"name": p["project_name"],
                    "fact_coverage": len({i for item in p["items"] for i in item["fact_ids"]}),
                    "cited_sequences": sorted({r["seq"] for i in p["items"] for r in i["references"] if "seq" in r}),
                    "statuses": [i["status"] for i in p["items"]], "items": len(p["items"])} for p in report["projects"]]})
        values.append({"jobs": jobs, "reports": reports, "unassigned_requests": len(requests)-position,
            "actual_destinations": sorted({url for url in request_urls if url})})
    return {"file": path.name, "runs": values}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    records = {}
    for phase in ("before-requests", "final-requests"):
        records[phase] = {p.stem: summarize(p) for p in sorted((args.directory / phase).glob("*.json"))}
    after = records["final-requests"]
    exclusion = after["test_excluded_session_cannot_return_through_a_manual_snapshot"]["runs"][0]
    assert exclusion["jobs"][-1]["error"] == "snapshot_scope_changed" and exclusion["jobs"][-1]["write"] == 0
    preview = after["test_two_rest_previews_cannot_swap_legacy_approval"]["runs"][0]
    assert not any("beta.invalid" in url for url in preview["actual_destinations"])
    mixed = after["test_joint_old_and_new_references_cannot_erase_a_new_rollback"]["runs"][0]["reports"][-1]["projects"][0]
    assert 2 in mixed["cited_sequences"] and "blocked" in mixed["statuses"]
    split = after["test_valid_split_children_can_finish_even_if_their_combined_count_exceeds_twelve"]["runs"][0]["reports"][-1]["projects"][0]
    assert split["fact_coverage"] == 14 and split["cited_sequences"] == list(range(1, 15)) and split["items"] <= 12
    for suffix in ("", "spaced"):
        same = after["test_chinese_ticket_after_rollback-"+suffix]["runs"][0]["reports"][-1]["projects"][0]
        other = after["test_distinct_tickets_in_the_same_module_never_share_completion-"+suffix]["runs"][0]["reports"][-1]["projects"][0]
        assert set(same["statuses"]) == {"blocked"} and sorted(other["statuses"]) == ["blocked", "completed"]
    args.output.write_text(json.dumps({"synthetic": True, "seed_sends_separated_by_job": True,
        "checks": {"excluded_marker_new_sends": 0, "unapproved_beta_sends": 0, "rollback_seq": 2,
            "split_citations": 14, "chinese_spacing_equivalent": True}, "records": records}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"excluded_marker_new_sends": 0, "unapproved_beta_sends": 0,
        "rollback_seq": 2, "split_citations": 14, "records": sum(len(v) for v in records.values())}))
