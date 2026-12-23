"""Sample only this benchmark process's working set, without extra dependencies."""
from __future__ import annotations

import ctypes
import os
import threading


def working_set_reader():
    if os.name != "nt":
        return None, "not_measured_on_this_platform"
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    handle = kernel.GetCurrentProcess()
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    def read():
        value = Counters()
        value.cb = ctypes.sizeof(value)
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(value), value.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return value.WorkingSetSize
    return read, "windows_working_set_sampled_20ms_includes_interpreter_and_instrumentation"


class MemoryObserver:
    def __init__(self):
        self.read, self.basis = working_set_reader()
        self.before = self.peak = self.read() if self.read else None
        self.stop_event = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.sample, daemon=True)

    def sample(self):
        while not self.stop_event.wait(0.02):
            try:
                if self.read:
                    self.peak = max(self.peak, self.read())
            except Exception as error:
                self.error = error
                break

    def start(self):
        self.thread.start()

    def finish(self):
        self.stop_event.set()
        self.thread.join()
        if self.error:
            raise self.error
        if self.read:
            self.peak = max(self.peak, self.read())
        return {"rss_before_bytes": self.before, "peak_rss_bytes": self.peak,
            "rss_growth_bytes": self.peak - self.before if self.read else None, "rss_basis": self.basis}
