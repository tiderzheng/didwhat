from __future__ import annotations

from didwhat.report_models import ReportError, json_text


def iter_packets(rows, base, field, budget):
    """Pack an iterable by its complete JSON size, independent of reading pages."""
    empty_size = len(json_text(dict(base, **{field: []})))
    current, size = [], empty_size

    def fragments(row):
        if empty_size + len(json_text(row)) <= budget:
            yield row
            return
        if field != "evidence":
            raise ReportError("input_budget", "One fact exceeds the configured input-character budget; increase input_chars.")
        text, position = row["content"], 0
        while position < len(text):
            low, high, best = 1, len(text) - position, 0
            while low <= high:
                length = (low + high) // 2
                fragment = dict(row, content=text[position:position + length], content_offset=row["content_offset"] + position,
                    continues=position + length < len(text) or row["continues"])
                if empty_size + len(json_text(fragment)) <= budget:
                    best, low = length, length + 1
                else:
                    high = length - 1
            if not best:
                raise ReportError("input_budget", "Evidence metadata exceeds input_chars; increase the configured budget.")
            yield dict(row, content=text[position:position + best], content_offset=row["content_offset"] + position,
                continues=position + best < len(text) or row["continues"])
            position += best
        if not text:
            raise ReportError("input_budget", "Evidence metadata exceeds input_chars; increase the configured budget.")

    for row in rows:
        for fragment in fragments(row):
            required = len(json_text(fragment)) + bool(current)
            if current and size + required > budget:
                yield dict(base, **{field: current})
                current, size = [], empty_size
                required -= 1
            current.append(fragment)
            size += required
    if current:
        yield dict(base, **{field: current})
