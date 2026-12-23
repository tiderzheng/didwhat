from __future__ import annotations

import ipaddress
import json
import os
import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ReportError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.status = code, status


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def local_now(timezone: str) -> datetime:
    if timezone == "local":
        return datetime.now().astimezone()
    try:
        return datetime.now(ZoneInfo(timezone))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ReportError("invalid_timezone", "Unknown timezone; use local, UTC or an IANA timezone.") from exc


PROVIDER_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
CREDENTIAL_SOURCES = ("didwhat_credentials", "environment", "dsh_credentials")

PROVIDER_DEFAULTS = {
    "display_name": "",
    "protocol": "openai",
    "base_url": "https://api.openai.com/v1",
    "api_key_env": "",
    "credential_source": "didwhat_credentials",
    "dsh_home": "",
    "openai_token_parameter": "max_completion_tokens",
    "anthropic_version": "2023-06-01",
    "models": [],
}

DEFAULT_SETTINGS = {
    "engine_v2": True,
    "preprocessing": {},
    "allow_outbound": False,
    "protocol": "openai",
    "base_url": "https://api.openai.com/v1",
    "api_key_env": "DIDWHAT_LLM_API_KEY",
    "credential_source": "environment",
    "dsh_home": "",
    "extraction_provider": "",
    "writing_provider": "",
    "extraction_model": "",
    "writing_model": "",
    "providers": {},
    "openai_token_parameter": "max_completion_tokens",
    "anthropic_version": "2026-10-21",
    "input_chars": 100000,
    "output_tokens": 16384,
    "max_calls": 2000,
    "timeout_seconds": 180,
    "concurrency": 1,
    "schedule": {"enabled": False, "time": "18:30", "timezone": "local", "style": "balanced"},
}


