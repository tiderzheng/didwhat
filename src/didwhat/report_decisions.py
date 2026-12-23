"""Retained human decisions replace evidence identities, never equal quote strings."""
from __future__ import annotations

import json


def human_edited(value):
    return bool(value.get("edited") or value.get("manual_decision") or value.get("provenance", {}).get("edited")
        or any(f["fact_id"].startswith("edit:") for f in value.get("facts", [])))


def reference_identity(ref):
    if ref.get("kind") != "session":
        return None
    source, seq = ref.get("source_id"), ref.get("seq")
    if source is None:
        try:
            identity = json.loads(ref.get("evidence_id", ""))
        except (ValueError, TypeError):
            identity = None
        if isinstance(identity, list) and len(identity) == 3:
            _, source, seq = identity
    if source is None or seq is None:
        return None
    quote = ref.get("raw_quote", ref.get("quote", ""))
    return (source, seq, ref.get("content_version"), ref.get("quote_offset", ref.get("content_offset", 0)), len(quote), quote)


def superseded(current, previous):
    new, old = reference_identity(current), reference_identity(previous)
    if new is None or old is None or new[:2] != old[:2] or new[3:5] != old[3:5]:
        return False
    if new[2] is not None and old[2] is not None:
        return new[2] == old[2]
    # Old references can lack a version. Match their actual span in the SAME source.
    return new[5] == old[5]


def excluded_snapshot_day(store, snapshot, day, manifest):
    """Only an explicitly excluded day may bypass manual reconfirmation."""
    uids = set(snapshot.get("source_uids", ()))
    if not uids or (day and day["sessions"]) or manifest["source_sync_errors"]:
        return False
    for project in (snapshot.get("input_manifest") or {}).get("projects", []):
        uids.update(project.get("uids", ()))
    with store.connection() as conn:
        count = conn.execute("""SELECT count(*) FROM sessions WHERE included_in_report=0
            AND uid IN (SELECT value FROM json_each(?))""", (json.dumps(sorted(uids)),)).fetchone()[0]
    return count == len(uids)


def snapshot_scope_preserved(snapshot, current):
    """An opaque confirmed edit cannot be clipped when its evidence leaves scope."""
    previous = snapshot.get("input_manifest")
    if not previous or not previous.get("projects"):
        return False
    if any((previous.get(key) or "") != (current.get(key) or "")
            for key in ("date_from", "date_to", "timezone", "search")):
        return False
    if (previous.get("source") or "").lower() != (current.get("source") or "").lower():
        return False

    def members(manifest):
        return ({uid for project in manifest["projects"] for uid in project["uids"]},
            {(source[0], source[1]) for project in manifest["projects"] for source in project["sources"]})

    old_uids, old_sources = members(previous)
    current_uids, current_sources = members(current)
    old_uids.update(snapshot["source_uids"])
    return old_uids <= current_uids and old_sources <= current_sources


def snapshot_source_positions(snapshot):
    return [list(position) for position in sorted({(ref["source_id"], ref["seq"], ref["timestamp_ms"])
        for fact in snapshot["facts"] for ref in fact["references"]
        if ref["kind"] == "session" and ref.get("source_id") is not None and ref.get("timestamp_ms") is not None})]


def after_confirmed_positions(new, old):
    positions = [position for ref in old for position in ref.get("covered_source_positions", [])]
    events = [ref for ref in new if ref.get("source_id") is not None and ref.get("timestamp_ms") is not None]
    if not positions or not events:
        return False
    for event in events:
        previous = [p for p in positions if p[0] == event["source_id"]]
        if not previous or event["seq"] <= max(p[1] for p in previous) or event["timestamp_ms"] < max(p[2] for p in previous):
            return False
    return True
