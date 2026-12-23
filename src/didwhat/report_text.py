from __future__ import annotations

import re


ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


def terminal_text(text):
    """Readable terminal text plus a Unicode-code-point map back to the untouched source."""
    parts, offsets, start = [], [], 0
    for match in ANSI.finditer(text):
        parts.append(text[start:match.start()])
        offsets.extend(range(start, match.start()))
        start = match.end()
    parts.append(text[start:])
    offsets.extend(range(start, len(text)))
    return "".join(parts), offsets


def source_excerpt(event, fact):
    """Choose an actual source span; the model selects evidence, not its quoted bytes."""
    plain, offsets = terminal_text(event["content"])
    if not plain.strip():
        return None
    words = sorted(set(re.findall(r"[A-Za-z_][A-Za-z0-9_./-]{5,}", fact["work"] + " " + fact["result"])), key=len, reverse=True)
    anchor = next((plain.find(word) for word in words if word in plain), -1)
    start = max(0, anchor - 80) if anchor >= 0 else max(0, len(plain) - 480) if event["role"] == "tool" else 0
    end = min(len(plain), start + 480)
    raw_start, raw_end = offsets[start], offsets[end - 1] + 1
    return plain[start:end], event["content"][raw_start:raw_end], event["content_offset"] + raw_start
