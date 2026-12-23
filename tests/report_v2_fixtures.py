"""Synthetic V2 datasets and read accounting. Never discover local harnesses."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import date, timedelta

from didwhat.config import DidWhatConfig
from didwhat.models import NormalizedMessage
from didwhat.service import DidWhatService
from report_fixtures import Supplier, ms, put


class CompleteSupplier(Supplier):
    """Keep every supplied fact; configurable offline latency and project faults."""
    def __init__(self, delay=0):
        super().__init__()
        self.delay = delay
        self.fail_projects = set()
        self.active = self.peak_active = 0
        self.lock = threading.Lock()
        self.timeline = []

    def handle(self, request):
        import httpx
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        with self.lock:
            self.calls.append(data)
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
            self.timeline.append((time.perf_counter(), "extract" if "evidence" in data else "write", data["project_name"]))
        try:
            if self.on_request:
                self.on_request()
            if self.delay:
                time.sleep(self.delay)
            if data["project_name"] in self.fail_projects and "facts" in data:
                return httpx.Response(503, headers={"retry-after": "0"}, json={"error": {"message": "Synthetic unavailable project"}})
            if "evidence" in data:
                result = {"facts": [{"title": "工作", "work": e["content"][:1000], "result": "", "difficulty": "", "modules": [],
                    "status": "blocked" if "ROLLBACK" in e["content"] else "completed", "evidence": [{"evidence_id": e["evidence_id"]}]}
                    for e in data["evidence"] if e["role"] in ("assistant", "tool") and not e["is_error"] and e["scope"] == "period" and e["content"]]}
            else:
                groups = []
                for status in dict.fromkeys(f["status"] for f in data["facts"]):
                    same = [f for f in data["facts"] if f["status"] == status]
                    groups.extend(same[i:i + 6] for i in range(0, len(same), 6))
                result = {"priority": 80, "items": [{"text": "；".join(f["work"] for f in group), "status": group[0]["status"],
                    "fact_ids": list(dict.fromkeys(i for f in group for i in f["fact_ids"]))} for group in groups]}
            return httpx.Response(200, json={"id": "offline-v2", "model": body["model"], "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(result, ensure_ascii=False)}}], "usage": {"prompt_tokens": 5, "completion_tokens": 10}})
        finally:
            with self.lock:
                self.active -= 1


def configured(path, *, supplier=None, max_calls=2000, concurrency=1):
    service = DidWhatService(DidWhatConfig(data_dir=path, db_path=path / "index.db"))
    service.configure_reports({"allow_outbound": True, "base_url": "https://supplier.invalid/v1", "api_key_env": "DIDWHAT_TEST_KEY",
        "extraction_model": "extract", "writing_model": "write", "max_calls": max_calls, "concurrency": concurrency})
    supplier = supplier or CompleteSupplier()
    service.reports.provider_factory = supplier.provider
    return service, supplier


def dataset(path, projects=4, days=7, *, supplier=None, max_calls=2000, concurrency=1, annual=False):
    service, supplier = configured(path, supplier=supplier, max_calls=max_calls, concurrency=concurrency)
    values = []
    for p in range(projects):
        if annual:
            dates = [date(2024, 1, 1) + timedelta(days=i * 9) for i in range(days)]
        else:
            dates = [date(2026, 12, 4)] if days == 1 else [date(2026, 12, 1) + timedelta(days=i) for i in range(days)]
        messages = [NormalizedMessage(i + 1, "assistant", f"P{p} day {d.isoformat()} verified delivery", ms(d.isoformat() + "T10:00:00Z")) for i, d in enumerate(dates)]
        uid, value = put(service, f"v2-project-{p}", messages, f"P{p}", f"v2-p{p}")
        values.append((uid, value))
    return service, supplier, values


class ReadObserver:
    """Count returned source TEXT rows/UTF-8 bytes, not just SQL statement names."""
    def __init__(self, store):
        self.store = store
        self.original = store.connect
        self.lock = threading.Lock()
        self.stats = {"selects": 0, "source_body_stat_queries": 0, "body_rows": 0, "body_bytes": 0, "body_queries": 0}

    def connect(self):
        return ObservedConnection(self.original(), self)

    def install(self):
        self.store.connect = self.connect
        return self

    def record_sql(self, sql):
        normalized = " ".join(sql.lower().split())
        body = "source_messages" in normalized and (re.search(r"\bcontent\b", normalized) or "select m.*" in normalized or "select *" in normalized) and normalized.startswith(("select", "with"))
        with self.lock:
            self.stats["selects"] += int(normalized.startswith(("select", "with")))
            self.stats["source_body_stat_queries"] += int("sum(unicode_length(content))" in normalized)
            self.stats["body_queries"] += int(body)
        return body

    def record_row(self, row, description, body):
        if row is None or not body or not description:
            return
        texts = [row[i] for i, column in enumerate(description) if column[0] == "content" and isinstance(row[i], str)]
        if texts:
            with self.lock:
                self.stats["body_rows"] += 1
                self.stats["body_bytes"] += sum(len(t.encode("utf-8")) for t in texts)


class ObservedConnection:
    def __init__(self, conn, observer):
        self.conn, self.observer = conn, observer

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def __enter__(self):
        self.conn.__enter__()
        return self

    def __exit__(self, *args):
        return self.conn.__exit__(*args)

    def execute(self, sql, params=()):
        body = self.observer.record_sql(sql)
        return ObservedCursor(self.conn.execute(sql, params), self.observer, body)


class ObservedCursor:
    def __init__(self, cursor, observer, body):
        self.cursor, self.observer, self.body = cursor, observer, body

    def __getattr__(self, name):
        return getattr(self.cursor, name)

    def _row(self, row):
        self.observer.record_row(row, self.cursor.description, self.body)
        return row

    def fetchone(self):
        return self._row(self.cursor.fetchone())

    def fetchall(self):
        return [self._row(row) for row in self.cursor.fetchall()]

    def fetchmany(self, *args):
        return [self._row(row) for row in self.cursor.fetchmany(*args)]

    def __iter__(self):
        return self

    def __next__(self):
        return self._row(next(self.cursor))
