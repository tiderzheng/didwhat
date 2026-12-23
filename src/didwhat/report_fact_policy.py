"""Conservative work identity and current-state checks for structured facts."""
from __future__ import annotations

import re

from didwhat.report_models import ReportError


POLICY_REVISION = "scoped-facts-tickets-v4"


def reference_time(ref):
    if ref.get("timestamp_ms"):
        return ref["timestamp_ms"], ref["timestamp_ms"]
    if ref.get("date"):
        from didwhat.reporting import period_bounds
        first, after, _, _ = period_bounds(ref["date"], ref["date"], ref.get("timezone", "UTC"))
        return first, after - 1
    return None


def observed(fact):
    return max((t[0] for r in fact["references"] if (t := reference_time(r)) is not None), default=0)


def later_than(new, old):
    from didwhat.report_decisions import after_confirmed_positions
    if after_confirmed_positions(new["references"], old["references"]):
        return True
    new_times = [t for r in new["references"] if (t := reference_time(r)) is not None]
    old_times = [t for r in old["references"] if (t := reference_time(r)) is not None]
    if not new_times or not old_times:
        return False
    n, o = max(new_times), max(old_times)
    if n[0] > o[1]:
        return True
    if n != o:
        return False
    # A raw timestamp tie can be ordered only within the same source stream.
    new_refs = [r for r in new["references"] if r.get("source_id") is not None and reference_time(r) == n]
    old_refs = [r for r in old["references"] if r.get("source_id") is not None and reference_time(r) == o]
    return bool(new_refs and old_refs and {r["source_id"] for r in new_refs + old_refs} == {new_refs[0]["source_id"]}
        and min(r["seq"] for r in new_refs) > max(r["seq"] for r in old_refs))


def current_facts(values):
    return [f for f in values if not any(later_than(other, f) for other in values)]


def current_status(values):
    statuses = {f["status"] for f in current_facts(values)}
    return next(iter(statuses)) if len(statuses) == 1 else "conflicted"


def writer_context(facts):
    groups = {}
    for fact in facts:
        groups.setdefault(work_identity(fact), []).append(fact)
    statuses = {identity: current_status(values) for identity, values in groups.items()}
    result = []
    for fact in facts:
        current = statuses[work_identity(fact)]
        status = current if current != "conflicted" else "reviewed"
        # Keep the observed event and references intact; the writer's status describes
        # the work's current state, not an earlier deployment superseded by rollback.
        result.append(dict(fact, status=status, observed_status=fact["status"], current_status=current))
    return result


def work_identity(fact):
    explicit = sorted(set(re.findall(r"(?<![A-Z0-9_-])[A-Z][A-Z0-9]{1,15}-[0-9]+(?![A-Z0-9_-])",
        fact.get("title", "") + " " + fact["work"], re.I | re.ASCII)))
    explicit = sorted({ticket.upper() for ticket in explicit})
    if len(explicit) == 1:
        return "ticket:" + explicit[0]
    if explicit:
        return "tickets:" + repr(tuple(explicit))
    title, modules = fact.get("title", "").strip(), fact.get("modules", [])
    if modules and title.casefold() not in {"", "工作", "任务", "工单", "交付", "完成", "更新", "work", "task", "update"}:
        return "object:" + repr((tuple(sorted(modules)), title))
    return "exact:" + fact["work"].strip()


def validate_current_completion(item, cited, all_facts):
    if item["status"] != "completed":
        return
    complete = [f for f in cited if f["status"] == "completed"]
    groups = {}
    for fact in all_facts:
        groups.setdefault(work_identity(fact), []).append(fact)
    unfinished = {}
    for identity in {work_identity(f) for f in cited}:
        values = groups[identity]
        unfinished[identity] = any(f["status"] in {"blocked", "in_progress", "planned"} for f in values) and any(
            f["status"] in {"blocked", "in_progress", "planned"} for f in current_facts(values))
    for fact in cited:
        identity = work_identity(fact)
        if fact["status"] != "completed" and not any(work_identity(c) == identity and later_than(c, fact) for c in complete):
            raise ReportError("unsupported_report_completion", "An unfinished item cannot borrow another work item's completion; retain its actual status.", 502)
        # Explicitly linked later rollback/blockers invalidate an earlier completion claim.
        if unfinished[identity]:
            raise ReportError("unsupported_report_completion", "Later evidence changed this work item's state; preserve its rollback/blocker.", 502)


def state_history(facts):
    groups = {}
    for fact in facts:
        groups.setdefault(work_identity(fact), []).append(fact)
    return [{"work_id": identity, "current_status": current_status(values),
        "events": [{"fact_id": f["fact_id"], "observed_at_ms": observed(f), "status": f.get("observed_status", f["status"])} for f in sorted(values,
            key=lambda f: (observed(f), min((r.get("source_id", "") for r in f["references"]), default=""),
                max((r.get("seq", 0) for r in f["references"]), default=0)))]}
        for identity, values in sorted(groups.items())]


def compatible_draft(payload, snapshots=()):
    if payload.get("policy_revision") == POLICY_REVISION:
        return True
    if snapshots or payload.get("snapshot_inputs"):
        return False
    project = payload["project"]
    facts = project["facts"]
    if any(ref.get("kind") == "snapshot" for f in facts for ref in f["references"]):
        return False
    by_id = {f["fact_id"]: f for f in facts}
    try:
        for item in project["items"]:
            validate_current_completion(item, [by_id[i] for i in item["fact_ids"]], facts)
    except ReportError:
        return False
    return True
