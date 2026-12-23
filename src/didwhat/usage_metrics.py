from __future__ import annotations


TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "other_tokens", "total_tokens")


def number(value):
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    if isinstance(value, str) and value.isdecimal():
        return int(value)
    return None


def normalize_usage(raw, kind="openai"):
    """Input includes cache reads/writes; cached tokens are subsets, never added twice."""
    if not isinstance(raw, dict):
        return {name: None for name in TOKEN_FIELDS}
    if kind == "dsh":
        output = raw.get("outputTokens")
        if number(output) is None and number(raw.get("totalTokens")) is not None and number(raw.get("inputTokens")) is not None:
            output = max(0, number(raw["totalTokens"]) - number(raw["inputTokens"]) - (number(raw.get("cacheReadTokens")) or 0) - (number(raw.get("cacheWriteTokens")) or 0))
        raw = {"input": raw.get("inputTokens"), "output": raw.get("outputTokens"),
            "cacheRead": raw.get("cacheReadTokens"), "cacheWrite": raw.get("cacheWriteTokens"), "totalTokens": raw.get("totalTokens")}
        raw["output"] = output
        kind = "pi"
    if kind in {"pi", "opencode"}:
        cache = raw.get("cache") if isinstance(raw.get("cache"), dict) else {}
        inp, out = number(raw.get("input")), number(raw.get("output"))
        read = number(raw.get("cacheRead") if kind == "pi" else cache.get("read"))
        write = number(raw.get("cacheWrite") if kind == "pi" else cache.get("write"))
        total = number(raw.get("totalTokens" if kind == "pi" else "total"))
        inp = inp + (read or 0) + (write or 0) if inp is not None else None
    elif kind == "anthropic":
        inp, out = number(raw.get("input_tokens")), number(raw.get("output_tokens"))
        read, write = number(raw.get("cache_read_input_tokens")), number(raw.get("cache_creation_input_tokens"))
        inp = inp + (read or 0) + (write or 0) if inp is not None else None
        total = number(raw.get("total_tokens"))
    else:
        inp = number(raw.get("input_tokens", raw.get("prompt_tokens")))
        out = number(raw.get("output_tokens", raw.get("completion_tokens")))
        details = raw.get("input_tokens_details", raw.get("prompt_tokens_details", {}))
        details = details if isinstance(details, dict) else {}
        read = number(raw.get("cached_input_tokens", details.get("cached_tokens")))
        write = number(raw.get("cache_creation_tokens"))
        total = number(raw.get("total_tokens"))
    counted = (inp or 0) + (out or 0)
    if inp is not None:
        read = min(read, inp) if read is not None else None
        write = min(write, inp - (read or 0)) if write is not None else None
    if total is None and inp is not None and out is not None:
        total = counted
    elif total is not None:
        total = max(total, counted)
    return dict(input_tokens=inp, output_tokens=out, cache_read_tokens=read, cache_write_tokens=write,
        other_tokens=max(0, total - counted) if total is not None else None, total_tokens=total)


def usage_event(event_id, timestamp_ms, model, raw, kind="openai", *, failed=False):
    values = normalize_usage(raw, kind)
    if not any((value or 0) > 0 for value in values.values()):
        return None
    name = model.strip() if isinstance(model, str) else ""
    return dict(event_id=str(event_id), timestamp_ms=timestamp_ms or None, model=name or "未注明模型",
        failed=bool(failed), **values)


class UsageCollector:
    """Collapse updates of one response and repeated Codex cumulative notifications."""
    def __init__(self):
        self.events = {}
        self.previous = None

    def add(self, event_id, timestamp_ms, model, raw, kind="openai", **kwargs):
        event = usage_event(event_id, timestamp_ms, model, raw, kind, **kwargs)
        if event:
            self.events[event["event_id"]] = event

    def codex(self, event_id, timestamp_ms, model, info):
        totals, last = info.get("total_token_usage"), info.get("last_token_usage")
        if isinstance(totals, dict) and totals == self.previous:
            return
        if not isinstance(last, dict) and isinstance(totals, dict):
            last = {key: max(0, (number(value) or 0) - (number((self.previous or {}).get(key)) or 0))
                for key, value in totals.items()}
        if isinstance(totals, dict):
            self.previous = dict(totals)
        self.add(event_id, timestamp_ms, model, last)

    def clear(self):
        self.events.clear()
        self.previous = None
