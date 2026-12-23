from __future__ import annotations

import threading


class GenerationHeartbeat:
    """Keep one running job alive while its business thread is reading or waiting."""
    def __init__(self, pulse, ttl_ms):
        self.pulse = pulse
        self.interval = min(5.0, ttl_ms / 4000)
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, name="didwhat-heartbeat", daemon=True)

    def _run(self):
        while not self.stop.wait(self.interval):
            try:
                self.pulse()
            except Exception as exc:
                self.error = exc
                return

    def check(self):
        if self.error is not None:
            raise self.error

    def __enter__(self):
        self.pulse()
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=5)
