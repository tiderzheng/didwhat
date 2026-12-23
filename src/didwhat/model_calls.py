"""Shared send permission, call reservations and provider usage accounting."""
from __future__ import annotations

import threading
import time

from didwhat.report_models import ReportError, json_text
from didwhat.usage_metrics import normalize_usage


class ModelCallGuard:
    def __init__(self, settings, current_settings, check=lambda: None):
        self.settings = settings
        self.current_settings = current_settings
        self.progress = check
        self.calls = 0
        self._lock = threading.Lock()
        self.reserve = None
        self.on_send = None

    def _allowed_settings(self):
        current = self.current_settings()
        if not current["allow_outbound"]:
            raise ReportError("outbound_disabled", "Evidence transmission was disabled; no further model request is allowed.", 403)
        return current

    def check(self):
        self.progress()
        return self._allowed_settings()

    def before_send(self, number, size, slot, *, current=None):
        current = self.check() if current is None else current
        if not current["allow_outbound"]:
            raise ReportError("outbound_disabled", "发送许可已关闭，本次未发送。", 403)
        if number > min(self.settings["max_calls"], current["max_calls"]):
            raise ReportError("call_budget", "发送前预算已降低，本次未发送。", 409)
        if size > min(self.settings["input_chars"], current["input_chars"]):
            raise ReportError("input_budget", "发送前输入上限已降低，本次未发送。", 409)
        from didwhat.report_destinations import check_destination
        check_destination(self.settings, current, slot)

    def begin(self, data, *, system="", slot=None):
        # The caller publishes progress after reserving the call; the provider's check
        # handles cancellation/ownership again at send time. Do not write progress twice.
        self.progress()
        current = self._allowed_settings()
        if slot is not None:
            from didwhat.report_destinations import check_destination
            check_destination(self.settings, current, slot)
        with self._lock:
            if self.calls >= min(self.settings["max_calls"], current["max_calls"]):
                raise ReportError("call_budget", "Generation reached its configured API-call budget; narrow the selection or increase max_calls.")
            size = len(json_text(data)) + len(system)
            if size > min(self.settings["input_chars"], current["input_chars"]):
                raise ReportError("input_budget", "The complete planning/input packet exceeds input_chars; select fewer items or increase the input budget.")
            if self.reserve:
                self.reserve(self.calls + 1, data, size)
            self.calls += 1
            return self.calls


def record_call_usage(recorder, *, result, failure, model, protocol, started_ms, started, finished=None, **context):
    if recorder is None:
        return
    response = result or getattr(failure, "provider_response", {})
    recorder(dict(timestamp_ms=started_ms, model=model, actual_model=response.get("model"),
        failed=int(failure is not None), error_code=getattr(failure, "code", type(failure).__name__ if failure else None),
        duration_ms=round(((finished or time.monotonic()) - started) * 1000), origin="call",
        **context, **normalize_usage(response.get("usage"), protocol)))
