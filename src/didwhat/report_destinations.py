"""Stage-specific outbound destinations and preview-bound retry approval."""
from __future__ import annotations

from didwhat.report_models import ReportError, resolve_slot_settings


def task_slots(kind):
    return ("writing",) if kind == "rewrite" else ("extraction",) if kind == "preprocess" else ("extraction", "writing")


def destinations(settings, kind):
    return {slot: {k: resolve_slot_settings(settings, slot)[k] for k in ("protocol", "base_url")}
        for slot in task_slots(kind)}


def check_destination(settings, current, slot):
    previous = resolve_slot_settings(settings, slot)
    latest = resolve_slot_settings(current, slot)
    if any(previous[k] != latest[k] for k in ("protocol", "base_url")):
        raise ReportError("destination_changed", "发送去向已变化；重新预览并确认后才能继续。", 409)


def require_destination_approval(previous, current, approved, expected):
    if previous == current:
        return
    matched = isinstance(expected, dict) and all(isinstance(expected.get(slot), dict)
        and all(expected[slot].get(k) == value[k] for k in ("protocol", "base_url"))
        for slot, value in current.items())
    if not approved or not matched:
        error = ReportError("destination_confirmation_required", "发送去向已变化；先预览，再明确批准预览中的新去向。", 409)
        error.destinations = current
        raise error
