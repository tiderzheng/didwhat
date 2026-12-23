from __future__ import annotations

import json
from datetime import datetime

import httpx

from didwhat.config import DidWhatConfig
from didwhat.llm_provider import LLMProvider
from didwhat.models import NormalizedMessage, NormalizedSession
from didwhat.service import DidWhatService


def ms(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def put(service, native, messages, name="Core", key="core"):
    times = [m.timestamp_ms for m in messages if m.timestamp_ms]
    value = NormalizedSession("codex", "default", native, min(times), max(times),
        title=native, messages=messages, raw_ref=f"synthetic/{native}.jsonl")
    uid, _ = service.store.upsert_session(value, key, name, None)
    return uid, value


class Supplier:
    def __init__(self):
        self.calls = []
        self.bad_citation = False
        self.undated_only = False
        self.on_request = None
        self.transport = httpx.MockTransport(self.handle)

    def provider(self, settings):
        return LLMProvider(settings, self.transport)

    def handle(self, request):
        body = json.loads(request.read())
        data = json.loads(body["messages"][-1]["content"])
        self.calls.append(data)
        if self.on_request:
            self.on_request()
        if "evidence" in data:
            events = [e for e in data["evidence"] if e["role"] in ("assistant", "tool") and not e["is_error"] and
                (e["scope"] == "undated_context" if self.undated_only else e["scope"] == "period")]
            result = {"facts": [{"title": "交付", "work": e["content"][:80] or "Evidence", "result": "", "difficulty": "", "modules": [], "status": "completed",
                "evidence": [{"evidence_id": "UNKNOWN" if self.bad_citation else e["evidence_id"]}]}
                for e in events[:8] if e["content"]]}
        elif "facts" in data:
            statuses = {f["status"] for f in data["facts"]}
            status = next((s for s in ("blocked", "in_progress", "planned", "user_reported", "reviewed", "completed") if s in statuses), "reviewed")
            result = {"priority": 90 if data["project_name"] == "Core" else 70,
                "items": [{"text": "归并交付：" + "；".join(f["work"][:50] for f in data["facts"][:5]),
                    "status": status,
                    "fact_ids": list(dict.fromkeys(i for f in data["facts"] for i in f["fact_ids"]))}]}
        else:
            result = {"ok": True}
        text = json.dumps(result, ensure_ascii=False)
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json={"id": "fixture-response", "model": body["model"], "stop_reason": "end_turn",
                "content": [{"type": "text", "text": text}], "usage": {"input_tokens": 5, "output_tokens": 10}})
        return httpx.Response(200, json={"id": "fixture-response", "model": body["model"], "choices": [{"finish_reason": "stop", "message": {"content": text}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 10}})


def seeded(tmp_path, monkeypatch, two_projects=False):
    monkeypatch.setenv("DIDWHAT_TEST_KEY", "test-only-token")
    service = DidWhatService(DidWhatConfig(data_dir=tmp_path, db_path=tmp_path / "index.db"))
    service.configure_reports({"allow_outbound": True, "base_url": "https://supplier.invalid/v1", "api_key_env": "DIDWHAT_TEST_KEY",
        "extraction_model": "extract", "writing_model": "write"})
    supplier = Supplier()
    service.reports.provider_factory = supplier.provider
    day1, day2 = ms("2026-12-08T10:00:00Z"), ms("2026-12-09T10:00:00Z")
    uid, value = put(service, "cross-day", [NormalizedMessage(1, "user", "Fix parser", day1),
        NormalizedMessage(2, "assistant", "Day one parser delivered and tests passed", day1 + 1),
        NormalizedMessage(3, "assistant", "Day two deployment delivered", day2)])
    if two_projects:
        put(service, "edge", [NormalizedMessage(1, "assistant", "Edge validation delivered", day1)], "Edge", "edge")
    excluded, _ = put(service, "excluded", [NormalizedMessage(1, "assistant", "EXCLUDED delivery", day1)])
    service.set_session_included(excluded, False)
    return service, supplier, uid, value
