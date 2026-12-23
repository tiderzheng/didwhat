from __future__ import annotations

import json
from pathlib import Path

import httpx

from didwhat.provider_http import provider_client
from didwhat.report_credentials import resolve_api_key
from didwhat.report_models import ReportError, normalize_base_url


def _extract_models_from_payload(payload) -> list[dict]:
    """Parse standard OpenAI `data[]` or alternative `models[]` payloads (DSH convention)."""
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_list = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_list = payload["models"]
        else:
            raise ReportError(
                "probe_unsupported_format",
                "Endpoint response contains neither a 'data' array nor a 'models' list; add model IDs manually.",
                502,
            )
    elif isinstance(payload, list):
        raw_list = payload
    else:
        raise ReportError(
            "probe_unsupported_format",
            "Endpoint response is not a supported model-list format; add model IDs manually.",
            502,
        )

    models, seen = [], set()
    for entry in raw_list:
        if isinstance(entry, str):
            mid = entry.strip()
            name = mid
        elif isinstance(entry, dict):
            raw_id = entry.get("id") or entry.get("model") or entry.get("name")
            if not isinstance(raw_id, str):
                continue
            mid = raw_id.strip()
            raw_name = entry.get("display_name") or entry.get("name") or mid
            name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else mid
        else:
            continue
        if not mid or mid in seen or len(mid) > 300:
            continue
        seen.add(mid)
        models.append({"id": mid, "name": name[:300]})
    models.sort(key=lambda item: item["id"].lower())
    return models


def probe_provider_models(
    config: dict,
    *,
    data_dir: Path | None = None,
    override_api_key: str | None = None,
    timeout_seconds: float = 20.0,
    transport=None,
) -> list[dict]:
    """Query `GET {base_url}/models` to discover available models without saving anything."""
    protocol = str(config.get("protocol") or "openai").strip()
    if protocol not in ("openai", "anthropic"):
        raise ReportError("invalid_settings", "Protocol must be openai or anthropic.")
    base_url = normalize_base_url(str(config.get("base_url") or "").strip(), protocol)
    url = base_url + "/models"

    if override_api_key is not None and override_api_key.strip():
        secret = override_api_key.strip()
    else:
        secret = resolve_api_key(config, data_dir=data_dir)
    if any(c in secret for c in ("\r", "\n", "\x00")):
        raise ReportError("invalid_api_key", "API key contains invalid header characters.")

    headers = {"Accept": "application/json"}
    if secret:
        if protocol == "anthropic":
            headers["x-api-key"] = secret
            headers["anthropic-version"] = str(config.get("anthropic_version") or "2023-06-01").strip()
            headers["Authorization"] = "Bearer " + secret
        else:
            headers["Authorization"] = "Bearer " + secret

    timeout = httpx.Timeout(timeout_seconds, connect=min(10.0, timeout_seconds))
    try:
        with provider_client(timeout, transport) as client:
            response = client.get(url, headers=headers)
    except httpx.TimeoutException as exc:
        raise ReportError("provider_timeout", "Model discovery timed out; add model IDs manually if this endpoint does not serve /models.", 502) from exc
    except httpx.HTTPError as exc:
        raise ReportError("provider_connection", "Could not connect to endpoint for model discovery; check Base URL and network/proxy.", 502) from exc

    if response.status_code == 401:
        raise ReportError("provider_http", "Model discovery returned HTTP 401; check your API key.", 502)
    if response.status_code == 403:
        raise ReportError("provider_http", "Model discovery returned HTTP 403; check supplier permissions.", 502)
    if response.status_code == 404:
        raise ReportError("probe_not_supported", "Endpoint does not expose /models (HTTP 404); add model IDs manually.", 502)
    if response.status_code != 200:
        raise ReportError("provider_http", f"Model discovery returned HTTP {response.status_code}; add model IDs manually if /models is unsupported.", 502)
    if len(response.content) > 4 * 1024 * 1024:
        raise ReportError("provider_response_limit", "Model discovery response exceeded 4 MiB.", 502)
    try:
        payload = json.loads(response.content.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise ReportError("probe_unsupported_format", "Endpoint returned non-JSON for /models; add model IDs manually.", 502) from exc
    return _extract_models_from_payload(payload)
