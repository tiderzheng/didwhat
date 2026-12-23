"""Re-extract only new cited spans when a fact mixes superseded and new evidence."""
from __future__ import annotations

import json

from didwhat.report_decisions import reference_identity
from didwhat.report_execution import normalized_execution
from didwhat.report_models import ReportError, json_text
from didwhat.report_packets import iter_packets
from didwhat.report_prompts import EXTRACTION_PROMPT, FACT_SCHEMA
from didwhat.reporting import period_bounds


def new_evidence_rows(p, session, references, day):
    first, after, _, _ = period_bounds(day, day, p.request["timezone"])
    selected = {s["source_id"] for s in session["sources"]}
    for ref in references:
        identity = reference_identity(ref)
        if identity is None or identity[0] not in selected or not identity[4]:
            raise ReportError("mixed_reference_gap", "混合引用的新证据无法独立定位；请核对并重新确认当日日报。", 409)
        source, seq, version, offset, size, quote = identity
        p.check_dispatch()
        with p.service.store.connection() as conn:
            row = conn.execute("""SELECT m.source_id,m.seq,m.role,m.timestamp_ms,m.tool_name,m.is_error,m.meta_json,
                v.content_version,v.chars FROM source_messages m JOIN report_message_versions v
                ON v.source_id=m.source_id AND v.seq=m.seq WHERE m.source_id=? AND m.seq=?
                AND m.timestamp_ms>=? AND m.timestamp_ms<?""", (source, seq, first, after)).fetchone()
            if row is None or version is not None and version != row["content_version"]:
                raise ReportError("stale_input", "混合引用的新证据已经变化；请核对后继续。", 409)
            body = conn.execute("SELECT unicode_substr(content,?,?) FROM source_messages WHERE source_id=? AND seq=?",
                (offset + 1, size, source, seq)).fetchone()[0]
            if body != quote:
                raise ReportError("mixed_reference_gap", "混合引用的新片段无法核验；历史事实保留，请重新确认。", 409)
            failed, current_version = normalized_execution(conn, row)
        event = json.loads(row["meta_json"]).get("event", "")
        yield {"evidence_id": json_text([session["uid"], source, seq]), "uid": session["uid"],
            "source_id": source, "seq": seq, "role": row["role"], "timestamp_ms": row["timestamp_ms"],
            "scope": "period", "content": body, "content_offset": offset, "content_version": current_version,
            "is_error": failed, "tool_name": row["tool_name"], "event": event, "continues": offset + size < row["chars"],
            "can_support_completion": row["role"] in ("assistant", "tool") and not failed and event != "tool_call"}


def require_coverage(facts, identities):
    actual = [reference_identity(r) for fact in facts for r in fact["references"]]
    if any(not any(a is not None and a[:2] == wanted[:2] and wanted[3] <= a[3]
            and a[3] + a[4] <= wanted[3] + wanted[4] for a in actual) for wanted in identities):
        raise ReportError("mixed_reference_gap", "混合事实的新证据未能独立提取，请重试或重新确认当日日报。", 409)


def refine_new_references(p, project, day, original, references, snapshot):
    from didwhat.report_v2 import material_key
    by_uid, result, keys = {}, [], []
    for ref in references:
        by_uid.setdefault(ref["uid"], []).append(ref)
    for uid, selected in sorted(by_uid.items()):
        session = next(s for s in project["sessions"] if s["uid"] == uid)
        identities = sorted({reference_identity(r) for r in selected}, key=repr)
        key = material_key("facts", ["confirmed-new-spans-v2", project["project_id"], uid, day,
            p.request["timezone"], session["title"], identities, p.extraction_spec])
        cached = p.repo.material(key)
        if cached is None:
            p.repo.begin_step(key, "facts", key, project["project_id"])
            sources = {s["source_id"]: s for s in session["sources"] if s["source_id"] in {r["source_id"] for r in selected}}
            base = {"schema": FACT_SCHEMA, "date": day, "timezone": p.request["timezone"],
                "project_name": project["project_id"], "session_title": session["title"]}
            fingerprint = {k: p.extraction_settings[k] for k in ("protocol", "base_url", "extraction_model",
                "output_tokens", "openai_token_parameter", "anthropic_version")}
            p.local.packet_keys = []
            fingerprint["required_spans_v2"] = True
            facts = []
            try:
                for packet in iter_packets(new_evidence_rows(p, session, selected, day), base, "evidence",
                        p.settings["input_chars"] - len(EXTRACTION_PROMPT) - 600):
                    facts.extend(p._extract_packet(packet, base, sources, fingerprint))
                require_coverage(facts, identities)
                cached = {"facts": facts, "packet_count": len(p.local.packet_keys), "refinement": True}
                with p.service.store.batch():
                    p.repo.save_material(key, "facts", project["project_id"], dict(p.request, date_from=day, date_to=day),
                        {"new_spans": identities}, p.extraction_spec, cached, p.local.packet_keys)
                    p.repo.finish_step(key, "facts", key, project["project_id"], key)
            except ReportError as error:
                p.repo.finish_step(key, "facts", key, project["project_id"], error=error)
                raise
        else:
            with p._lock:
                p.stats["cache_hits"] += cached["packet_count"]
            p.repo.finish_step(key, "facts", key, project["project_id"], key, reused=True)
        p.local.dependencies.append(key)
        keys.append(key)
        result.extend(cached["facts"])
    p.local.decisions.append({"fact_id": original["fact_id"], "reason": "mixed_reference_reextraction",
        "snapshot_id": snapshot["snapshot_id"], "snapshot_revision": snapshot["revision"], "date": day,
        "new_fact_ids": [f["fact_id"] for f in result], "material_keys": keys,
        "new_references": [list(reference_identity(r)[:5]) for r in references]})
    return result
