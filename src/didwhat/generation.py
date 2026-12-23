from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import random
import threading
import time
from datetime import date, timedelta

from didwhat.llm_provider import LLMProvider
from didwhat.report_credentials import resolve_api_key
from didwhat.report_json import collect_schema_errors, normalize_extraction_data, normalize_writer_data
from didwhat.report_models import ReportError, json_text, resolve_slot_settings
from didwhat.report_prompts import (
    EXTRACTION_PROMPT,
    EXTRACTION_VERSION,
    FACT_SCHEMA,
    JSON_CORRECTION_PROMPT,
    VALIDATION_CORRECTION_PROMPT,
    WRITER_SCHEMA,
    WRITING_PROMPT,
    WRITING_VERSION,
)
from didwhat.report_simplify import render_report_by_date
from didwhat.reporting import count_evidence, evidence_issues, evidence_page, period_bounds
from didwhat.report_text import source_excerpt, terminal_text
from didwhat.report_packets import iter_packets
from didwhat.report_input import capture_input, identity_manifest, project_filters
from didwhat.model_calls import ModelCallGuard, record_call_usage
from didwhat.report_destinations import check_destination


STATUS_LABELS = {"blocked": "【阻塞】", "planned": "【计划】", "in_progress": "【进行中】"}
VALIDATION_RETRY_CODES = {
    "model_schema",
    "invalid_citation",
    "undated_fact",
    "unsupported_completion",
    "invalid_fact_reference",
    "unsupported_report_completion",
    "unaccounted_facts",
    "simplify_validation",
}
TRANSIENT_RETRY_CODES = {"provider_connection", "provider_timeout", "provider_temporary"}
MAX_TRANSIENT_RETRIES = 2




