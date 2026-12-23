"""Opt-in preprocessing on the existing durable queue, with daily send budgets."""
from __future__ import annotations

import re
import time

from didwhat.report_models import ReportError, local_now, normalize_request, require_provider


PREPROCESS_DEFAULTS = {"after_sync": False, "idle": False, "daily_summary": False, "weekly_summary": False, "history_backfill": False,
    "project_ids": [], "source": None, "timezone": "local", "date_from": "", "date_to": "", "start_time": "00:00", "end_time": "23:59",
    "daily_max_calls": 100, "concurrency": 1}


def normalize_preprocessing(raw):
    if not isinstance(raw, dict) or set(raw) - set(PREPROCESS_DEFAULTS):
        raise ReportError("invalid_settings", "Unknown preprocessing fields.")
    value = dict(PREPROCESS_DEFAULTS, **raw)
    for name in ("after_sync", "idle", "daily_summary", "weekly_summary", "history_backfill"):
        if type(value[name]) is not bool:
            raise ReportError("invalid_settings", "Preprocessing switches must be explicit booleans.")
    if not isinstance(value["project_ids"], list) or len(value["project_ids"]) > 100 or len(set(value["project_ids"])) != len(value["project_ids"]) or any(
            not isinstance(i, str) or not re.fullmatch(r"[0-9a-f]{32}", i) for i in value["project_ids"]):
        raise ReportError("invalid_settings", "Preprocessing needs distinct stable project IDs.")
    if any(value[n] for n in ("after_sync", "idle", "daily_summary", "weekly_summary", "history_backfill")) and not value["project_ids"]:
        raise ReportError("invalid_settings", "Select projects before enabling background transmission.")
    if value["source"] is not None and (not isinstance(value["source"], str) or len(value["source"]) > 4000 or "\x00" in value["source"]):
        raise ReportError("invalid_settings", "Invalid preprocessing source.")
    for name in ("start_time", "end_time"):
        if not isinstance(value[name], str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value[name]):
            raise ReportError("invalid_settings", "Use HH:MM for the preprocessing time window.")
    if not isinstance(value["timezone"], str):
        raise ReportError("invalid_settings", "Preprocessing timezone must be a string.")
    local_now(value["timezone"])
    for name, high in (("daily_max_calls", 10000), ("concurrency", 8)):
        if type(value[name]) is not int or not 1 <= value[name] <= high:
            raise ReportError("invalid_settings", f"Invalid preprocessing {name}.")
    if value["history_backfill"]:
        normalize_request({"date_from": value["date_from"], "date_to": value["date_to"], "timezone": value["timezone"]})
    return value


def within_window(config, moment=None):
    moment = moment or local_now(config["timezone"])
    now = moment.strftime("%H:%M")
    first, last = config["start_time"], config["end_time"]
    return first <= now <= last if first <= last else now >= first or now <= last


def daily_spent(manager, config, *, include_reserved=True):
    from didwhat.reporting import period_bounds
    day = local_now(config["timezone"]).date().isoformat()
    first, after, _, _ = period_bounds(day, day, config["timezone"])
    with manager.service.store.connection() as conn:
        return conn.execute("""SELECT count(*) FROM report_call_reservations r JOIN report_jobs j ON j.job_id=r.job_id
            WHERE j.kind='preprocess' AND json_extract(j.request_json,'$._background')=1 AND r.created_at_ms>=? AND r.created_at_ms<?
            AND (r.state IN ('sent','finished','uncertain') OR (? AND r.state='reserved'))""", (first, after, include_reserved)).fetchone()[0]


