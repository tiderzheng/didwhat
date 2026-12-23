"""Execution status belongs to the tool envelope, not example text in its stdout."""
from __future__ import annotations

import json
import re

_EXIT_HEADER = re.compile(r"^\s*(?:Process\s+(?:exited\s+with\s+code|exit\s+code)|exit[ _]code)\s*:?\s*(-?\d+)\s*$", re.I | re.M)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def execution_result(output, metadata=None) -> tuple[bool, int | None]:
    """Prefer native status/exit codes; recognize legacy Codex output headers."""
    envelopes = [metadata or {}]
    if isinstance(output, dict):
        envelopes.append(output)
        text = str(output.get("output") or "")
    else:
        text = str(output or "")
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            envelopes.append(parsed)
    failed, code = False, None
    for envelope in envelopes:
        failed |= bool(envelope.get("is_error") or envelope.get("isError") or envelope.get("error"))
        status = envelope.get("status")
        failed |= envelope.get("success") is False or isinstance(status, str) and status in {"error", "failed"}
        for key in ("exit_code", "exitCode"):
            value = envelope.get(key)
            if type(value) is int or isinstance(value, str) and re.fullmatch(r"-?\d+", value):
                code = int(value)
                break
        if code is not None:
            break
    if code is None:
        # Headers precede stdout. A successful command may print error examples verbatim.
        header = re.split(r"^\s*(?:Output|Command output)\s*:", _ANSI.sub("", text), maxsplit=1, flags=re.I | re.M)[0]
        match = _EXIT_HEADER.search(header[:2000])
        if match:
            code = int(match[1])
    if code is not None:
        return failed or code != 0, code
    failed |= bool(re.match(r"\s*(?:error:|fatal:|traceback \(most recent call last\))", text[:200], re.I))
    return failed, None