def chinese_number(value):
    digits = "零一二三四五六七八九"
    if value < 10:
        return digits[value]
    if value < 20:
        return "十" + (digits[value % 10] if value % 10 else "")
    if value < 100:
        return digits[value // 10] + "十" + (digits[value % 10] if value % 10 else "")
    return str(value)


def render_report(report, group_by="project"):
    if group_by not in {"project", "date"}:
        raise ValueError("group_by must be 'project' or 'date'")
    if group_by == "date":
        return render_report_by_date(report)
    period = report["date_from"] if report["date_from"] == report["date_to"] else report["date_from"] + " ～ " + report["date_to"]
    from didwhat.report_dates import REPORT_LABELS
    title = REPORT_LABELS[report["report_type"]]
    parts = [f"# {title} · {period}"]
    for index, project in enumerate(report["projects"], 1):
        parts += [f"## {chinese_number(index)}、{project['project_name']}", project["content_md"]]
    return "\n\n".join(parts) + "\n"


def validate_model(data, schema, stage):
    errors = collect_schema_errors(data, schema)
    if not errors:
        return
    first = errors[0]
    suffix = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
    error = ReportError("model_schema", f"Invalid {stage} field {first['path']}: {first['message']}{suffix}", 502)
    error.validation_errors = errors
    raise error


def _backoff_seconds(attempt: int, retry_after: float | None) -> float:
    if retry_after is not None:
        return min(30.0, max(0.0, float(retry_after)))
    base = min(1.0 * (2 ** max(0, attempt - 1)), 16.0)
    jitter = 1.0 - 0.25 * random.random()
    return max(0.0, base * jitter)


def _validation_feedback_lines(exc: ReportError) -> str:
    errors = getattr(exc, "validation_errors", None)
    lines = []
    if isinstance(errors, list) and errors:
        for item in errors[:12]:
            if isinstance(item, dict):
                lines.append(f"- {item.get('path', 'response')}: {item.get('message', '')}")
            else:
                lines.append(f"- {item}")
    else:
        lines.append(f"- {exc}")
    hint = getattr(exc, "repair_hint", None)
    if hint:
        lines.append(f"- 修正提示：{hint}")
    return "\n".join(lines)


def _redacted_data_excerpt(data, secret: str) -> tuple[str, bool]:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    redacted = raw.replace(secret, "[credential redacted]") if secret else raw
    return redacted[:4096], redacted != raw


def snapshot_facts(snapshot):
    """Confirmation preserves an item's status; edited Markdown remains a user statement."""
    prefix = f"snapshot:{snapshot['snapshot_id']}:{snapshot['revision']}"
    from didwhat.report_decisions import human_edited, snapshot_source_positions
    reference = {"kind": "snapshot", "snapshot_id": snapshot["snapshot_id"], "snapshot_revision": snapshot["revision"],
        "date": snapshot["date_from"], "timezone": snapshot["timezone"], "source_uids": snapshot["source_uids"]}
    if human_edited(snapshot):
        reference["covered_source_positions"] = snapshot_source_positions(snapshot)
        # Free-form Markdown can remove or replace items. The confirmed edit, not the
        # superseded machine text, is the reporting material; original items stay in history.
        return [{"fact_id": prefix + ":edit", "title": snapshot["date_from"] + " 已确认手动改稿",
            "work": snapshot["content_md"], "result": "", "difficulty": "", "modules": [], "status": "user_reported",
            "references": [dict(reference, quote=snapshot["content_md"])]}]
    return [{"fact_id": f"{prefix}:item:{index}", "title": snapshot["date_from"] + " 已确认事项",
        "work": item["text"].removeprefix(STATUS_LABELS.get(item["status"], "")), "result": "", "difficulty": "", "modules": [], "status": item["status"],
        "references": [dict(reference, quote=item["text"], snapshot_item=index)]}
        for index, item in enumerate(snapshot["items"])]


class GenerationPipeline:
    include_evidence_versions = False  # Keep the legacy extraction-cache packet contract.

    def __init__(self, service, repository, settings, progress, provider_factory=LLMProvider, usage_recorder=None):
        self.service, self.repo, self.settings, self.progress = service, repository, settings, progress
        self.data_dir = getattr(getattr(service, "config", None), "data_dir", None)
        self.extraction_settings = resolve_slot_settings(settings, "extraction")
        self.writing_settings = resolve_slot_settings(settings, "writing")
        self.extraction_provider = self._make_provider(provider_factory, self.extraction_settings)
        same_transport = all(
            self.extraction_settings.get(k) == self.writing_settings.get(k)
            for k in ("protocol", "base_url", "api_key_env", "credential_source", "dsh_home", "openai_token_parameter", "anthropic_version")
        )
        self.writing_provider = self.extraction_provider if same_transport else self._make_provider(provider_factory, self.writing_settings)
        self.provider = self.extraction_provider
        self._lock = threading.RLock()
        self.stats = {"calls": 0, "cache_hits": 0, "snapshot_hits": 0, "context_only_packets": 0,
            "provider_retries": 0, "json_retries": 0, "validation_retries": 0, "packet_splits": 0, "output_budget_hits": 0}
        self.responses = []
        self.usage_recorder = usage_recorder
        self.state = {"stage": "prepare", "project_name": "", "session_current": 0, "session_total": 0}
        self.call_guard = ModelCallGuard(settings, service.reports.settings, lambda: self.update())

    def _make_provider(self, factory, slot_settings):
        provider = factory(slot_settings)
        if hasattr(provider, "data_dir") and getattr(provider, "data_dir", None) is None:
            provider.data_dir = self.data_dir
        return provider

    def update(self, **changes):
        with self._lock:
            self.state.update(changes)
            snapshot = dict(self.state, **self.stats)
            self.progress(snapshot)

    def _safe_secret(self, slot_settings=None) -> str:
        try:
            return resolve_api_key(slot_settings or self.settings, data_dir=self.data_dir)
        except Exception:
            return ""

    def call(self, model, prompt, data, *, packet_key=None, validator=None, slot="extraction"):
        slot_settings = self.writing_settings if slot == "writing" else self.extraction_settings
        active_provider = self.writing_provider if slot == "writing" else self.extraction_provider
        transient_retries = 0
        json_retried = False
        validation_retried = False
        current_prompt = prompt
        # Bounded retries: up to MAX_TRANSIENT_RETRIES transient retries (exponential backoff),
        # one JSON-format correction, and one schema/semantic validation correction.
        # None of these ever expand the job's configured max_calls budget.
        max_attempts = 1 + MAX_TRANSIENT_RETRIES + 1 + (1 if validator is not None else 0)
        def check_send():
            current = self.call_guard.check()
            check_destination(self.settings, current, slot)
        for _ in range(max_attempts):
            call_number = self.call_guard.begin(data, system=current_prompt, slot=slot)
            with self._lock:
                self.stats["calls"] = self.call_guard.calls
                stage = "write" if slot == "writing" else "extract"
                project_id = data.get("project_id", self.state.get("project_id"))
            self.update()
            started_ms = int(time.time() * 1000)
            started = time.monotonic()
            result, failure = None, None
            finished = None
            try:
                kwargs = {"check": check_send}
                if getattr(active_provider, "supports_send_receipts", False):
                    kwargs["on_send"] = (lambda: self.call_guard.on_send(call_number)) if self.call_guard.on_send else (
                        lambda: self.call_guard.before_send(call_number, len(json_text(data)) + len(current_prompt), slot))
                result = active_provider.complete(model, current_prompt, data, **kwargs)
            except ReportError as exc:
                failure = exc
                finished = time.monotonic()
                diagnostic = getattr(exc, "json_diagnostic", None)
                if diagnostic is not None:
                    self.update(json_failure=dict(diagnostic, error_code=exc.code, call=call_number,
                        requested_model=model, stage=stage, project_name=data.get("project_name", ""),
                        date=data.get("date"), session_title=data.get("session_title"), packet_key=packet_key,
                        correction_attempt=json_retried))
                with self._lock:
                    budget_exhausted = self.stats["calls"] >= self.settings["max_calls"]
                if budget_exhausted:
                    raise
                if exc.code == "model_invalid_json" and not json_retried:
                    json_retried = True
                    current_prompt = prompt + "\n\n" + JSON_CORRECTION_PROMPT
                    if diagnostic is not None:
                        location = {key: diagnostic[key] for key in ("position", "line", "column")}
                        current_prompt += "\n上一轮解析位置：" + json_text(location)
                    with self._lock:
                        self.stats["json_retries"] += 1
                    self.update()
                    continue
                if transient_retries >= MAX_TRANSIENT_RETRIES or exc.code not in TRANSIENT_RETRY_CODES:
                    raise
                transient_retries += 1
                self.update(provider_retry_reason=exc.code, provider_http_status=getattr(exc, "http_status", None))
                delay = _backoff_seconds(transient_retries, getattr(exc, "retry_after", None))
                until = time.monotonic() + delay
                while (remaining := until - time.monotonic()) > 0:
                    self.update()
                    time.sleep(min(0.5, remaining))
                with self._lock:
                    self.stats["provider_retries"] += 1
                continue
            except BaseException as exc:
                failure = exc
                finished = time.monotonic()
                raise
            finally:
                record_call_usage(self.usage_recorder, result=result, failure=failure, model=model,
                    protocol=slot_settings["protocol"], started_ms=started_ms, started=started, finished=finished,
                    stage=stage, project_id=project_id, project_name=data.get("project_name", ""))
            with self._lock:
                self.stats["output_budget_hits"] += int(result.get("stop_reason") in {"length", "max_tokens"})
                self.responses.append({"requested_model": model, "model": result["model"], "usage": result["usage"],
                    "response_id": result["response_id"], "stop_reason": result.get("stop_reason")})
            if validator is None:
                return result["data"]
            try:
                return validator(result["data"])
            except ReportError as exc:
                if exc.code not in VALIDATION_RETRY_CODES:
                    raise
                excerpt, was_redacted = _redacted_data_excerpt(result["data"], self._safe_secret(slot_settings))
                self.update(validation_failure={
                    "error_code": exc.code,
                    "message": str(exc),
                    "errors": getattr(exc, "validation_errors", None) or [{"path": "response", "validator": exc.code, "message": str(exc)}],
                    "call": call_number,
                    "requested_model": model,
                    "stage": stage,
                    "project_name": data.get("project_name", ""),
                    "date": data.get("date"),
                    "session_title": data.get("session_title"),
                    "packet_key": packet_key,
                    "correction_attempt": validation_retried,
                    "response_excerpt": excerpt,
                    "redacted": was_redacted,
                })
                with self._lock:
                    budget_exhausted = self.stats["calls"] >= self.settings["max_calls"]
                if budget_exhausted or validation_retried:
                    raise
                validation_retried = True
                current_prompt = (
                    prompt
                    + "\n\n"
                    + VALIDATION_CORRECTION_PROMPT
                    + f"\n上一轮校验错误（{exc.code}）：\n"
                    + _validation_feedback_lines(exc)
                )
                with self._lock:
                    self.stats["validation_retries"] += 1
                self.update()
                continue

    def packets(self, rows, base, field):
        return list(iter_packets(rows, base, field, self.settings["input_chars"] - len(WRITING_PROMPT) - 600))

    def day_sessions(self, project, day, request, manifest):
        first, after, _, _ = period_bounds(day, day, request["timezone"])
        revisions = {r[0]: r for p in manifest["projects"] for r in p["inputs"]}
        sessions = []
        with self.service.store.connection() as conn:
            for session in project["sessions"]:
                row = conn.execute("SELECT included_in_report,evidence_revision,project_id,started_at_ms,ended_at_ms FROM sessions WHERE uid=?", (session["uid"],)).fetchone()
                if not row or not row[0] or [session["uid"], row[1], row[2]] != revisions[session["uid"]]:
                    raise ReportError("stale_input", "Session evidence changed during generation; regenerate.", 409)
                if request["timezone"] == "local":
                    active = conn.execute("SELECT 1 FROM session_dates WHERE session_uid=? AND local_date=?", (session["uid"], day)).fetchone()
                else:
                    active = first <= row[3] < after or first <= row[4] < after
                dated = conn.execute("""SELECT 1 FROM source_messages m JOIN session_provenance p ON p.source_id=m.source_id
                    WHERE p.session_uid=? AND m.timestamp_ms>=? AND m.timestamp_ms<? LIMIT 1""", (session["uid"], first, after)).fetchone()
                if active or dated:
                    session["expected_revision"] = revisions[session["uid"]]
                    sessions.append(session)
        return sessions

    @staticmethod
    def day_manifest(manifest, project, day, sessions):
        uid_set = {s["uid"] for s in sessions}
        source = next(p for p in manifest["projects"] if p["project_id"] == project["project_id"])
        value = dict(manifest, date_from=day, date_to=day)
        # Snapshot freshness is based on identities/revisions, not reporting style or other projects.
        value["projects"] = [{"project_id": project["project_id"], "project_name": project["project_name"],
            "inputs": [r for r in source["inputs"] if r[0] in uid_set]}]
        return value

    def facts_from_packet(self, packet, key, sources):
        handles, model_events = {}, []
        for index, event in enumerate(packet["evidence"], 1):
            handle = f"E{index}"
            plain, offsets = terminal_text(event["content"])
            handles[handle] = (event, plain, offsets)
            model_events.append({name: event[name] for name in ("seq", "role", "timestamp_ms", "scope", "is_error", "tool_name", "event", "can_support_completion")}
                | {"evidence_id": handle, "content": plain, "source": sources[event["source_id"]]["tool"]})
        completion_handles = [
            handle for handle, (ev, _, _) in handles.items()
            if ev["scope"] == "period" and ev["role"] in ("assistant", "tool") and not ev["is_error"] and ev["event"] != "tool_call"
        ]
        valid_range = f"E1..E{len(handles)}" if handles else "无"

        def validate_and_build(raw_data):
            data = normalize_extraction_data(raw_data)
            validate_model(data, FACT_SCHEMA, "extraction")
            facts = []
            for index, item in enumerate(data["facts"]):
                references, cited = [], []
                for citation in item["evidence"]:
                    matched = handles.get(citation["evidence_id"])
                    if not matched:
                        err = ReportError("invalid_citation", "Model cited an evidence ID outside its supplied packet.", 502)
                        err.repair_hint = f"facts.{index} 引用了无效 evidence_id（{citation['evidence_id']}），合法范围为 {valid_range}。"
                        raise err
                    event, plain, offsets = matched
                    excerpt = source_excerpt(event, item)
                    if not excerpt:
                        err = ReportError("invalid_citation", "Model cited an empty source message.", 502)
                        err.repair_hint = f"facts.{index} 引用的 {citation['evidence_id']} 为空消息，请改为引用包含有效文本的 evidence_id。"
                        raise err
                    quote, raw_quote, quote_offset = excerpt
                    cited.append(event)
                    references.append({"kind": "session", "evidence_id": event["evidence_id"], "uid": event["uid"],
                        "source_id": event["source_id"], "seq": event["seq"], "quote": quote,
                        "timestamp_ms": event["timestamp_ms"], "scope": event["scope"], "content_offset": event["content_offset"],
                        "quote_offset": quote_offset, "raw_quote": raw_quote, "quote_origin": "source_excerpt",
                        "normalization": "terminal_ansi" if raw_quote != quote else None,
                        "raw_ref": sources[event["source_id"]].get("raw_ref"), "content_version": event.get("content_version")})
                if not any(e["scope"] == "period" for e in cited):
                    err = ReportError("undated_fact", "Model tried to attribute undated-only context to the reporting period.", 502)
                    err.repair_hint = f"facts.{index} 仅引用了无日期上下文，请至少引用一条 scope=period 的证据或删除该条。"
                    raise err
                if item["status"] == "completed" and not any(e["scope"] == "period" and e["role"] in ("assistant", "tool") and not e["is_error"] and e["event"] != "tool_call" for e in cited):
                    err = ReportError("unsupported_completion", "A completion claim has no dated conclusion or successful tool-result evidence.", 502)
                    if completion_handles:
                        sample = ", ".join(completion_handles[:12])
                        err.repair_hint = f"facts.{index} 标为 completed 但未引用可证明完成的证据（can_support_completion=true，如 {sample}）；请补充有效完成证据或将 status 改为 in_progress/blocked/planned。"
                    else:
                        err.repair_hint = f"facts.{index} 标为 completed，但本片段没有任何 can_support_completion=true 的证据；请将 status 改为 in_progress、blocked 或 planned。"
                    raise err
                fact = {field_name: value for field_name, value in item.items() if field_name != "evidence"}
                fact.update(fact_id=f"f:{key[:20]}:{index}", references=references)
                facts.append(fact)
            return facts

        return self.call(
            self.settings["extraction_model"],
            EXTRACTION_PROMPT,
            dict(packet, evidence=model_events),
            packet_key=key,
            validator=validate_and_build,
        )

    def evidence_rows(self, project, session, day, request):
        first, after, _, _ = period_bounds(day, day, request["timezone"])
        sources = {s["source_id"]: s for s in session["sources"]}
        registry = [{"uid": session["uid"], "project_id": project["project_id"], "source_id": s["source_id"], "countable": s["countable"]} for s in sources.values()]
        with self.service.store.connection() as conn:
            total = count_evidence(conn, registry, first, after, dated_only=True)
        offset = char_offset = 0
        while total:
            self.update(stage="extract", project_name=project["project_name"])
            with self.service.store.connection() as conn:
                current = conn.execute("SELECT evidence_revision,project_id,included_in_report FROM sessions WHERE uid=?", (session["uid"],)).fetchone()
                if not current or not current[2] or [session["uid"], current[0], current[1]] != session["expected_revision"]:
                    raise ReportError("stale_input", "Session changed between evidence pages; regenerate.", 409)
                page = evidence_page(conn, registry, first, after, total, self.settings["input_chars"], offset, char_offset, dated_only=True)
            yield from ({key: event[key] for key in ("evidence_id", "uid", "source_id", "seq", "role", "timestamp_ms", "scope", "content", "content_offset", "is_error", "tool_name")}
                | ({"content_version": event["content_version"]} if self.include_evidence_versions else {})
                | {"event": event["meta"].get("event", ""), "continues": event.get("continues", False),
                    "can_support_completion": event["scope"] == "period" and event["role"] in ("assistant", "tool") and
                        not event["is_error"] and event["meta"].get("event") != "tool_call"} for event in page["messages"])
            if not page["has_more"]:
                break
            offset, char_offset = page["next_offset"], page["next_char_offset"]

    def _extract_packet(self, packet, base, sources, fingerprint):
        key = hashlib.sha256(json_text({"input": packet, "source_refs": sources, "provider": fingerprint, "prompt": EXTRACTION_VERSION}).encode("utf-8")).hexdigest()
        # Refinements are cached as a unit only after all required spans validate.
        refinement = "required_spans_v2" in fingerprint
        cached = None if refinement else self.repo.cached(key)
        if cached is not None:
            with self._lock:
                self.stats["cache_hits"] += 1
            return cached["facts"]
        if not any(e["scope"] == "period" and e["role"] in ("assistant", "tool", "event") for e in packet["evidence"]):
            with self._lock:
                self.stats["context_only_packets"] += 1
            self.repo.cache(key, {"facts": [], "prompt_version": EXTRACTION_VERSION, "context_only": True})
            return []
        try:
            result = self.facts_from_packet(packet, key, sources)
        except ReportError as exc:
            is_output_limit = (
                exc.code == "provider_incomplete"
                and (getattr(exc, "json_diagnostic", None) or {}).get("stop_reason") in {"length", "max_tokens"}
            )
            can_split = (
                (exc.code == "provider_context_limit" and len(packet["evidence"]) > 1)
                or (is_output_limit and len(packet["evidence"]) >= 4)
            )
            if not can_split:
                raise
            with self._lock:
                self.stats["packet_splits"] += 1
            self.update()
            mid = len(packet["evidence"]) // 2
            left = dict(base, evidence=packet["evidence"][:mid])
            right = dict(base, evidence=packet["evidence"][mid:])
            result = self._extract_packet(left, base, sources, fingerprint) + self._extract_packet(right, base, sources, fingerprint)
        if not refinement:
            self.repo.cache(key, {"facts": result, "prompt_version": EXTRACTION_VERSION, "provider": fingerprint})
        return result

    def extract_session(self, project, session, day, request, *, allow_parallel=True):
        with self._lock:
            self.state["project_id"] = project["project_id"]
        sources = {s["source_id"]: s for s in session["sources"]}
        base = {"schema": FACT_SCHEMA, "date": day, "timezone": request["timezone"], "project_name": project["project_name"], "session_title": session["title"]}
        fingerprint = {name: self.extraction_settings[name] for name in ("protocol", "base_url", "extraction_model", "output_tokens", "openai_token_parameter", "anthropic_version")}
        concurrency = max(1, int(self.settings.get("concurrency", 1))) if allow_parallel else 1
        if concurrency <= 1:
            facts = []
            for packet in iter_packets(self.evidence_rows(project, session, day, request), base, "evidence", self.settings["input_chars"] - len(EXTRACTION_PROMPT) - 600):
                facts.extend(self._extract_packet(packet, base, sources, fingerprint))
                self.update()
            return facts
        packets = list(iter_packets(self.evidence_rows(project, session, day, request), base, "evidence", self.settings["input_chars"] - len(EXTRACTION_PROMPT) - 600))
        if len(packets) <= 1:
            facts = []
            for packet in packets:
                facts.extend(self._extract_packet(packet, base, sources, fingerprint))
                self.update()
            return facts
        ordered: list[list | None] = [None] * len(packets)
        with ThreadPoolExecutor(max_workers=min(concurrency, len(packets)), thread_name_prefix="didwhat-extract") as pool:
            futures = {pool.submit(self._extract_packet, packet, base, sources, fingerprint): idx for idx, packet in enumerate(packets)}
            try:
                for future in as_completed(futures):
                    idx = futures[future]
                    ordered[idx] = future.result()
                    self.update()
            except BaseException:
                for pending in futures:
                    pending.cancel()
                raise
        return [fact for chunk in ordered if chunk for fact in chunk]

    def _extract_day_sessions(self, project, sessions, day_text, request):
        concurrency = max(1, int(self.settings.get("concurrency", 1)))
        if concurrency <= 1 or len(sessions) <= 1:
            collected = []
            for session in sessions:
                collected.extend(self.extract_session(project, session, day_text, request, allow_parallel=True))
                with self._lock:
                    self.state["session_current"] += 1
                self.update()
            return collected
        ordered: list[list | None] = [None] * len(sessions)
        with ThreadPoolExecutor(max_workers=min(concurrency, len(sessions)), thread_name_prefix="didwhat-session") as pool:
            futures = {pool.submit(self.extract_session, project, session, day_text, request, allow_parallel=False): idx for idx, session in enumerate(sessions)}
            try:
                for future in as_completed(futures):
                    idx = futures[future]
                    ordered[idx] = future.result()
                    with self._lock:
                        self.state["session_current"] += 1
                    self.update()
            except BaseException:
                for pending in futures:
                    pending.cancel()
                raise
        return [fact for chunk in ordered if chunk for fact in chunk]

    def write_project(self, project, facts, request, instruction=""):
        from didwhat.report_fact_policy import observed
        self.update(stage="write", project_name=project["project_name"], project_id=project["project_id"])
        by_id = {f["fact_id"]: f for f in facts}
        rows = [{"fact_ids": [f["fact_id"]], "work": f["work"], "result": f.get("result", ""), "difficulty": f.get("difficulty", ""),
            "title": f.get("title", ""), "status": f["status"], "modules": f.get("modules", []),
            "observed_at_ms": observed(f)} | ({k: f[k] for k in ("observed_status", "current_status") if k in f}
                if f.get("current_status") != f.get("observed_status") else {}) for f in facts]
        base = {"schema": WRITER_SCHEMA, "project_name": project["project_name"], "date_from": request["date_from"], "date_to": request["date_to"],
            "report_type": request["report_type"], "style": request["style"], "rewrite_instruction": instruction}
        while True:
            packets = self.packets(rows, base, "facts")
            reduced, output = [], None
            for packet in packets:
                allowed = {i for row in packet["facts"] for i in row["fact_ids"]}

                def validate_writer(raw_output, _allowed=allowed):
                    candidate = normalize_writer_data(raw_output)
                    validate_model(candidate, WRITER_SCHEMA, "writing")
                    local_reduced = []
                    for index, item in enumerate(candidate["items"]):
                        unknown = sorted(set(item["fact_ids"]) - _allowed)
                        if unknown:
                            err = ReportError("invalid_fact_reference", "Writer cited a fact outside the supplied project packet.", 502)
                            err.repair_hint = f"items.{index} 引用了不在本包输入中的 fact_ids（{', '.join(unknown[:6])}）；请仅引用本包 facts 中提供的原始 fact_ids。"
                            raise err
                        statuses = {by_id[fact_id]["status"] for fact_id in item["fact_ids"]}
                        if item["status"] == "completed" and "completed" not in statuses:
                            err = ReportError("unsupported_report_completion", "Writer marked unfinished facts as completed without completion evidence.", 502)
                            err.repair_hint = f"items.{index} 标为 completed，但引用的事实状态仅为 {sorted(statuses)}（无 completed 事实）；请改用 in_progress、blocked、planned、reviewed 或 user_reported。"
                            raise err
                        self.validate_writer_item(item, [by_id[i] for i in item["fact_ids"]])
                        local_reduced.append({"fact_ids": item["fact_ids"], "work": item["text"], "status": item["status"], "difficulty": "", "result": "", "modules": []})
                    self.validate_writer_coverage(candidate, _allowed)
                    return candidate, local_reduced

                output, local_reduced = self.call(self.settings["writing_model"], WRITING_PROMPT, packet, validator=validate_writer, slot="writing")
                reduced.extend(local_reduced)
            if len(packets) == 1:
                break
            if len(json_text(reduced)) >= len(json_text(rows)):
                raise ReportError("input_budget", "Project synthesis did not reduce the input; increase input budget or narrow the project selection.")
            rows = reduced
        items = []
        for item in output["items"]:
            refs = {json_text(ref): ref for fact_id in item["fact_ids"] for ref in by_id[fact_id]["references"]}
            label = STATUS_LABELS.get(item["status"], "")
            text = item["text"]
            if label and not text.startswith(label):
                text = label + text
            items.append(dict(item, text=text, references=list(refs.values())))
        return {"project_id": project["project_id"], "project_name": project["project_name"], "priority": output["priority"],
            "facts": facts, "items": items, "content_md": "\n\n".join(f"{i}. {item['text']}" for i, item in enumerate(items, 1)), "edited": False}

    def validate_writer_item(self, item, facts):
        pass

    def validate_writer_coverage(self, output, allowed):
        pass

    def run(self, request):
        from didwhat.report_freshness import semantic_manifest
        # Candidate contents and versions are captured before material selection in one
        # read transaction; no SQLite read lock is held across provider calls.
        with self.service.store.connection():
            snapshots = self.repo.candidate_snapshots(request)
            snapshot_registry = sorted([[s["snapshot_id"], s["revision"]] for s in snapshots])
            groups, manifest = capture_input(self.service, request)
            period_manifest = semantic_manifest(self.service, request, groups=groups)
        expected = request.get("expected_input_revision")
        if expected is not None and sorted(r for p in manifest["projects"] for r in p["inputs"]) != sorted(expected):
            raise ReportError("stale_input", "Selection changed while the report was queued; reload and generate a new draft.", 409)
        incomplete = bool(manifest["source_sync_errors"]) or any(p["incomplete"] or p["undated_count"] for p in manifest["projects"])
        warnings = ["生成时部分来源同步未完成，已按已提交证据成稿：" + ", ".join(manifest["source_sync_errors"])] if manifest["source_sync_errors"] else []
        undated = sum(p["undated_count"] for p in manifest["projects"])
        if undated:
            warnings.append(f"已跳过 {undated} 条未注明活动日期的材料，原文保留供核对")
        if any(p["incomplete"] for p in manifest["projects"]):
            warnings.append("部分会话原文不完整，已列入待补充素材")
        output, day_manifests, snapshot_inputs = [], {}, []
        order = {self.service.store.canonical_project_id(i): n for n, i in enumerate(request["project_order"])}
        if set(order) - set(groups):
            raise ReportError("invalid_project_order", "Project order contains a project outside this report.")
        for project in groups.values():
            facts = []
            day = date.fromisoformat(request["date_from"])
            last = date.fromisoformat(request["date_to"])
            while day <= last:
                day_text = day.isoformat()
                sessions = self.day_sessions(project, day_text, request, manifest)
                self.update(session_total=self.state["session_total"] + len(sessions))
                day_request = dict(request, date_from=day_text, date_to=day_text, project_ids=[project["project_id"]], notes=[])
                if request["date_from"] == request["date_to"]:
                    day_manifest = dict(period_manifest, confirmed_scope=True,
                        projects=[p for p in period_manifest["projects"] if p["project_id"] == project["project_id"]])
                else:
                    day_project = dict(project, sessions=sessions,
                        evidence_incomplete=any(s["evidence_incomplete"] for s in sessions))
                    day_manifest = semantic_manifest(self.service, day_request, confirmed=True,
                        groups={project["project_id"]: day_project})
                day_manifests[project["project_id"] + ":" + day_text] = day_manifest
                candidates = [s for s in snapshots if s["date_from"] == day_text and
                              self.service.store.canonical_project_id(s["project_id"]) == project["project_id"]]
                snapshot = next((value for value in candidates if value["input_manifest"] == day_manifest), None)
                if snapshot:
                    self.stats["snapshot_hits"] += 1
                    snapshot_inputs.append([snapshot["snapshot_id"], snapshot["revision"]])
                    self.state["session_current"] += len(sessions)
                    facts.extend(snapshot_facts(snapshot))
                    self.update()
                else:
                    facts.extend(self._extract_day_sessions(project, sessions, day_text, request))
                    for previous in candidates:
                        manual = [f for f in previous["facts"] if f["fact_id"].startswith("manual:")]
                        if previous["provenance"].get("edited"):
                            if manual:
                                warnings.append(day_text + " 的手动快照内容需重新确认，已保留在历史快照中")
                            continue
                        for fact in manual:
                            refs = [dict(ref, snapshot_id=previous["snapshot_id"], snapshot_revision=previous["revision"]) for ref in fact["references"]]
                            if fact["fact_id"] not in {f["fact_id"] for f in facts}:
                                facts.append(dict(fact, references=refs))
                        if manual:
                            snapshot_inputs.append([previous["snapshot_id"], previous["revision"]])
                day += timedelta(days=1)
            for note in request["notes"]:
                if self.service.store.canonical_project_id(note["project_id"]) == project["project_id"]:
                    note_id = "manual:" + hashlib.sha256(json_text([project["project_id"], request["date_from"], request["date_to"], note["text"]]).encode()).hexdigest()[:20]
                    facts.append({"fact_id": note_id, "title": "离线工作备注", "work": note["text"], "result": "", "difficulty": "", "modules": [], "status": "user_reported",
                        "references": [{"kind": "manual", "evidence_id": note_id, "quote": note["text"], "date_from": request["date_from"], "date_to": request["date_to"]}]})
            if facts:
                output.append(self.write_project(project, facts, request))
        if not output:
            raise ReportError("no_reportable_evidence", "No dated reportable facts were found; select different work or add an offline project note.")
        output.sort(key=lambda p: (order.get(p["project_id"], len(order)), -p["priority"], p["project_name"], p["project_id"]))
        if self.stats["output_budget_hits"]:
            warnings.append("部分模型回复触及输出上限，完整 JSON 已通过校验，可核对报告覆盖范围")
        report = {key: request[key] for key in ("report_type", "date_from", "date_to", "timezone", "style")}
        report.update(request=request, input_manifest=manifest, day_manifests=day_manifests, projects=output, input_complete=not incomplete, warnings=warnings,
            evidence_issues=evidence_issues(groups.values()),
            generation={"extraction_prompt": EXTRACTION_VERSION, "writing_prompt": WRITING_VERSION, "protocol": self.settings["protocol"],
                "extraction_model": self.settings["extraction_model"], "writing_model": self.settings["writing_model"], **self.stats, "responses": self.responses})
        report.update(period_manifest=period_manifest, snapshot_inputs=snapshot_inputs)
        report["snapshot_registry"] = snapshot_registry
        report["content_md"] = render_report(report)
        self.update(stage="save")
        return report