def check_background(manager, request, *, include_budget=True):
    if not request.get("_background"):
        return
    config = manager.settings()["preprocessing"]
    if not any(config[n] for n in ("after_sync", "idle", "daily_summary", "weekly_summary", "history_backfill")):
        raise ReportError("preprocessing_disabled", "后台发送已关闭，成果保留。", 403)
    if request["project_ids"] != config["project_ids"] or request["source"] != config["source"] or request["timezone"] != config["timezone"]:
        raise ReportError("preprocessing_scope_changed", "后台授权范围已变化，请重新核对队列。", 409)
    mode = request.get("_background_mode", "daily" if request["date_from"] == request["date_to"] else None)
    if mode == "history":
        authorized = config["history_backfill"] and config["date_from"] <= request["date_from"] <= request["date_to"] <= config["date_to"]
    elif mode == "weekly":
        authorized = config["weekly_summary"]
    else:
        authorized = mode == "daily" and any(config[n] for n in ("after_sync", "idle", "daily_summary"))
    if not authorized:
        raise ReportError("preprocessing_scope_changed", "后台日期范围或处理模式授权已变化，成果保留；请核对后明确继续。", 409)
    if not within_window(config):
        raise ReportError("preprocessing_window", "当前不在后台发送时段内，成果保留。", 409)
    spent = daily_spent(manager, config)
    if (spent >= config["daily_max_calls"] if include_budget else spent > config["daily_max_calls"]):
        raise ReportError("call_budget", "后台当日调用预算不足（含正在预留的请求）；不会自动扩充预算。", 409)


def enqueue_preprocessing(manager, raw, wait=False, *, background=False, work_key=None):
    settings = manager.settings()
    if not settings["engine_v2"]:
        raise ReportError("engine_v2_disabled", "Enable V2 for preprocessing; legacy daily/weekly generation remains available.")
    require_provider(settings, data_dir=manager._data_dir())
    request = normalize_request(raw)
    from didwhat.report_input import identity_manifest, project_filters
    revisions = sorted(r for p in identity_manifest(manager.service, request)["projects"] for r in p["inputs"])
    expected = request["expected_input_revision"]
    if expected is not None:
        selected, excluded = project_filters(manager.service, request)
        expected = sorted(r for r in expected if r[2] not in excluded and (selected is None or r[2] in selected))
        if expected != revisions:
            raise ReportError("stale_input", "Selection changed before preprocessing; reload the scope.", 409)
    if not request["sync_before"]:
        request["expected_input_revision"] = revisions
    if background:
        request["_background"] = True
        config = settings["preprocessing"]
        request["_background_mode"] = "history" if config["history_backfill"] else "weekly" if config["weekly_summary"] else "daily"
        if request["_background_mode"] != "history":
            authorized = normalize_request({"preset": "week" if request["_background_mode"] == "weekly" else "today", "timezone": config["timezone"]})
            if (request["date_from"], request["date_to"]) != (authorized["date_from"], authorized["date_to"]):
                raise ReportError("preprocessing_scope_changed", "后台日期须来自已授权的当前周期或显式历史范围。", 409)
        check_background(manager, request)
        settings = dict(settings, max_calls=min(settings["max_calls"], config["daily_max_calls"] - daily_spent(manager, config)),
            concurrency=min(settings["concurrency"], config["concurrency"]))
    job = manager.repo.enqueue("preprocess", request, settings, work_key)
    if wait:
        return manager.wait(job["job_id"])
    manager.start()
    manager._wake.set()
    return job


def schedule_preprocessing(manager, *, after_sync=False):
    # Automatic work requires a running service; standalone sync never starts a sender.
    if not manager._thread or not manager._thread.is_alive():
        return None
    now = time.monotonic()
    if not after_sync and now < getattr(manager, "_preprocess_next_at", 0):
        return None
    manager._preprocess_next_at = now + 60
    settings = manager.settings()
    config = settings["preprocessing"]
    enabled = config["after_sync"] if after_sync else any(config[n] for n in ("idle", "daily_summary", "weekly_summary", "history_backfill"))
    if not enabled or not settings["allow_outbound"] or not within_window(config) or daily_spent(manager, config) >= config["daily_max_calls"]:
        return None
    raw = {"timezone": config["timezone"], "source": config["source"], "project_ids": config["project_ids"]}
    if config["history_backfill"]:
        raw.update(date_from=config["date_from"], date_to=config["date_to"])
    else:
        raw["preset"] = "week" if config["weekly_summary"] else "today"
    from didwhat.report_input import identity_manifest
    from didwhat.report_v2 import material_key, provider_spec
    request = normalize_request(raw)
    # Time windows, concurrency and higher budgets are execution controls, not new work.
    # Changing them must not recreate a cancelled/paused job for unchanged materials.
    key = material_key("preprocess", [request, identity_manifest(manager.service, request), provider_spec(settings, "extraction")])
    return enqueue_preprocessing(manager, raw, background=True, work_key=key)