def local_supplier(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
        return address.is_loopback or any(address in ipaddress.ip_network(network) for network in
            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
    except ValueError:
        return False


def normalize_base_url(base_url: str, protocol: str) -> str:
    try:
        parsed = urlsplit(base_url)
        parsed.port
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError()
        if parsed.scheme == "http" and not local_supplier(parsed.hostname):
            raise ValueError()
    except ValueError as exc:
        raise ReportError("invalid_settings", "Use HTTPS for public suppliers; HTTP is supported for localhost and private LAN IPs.") from exc
    normalized = base_url.rstrip("/")
    endpoint = "/chat/completions" if protocol == "openai" else "/messages"
    if normalized.endswith(endpoint):
        normalized = normalized[:-len(endpoint)].rstrip("/")
    elif normalized.endswith(("/chat/completions", "/messages")):
        raise ReportError("invalid_settings", "The supplied endpoint does not match the selected protocol.")
    return normalized


def _normalize_models_list(raw_models) -> list[dict]:
    if not isinstance(raw_models, list) or len(raw_models) > 200:
        raise ReportError("invalid_settings", "Provider models must be a list of up to 200 entries.")
    models, seen = [], set()
    for entry in raw_models:
        if isinstance(entry, str):
            mid = entry.strip()
            name = mid
        elif isinstance(entry, dict):
            if set(entry) - {"id", "name"}:
                raise ReportError("invalid_settings", "Provider model entries may only contain id and name.")
            raw_id = entry.get("id")
            raw_name = entry.get("name", raw_id)
            if not isinstance(raw_id, str) or not isinstance(raw_name, str):
                raise ReportError("invalid_settings", "Provider model id and name must be strings.")
            mid = raw_id.strip()
            name = raw_name.strip() or mid
        else:
            raise ReportError("invalid_settings", "Invalid provider model entry.")
        if not mid or len(mid) > 300 or len(name) > 300 or any(c in mid + name for c in ("\x00", "\r", "\n")):
            raise ReportError("invalid_settings", "Invalid provider model id or name.")
        if mid not in seen:
            seen.add(mid)
            models.append({"id": mid, "name": name})
    return models


def normalize_provider_entry(provider_id: str, raw: dict) -> dict:
    if not isinstance(provider_id, str) or not PROVIDER_ID_PATTERN.fullmatch(provider_id) or len(provider_id) > 64:
        raise ReportError("invalid_provider_id", "Provider ID must be lowercase letters, digits and hyphens starting with a letter (e.g. acme, my-gateway).")
    if not isinstance(raw, dict) or set(raw) - set(PROVIDER_DEFAULTS):
        raise ReportError("invalid_settings", "Unknown provider fields; secret values must not be stored in provider settings.")
    value = dict(PROVIDER_DEFAULTS, **raw)
    for name in ("display_name", "protocol", "base_url", "api_key_env", "credential_source", "dsh_home", "openai_token_parameter", "anthropic_version"):
        if not isinstance(value[name], str) or len(value[name]) > 2000 or any(c in value[name] for c in ("\x00", "\r", "\n")):
            raise ReportError("invalid_settings", f"Invalid provider {name}.")
        value[name] = value[name].strip()
    if value["protocol"] not in ("openai", "anthropic"):
        raise ReportError("invalid_settings", "Protocol must be openai or anthropic.")
    if value["credential_source"] not in CREDENTIAL_SOURCES:
        raise ReportError("invalid_settings", "Choose didwhat_credentials, environment, or dsh_credentials.")
    if value["openai_token_parameter"] not in ("max_completion_tokens", "max_tokens"):
        raise ReportError("invalid_settings", "Choose max_completion_tokens or legacy max_tokens.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value["anthropic_version"]):
        raise ReportError("invalid_settings", "Anthropic version must be YYYY-MM-DD.")
    env = value["api_key_env"]
    if env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env):
        raise ReportError("invalid_settings", "API key reference must be an environment-variable name, not the key itself.")
    value["base_url"] = normalize_base_url(value["base_url"], value["protocol"])
    value["display_name"] = value["display_name"] or provider_id
    value["models"] = _normalize_models_list(value.get("models", []))
    return value


def normalize_settings(raw: dict) -> dict:
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT_SETTINGS):
        raise ReportError("invalid_settings", "Unknown report settings; secret values must not be stored here.")
    value = dict(DEFAULT_SETTINGS, **raw)
    from didwhat.report_background import normalize_preprocessing
    value["preprocessing"] = normalize_preprocessing(raw.get("preprocessing", {}))
    schedule = raw.get("schedule", {})
    if not isinstance(schedule, dict) or set(schedule) - set(DEFAULT_SETTINGS["schedule"]):
        raise ReportError("invalid_settings", "Unknown schedule settings.")
    value["schedule"] = dict(DEFAULT_SETTINGS["schedule"], **schedule)
    for name in ("allow_outbound", "engine_v2"):
        if type(value[name]) is not bool:
            raise ReportError("invalid_settings", f"{name} must be a boolean.")
    for name in ("protocol", "base_url", "api_key_env", "credential_source", "dsh_home",
                 "extraction_provider", "writing_provider", "extraction_model", "writing_model",
                 "openai_token_parameter", "anthropic_version"):
        if not isinstance(value[name], str) or len(value[name]) > 2000 or any(c in value[name] for c in ("\x00", "\r", "\n")):
            raise ReportError("invalid_settings", f"Invalid {name}.")
        value[name] = value[name].strip()
    if value["protocol"] not in ("openai", "anthropic"):
        raise ReportError("invalid_settings", "Protocol must be openai or anthropic.")
    if value["credential_source"] not in CREDENTIAL_SOURCES:
        raise ReportError("invalid_settings", "Choose didwhat_credentials, environment, or dsh_credentials.")
    if value["openai_token_parameter"] not in ("max_completion_tokens", "max_tokens"):
        raise ReportError("invalid_settings", "Choose max_completion_tokens or legacy max_tokens.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value["anthropic_version"]):
        raise ReportError("invalid_settings", "Anthropic version must be YYYY-MM-DD.")
    env = value["api_key_env"]
    if env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env):
        raise ReportError("invalid_settings", "API key must be an environment-variable name, not the key itself.")
    value["base_url"] = normalize_base_url(value["base_url"], value["protocol"])

    raw_providers = raw.get("providers", {})
    if not isinstance(raw_providers, dict) or len(raw_providers) > 50:
        raise ReportError("invalid_settings", "Providers must be a mapping of up to 50 named entries.")
    providers = {}
    for pid, pcfg in raw_providers.items():
        providers[pid] = normalize_provider_entry(pid, pcfg)
    value["providers"] = providers

    for slot_field in ("extraction_provider", "writing_provider"):
        pid = value[slot_field]
        if pid and pid not in providers:
            raise ReportError("invalid_settings", f"Selected {slot_field} '{pid}' does not exist in configured providers.")

    # Mirror the primary active provider onto top-level flat fields for legacy callers.
    primary_id = value["writing_provider"] or value["extraction_provider"]
    if primary_id and primary_id in providers:
        primary = providers[primary_id]
        for key in ("protocol", "base_url", "api_key_env", "credential_source", "dsh_home", "openai_token_parameter", "anthropic_version"):
            value[key] = primary[key]

    for name, low, high in (("input_chars", 4000, 1000000), ("output_tokens", 256, 128000), ("max_calls", 1, 10000), ("timeout_seconds", 5, 1800), ("concurrency", 1, 8)):
        if type(value[name]) is not int or not low <= value[name] <= high:
            raise ReportError("invalid_settings", f"{name} must be an integer between {low} and {high}.")
    schedule = value["schedule"]
    if type(schedule["enabled"]) is not bool or not isinstance(schedule["time"], str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", schedule["time"]):
        raise ReportError("invalid_settings", "Choose a valid daily time (HH:MM) and an explicit enabled flag.")
    if not isinstance(schedule["timezone"], str):
        raise ReportError("invalid_settings", "Schedule timezone must be a string.")
    local_now(schedule["timezone"])
    if schedule["style"] not in ("balanced", "tech", "exec"):
        raise ReportError("invalid_settings", "Unknown report style.")
    return value


def synthesize_legacy_provider(settings: dict) -> tuple[str, dict] | None:
    """Build a virtual default provider entry when legacy flat settings exist without providers map."""
    if settings.get("providers"):
        return None
    has_models = bool(settings.get("extraction_model") or settings.get("writing_model"))
    has_custom_url = settings.get("base_url") != DEFAULT_SETTINGS["base_url"]
    if not (has_models or has_custom_url):
        return None
    host = (urlsplit(settings["base_url"]).hostname or "default").lower()
    raw_stem = host.split(".")[0] if host != "localhost" else "local"
    pid = re.sub(r"[^a-z0-9-]+", "-", raw_stem).strip("-")
    if not PROVIDER_ID_PATTERN.fullmatch(pid):
        pid = "default"
    models = []
    for mid in (settings.get("extraction_model"), settings.get("writing_model")):
        if mid and all(m["id"] != mid for m in models):
            models.append({"id": mid, "name": mid})
    entry = {
        "display_name": pid.upper() if len(pid) <= 5 else pid,
        "protocol": settings["protocol"],
        "base_url": settings["base_url"],
        "api_key_env": settings["api_key_env"],
        "credential_source": settings["credential_source"],
        "dsh_home": settings["dsh_home"],
        "openai_token_parameter": settings["openai_token_parameter"],
        "anthropic_version": settings["anthropic_version"],
        "models": models,
    }
    return pid, entry


def resolve_slot_settings(settings: dict, slot: str = "writing") -> dict:
    """Resolve effective transport/protocol/credential settings for extraction or writing."""
    resolved = dict(settings)
    pid = settings.get(f"{slot}_provider", "")
    provider = (settings.get("providers") or {}).get(pid)
    if provider:
        for key in ("protocol", "base_url", "api_key_env", "credential_source", "dsh_home", "openai_token_parameter", "anthropic_version"):
            resolved[key] = provider[key]
    return resolved


def _require_slot_credentials(slot_settings: dict, *, data_dir=None) -> None:
    env = slot_settings["api_key_env"]
    from didwhat.report_credentials import resolve_api_key
    if env and not resolve_api_key(slot_settings, data_dir=data_dir):
        raise ReportError("missing_api_key", f"No API key is available for {env} in the selected credential source.")
    if not env:
        parsed = urlsplit(slot_settings["base_url"])
        if not local_supplier(parsed.hostname):
            raise ReportError("missing_api_key", "Remote suppliers require an API key environment variable.")


def require_provider(settings: dict, *, data_dir=None) -> None:
    if not settings["allow_outbound"]:
        raise ReportError("outbound_disabled", "Enable evidence transmission in report settings before generating a report.", 403)
    if not settings["extraction_model"] or not settings["writing_model"]:
        raise ReportError("provider_not_configured", "Configure both extraction and writing model names.")
    seen = set()
    for slot in ("extraction", "writing"):
        slot_cfg = resolve_slot_settings(settings, slot)
        sig = (slot_cfg["base_url"], slot_cfg["credential_source"], slot_cfg["api_key_env"], slot_cfg["dsh_home"])
        if sig not in seen:
            seen.add(sig)
            _require_slot_credentials(slot_cfg, data_dir=data_dir)


def normalize_request(raw: dict) -> dict:
    allowed = {"date", "date_from", "date_to", "preset", "timezone", "report_type", "style", "project_ids", "excluded_project_ids", "project_order", "source", "search", "notes", "allow_incomplete", "sync_before", "expected_input_revision"}
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise ReportError("invalid_request", "Unknown report generation fields.")
    timezone = raw.get("timezone", "local")
    if not isinstance(timezone, str):
        raise ReportError("invalid_timezone", "Timezone must be local, UTC or an IANA name.")
    today = local_now(timezone).date()
    if sum(bool(raw.get(name)) for name in ("date", "preset")) + bool(raw.get("date_from") or raw.get("date_to")) != 1:
        raise ReportError("invalid_period", "Choose one date, a complete range, or one preset.")
    if (raw.get("date_from") or raw.get("date_to")) and not (raw.get("date_from") and raw.get("date_to")):
        raise ReportError("invalid_period", "Choose a complete date range.")
    from didwhat.report_dates import resolve_dates
    try:
        start, end = resolve_dates(raw.get("date"), raw.get("date_from"), raw.get("date_to"), raw.get("preset"), today=today, sort_range=False)
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (ValueError, TypeError) as exc:
        raise ReportError("invalid_period", str(exc)) from exc
    if first > last:
        raise ReportError("invalid_period", "The start date must not be after the end date.")
    from didwhat.report_dates import PERIOD_TYPES, REPORT_TYPES
    kind = raw.get("report_type") or PERIOD_TYPES.get((raw.get("preset") or "").strip().lower()) or ("daily" if first == last else "weekly")
    if kind not in REPORT_TYPES or kind == "daily" and first != last:
        raise ReportError("invalid_period", "A daily report needs one date; choose an explicit report type for longer periods.")
    style = raw.get("style", "balanced")
    if style not in ("balanced", "tech", "exec"):
        raise ReportError("invalid_style", "Choose balanced, tech or exec style.")
    value = {"date_from": first.isoformat(), "date_to": last.isoformat(), "timezone": timezone,
        "report_type": kind, "style": style, "source": None, "search": None,
        "project_ids": raw.get("project_ids"), "project_order": raw.get("project_order", []), "notes": raw.get("notes", [])}
    for name in ("source", "search"):
        if raw.get(name) is not None:
            if not isinstance(raw[name], str) or "\x00" in raw[name] or len(raw[name]) > 4000:
                raise ReportError("invalid_request", f"Invalid {name} filter.")
            value[name] = raw[name].strip() or None
    for name in ("project_ids", "project_order"):
        ids = value[name]
        if ids is not None and (not isinstance(ids, list) or len(ids) > 100 or any(not isinstance(i, str) or not re.fullmatch(r"[0-9a-f]{32}", i) for i in ids) or len(set(ids)) != len(ids)):
            raise ReportError("invalid_project", "Use distinct stable project IDs.")
    excluded = raw.get("excluded_project_ids")
    if excluded is not None:
        if not isinstance(excluded, list) or len(excluded) > 100 or any(not isinstance(i, str) or not re.fullmatch(r"[0-9a-f]{32}", i) for i in excluded) or len(set(excluded)) != len(excluded):
            raise ReportError("invalid_project", "Use distinct stable project IDs for exclusions.")
        if excluded:
            if value["project_ids"] is not None:
                raise ReportError("invalid_project", "Choose project_ids or excluded_project_ids, not both.")
            value["excluded_project_ids"] = excluded
    if value["project_ids"] == []:
        raise ReportError("invalid_project", "Select at least one project, or omit project_ids to include all selected work.")
    notes = value["notes"]
    if not isinstance(notes, list) or len(notes) > 100:
        raise ReportError("invalid_notes", "Provide at most 100 project notes.")
    for note in notes:
        if not isinstance(note, dict) or set(note) != {"project_id", "text"} or not isinstance(note["text"], str) or not note["text"].strip() or len(note["text"]) > 12000 or not isinstance(note["project_id"], str):
            raise ReportError("invalid_notes", "Each offline note needs a project_id and nonempty text (up to 12,000 characters).")
    for name in ("allow_incomplete", "sync_before"):
        value[name] = raw.get(name, False)
        if type(value[name]) is not bool:
            raise ReportError("invalid_request", f"{name} must be a boolean.")
    revision = raw.get("expected_input_revision")
    if revision is not None and (not isinstance(revision, list) or any(not isinstance(r, list) or len(r) != 3 or
            not isinstance(r[0], str) or not re.fullmatch(r"[0-9a-f]{20}", r[0]) or type(r[1]) is not int or r[1] < 0 or
            not isinstance(r[2], str) or not re.fullmatch(r"[0-9a-f]{32}", r[2]) for r in revision)):
        raise ReportError("invalid_revision", "Expected input revision must contain session UID/revision/project ID triples.")
    value["expected_input_revision"] = revision
    return value
