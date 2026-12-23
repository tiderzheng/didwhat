"""Scope-local repair of legacy tool flags before evidence or cached facts are used."""
from __future__ import annotations

import hashlib
import json
import time

from didwhat.report_models import ReportError, json_text
from didwhat.tool_results import execution_result


EXECUTION_REVISION = "tool-envelope-v1"


def _verification_key(source_id, seq, version, metadata):
    identity = [EXECUTION_REVISION, source_id, seq, version, metadata]
    return "execution-check:" + hashlib.sha256(json_text(identity).encode("utf-8")).hexdigest()


def remember_execution_check(conn, source_id, seq, version, metadata):
    """Ingestion has already parsed this healthy result; keep the check across restarts."""
    key = _verification_key(source_id, seq, version, metadata)
    conn.execute("INSERT OR IGNORE INTO report_extraction_cache VALUES (?,?,?)",
        (key, json_text({"execution_revision": EXECUTION_REVISION}), int(time.time() * 1000)))


def normalized_execution(conn, message):
    """Return (error flag, content version), reading only an unverified selected tool.

    All fragments inherit the full envelope's status. Correcting a false flag updates
    the existing source/version triggers, so old facts, summaries and drafts miss
    their cache identities. Explicit error flags and tool-call intentions are kept.
    """
    version = message["content_version"] if "content_version" in message.keys() else None
    if message["role"] != "tool" or message["is_error"]:
        return bool(message["is_error"]), version
    current = message if "meta_json" in message.keys() else conn.execute(
        "SELECT role,timestamp_ms,tool_name,is_error,meta_json FROM source_messages WHERE source_id=? AND seq=?",
        (message["source_id"], message["seq"])).fetchone()
    metadata = json.loads(current["meta_json"])
    if metadata.get("event") == "tool_call":
        return False, version
    source_id, seq = message["source_id"], message["seq"]
    if version is None:
        row = conn.execute("SELECT content_version FROM report_message_versions WHERE source_id=? AND seq=?",
            (source_id, seq)).fetchone()
        version = row[0] if row else None
    if version is not None and conn.execute("SELECT 1 FROM report_extraction_cache WHERE cache_key=?",
            (_verification_key(source_id, seq, version, metadata),)).fetchone():
        return False, version
    content = message["content"] if "content" in message.keys() else conn.execute(
        "SELECT content FROM source_messages WHERE source_id=? AND seq=?", (source_id, seq)).fetchone()[0]
    failed, _ = execution_result(content, metadata)
    if failed:
        changed = conn.execute("""UPDATE source_messages SET is_error=1 WHERE source_id=? AND seq=? AND role='tool'
            AND is_error=0 AND content=? AND meta_json=? AND timestamp_ms IS ? AND tool_name IS ?""",
            (source_id, seq, content, current["meta_json"], current["timestamp_ms"], current["tool_name"])).rowcount
        if changed != 1:
            raise ReportError("stale_input", "工具执行记录在校验时已变化，请重新核对所选材料。", 409)
    if failed or version is None:
        from didwhat.report_versions import version_row
        indexed = version_row(source_id, seq, current["role"], content, current["timestamp_ms"],
            current["tool_name"], failed, metadata)
        conn.execute("INSERT OR REPLACE INTO report_message_versions VALUES (?,?,?,?,?,?,?,?,?)", indexed)
        version = indexed[2]
    if not failed:
        remember_execution_check(conn, source_id, seq, version, metadata)
    return failed, version
