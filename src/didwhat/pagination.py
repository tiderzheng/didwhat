from __future__ import annotations

from typing import Any


def budget_page(entries: list[dict[str, Any]], total: int, offset: int, char_offset: int,
                max_messages: int, max_chars: int) -> dict[str, Any]:
    """Page content without dropping the rest of a message that exceeds a caller's budget."""
    if offset < 0 or char_offset < 0 or max_messages < 1 or max_chars < 1:
        raise ValueError("Offsets must be nonnegative and budgets must be positive")
    result = []
    used = 0
    next_offset = None
    next_char_offset = None
    for index, entry in enumerate(entries[:max_messages]):
        content = entry["content"] or ""
        start = char_offset if index == 0 else 0
        original_length = entry.get("content_length", len(content))
        slice_start = entry.get("content_offset", 0)
        if start > original_length:
            raise ValueError("char_offset exceeds the message length")
        remaining = max_chars - used
        if remaining == 0 and original_length > start:
            next_offset, next_char_offset = offset + index, start
            break
        clipped = original_length - start > remaining
        relative = start - slice_start
        piece = content[relative:relative + remaining]
        result.append(dict(entry, content=piece, content_truncated=clipped or start > 0, content_offset=start, continues=clipped))
        used += len(piece)
        if clipped:
            next_offset, next_char_offset = offset + index, start + len(piece)
            break
    if next_offset is None and offset + len(result) < total:
        next_offset, next_char_offset = offset + len(result), 0
    return {
        "messages": result, "returned_message_count": len(result), "content_chars_used": used,
        "offset": offset, "char_offset": char_offset, "has_more": next_offset is not None,
        "next_offset": next_offset, "next_char_offset": next_char_offset,
    }
