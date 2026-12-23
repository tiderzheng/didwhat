from __future__ import annotations

import hashlib
import json

from didwhat.config import discover_sources
from didwhat.source_filter import matches_source


def sync_manifest(service, source=None):
    """Identify the completed source selection and its committed cursor revisions."""
    selected = [desc for desc in discover_sources(service.config)
        if matches_source(source, desc.tool, desc.instance_name)]
    keys = sorted(desc.key for desc in selected)
    descriptors = sorted([desc.key, desc.tool, desc.instance_name, desc.path, desc.enabled, desc.exists] for desc in selected)
    with service.store.connection() as conn:
        statuses = {row["source_key"]: [row["last_status"], row["last_sync_at_ms"]]
            for row in conn.execute("SELECT source_key,last_status,last_sync_at_ms FROM sources")}
        digest = hashlib.sha256()
        if keys:
            rows = conn.execute("SELECT source_key,item_key,mtime_ns,size,updated_at_ms,revision FROM sync_cursors WHERE source_key IN (" +
                ",".join("?" for _ in keys) + ") ORDER BY source_key,item_key", keys)
            for row in rows:
                digest.update(json.dumps(tuple(row), ensure_ascii=False).encode("utf-8") + b"\n")
    return {"version": 1, "source": source, "descriptors": descriptors,
        "statuses": [[key, *statuses.get(key, [None, None])] for key in keys], "cursor_revision": digest.hexdigest()}
