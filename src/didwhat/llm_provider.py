from __future__ import annotations

import email.utils
import json
import re
import time

import httpx

from didwhat.report_json import parse_model_json
from didwhat.report_models import ReportError, require_provider
from didwhat.report_credentials import resolve_api_key
from didwhat.provider_http import provider_client


_CONTEXT_LIMIT_PATTERN = re.compile(
    r"(context[_\s-]?length|maximum\s+context|too\s+many\s+tokens|prompt\s+is\s+too\s+long|input\s+is\s+too\s+long|max_tokens.*exceed|token\s+limit)",
    re.IGNORECASE,
)
_TRANSIENT_STATUSES = {408, 409, 429, 500, 502, 503, 504, 529}


def _parse_retry_after(headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    raw = raw.strip()
    try:
        return min(30.0, max(0.0, float(raw)))
    except ValueError:
        pass
    parsed = email.utils.parsedate_tz(raw)
    if parsed is not None:
        delta = email.utils.mktime_tz(parsed) - time.time()
        return min(30.0, max(0.0, float(delta)))
    return None


def _extract_error_detail(response: httpx.Response, secret: str) -> str:
    """Read a small bounded slice of an HTTP error body and redact any secret."""
    chunks, size = [], 0
    try:
        for chunk in response.iter_bytes(chunk_size=4096):
            chunks.append(chunk[: max(0, 4096 - size)])
            size += len(chunks[-1])
            if size >= 4096:
                break
    except Exception:
        return ""
    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    if not raw:
        return ""
    detail = ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("detail") or err.get("type") or "")
            elif isinstance(err, str):
                detail = err
            else:
                detail = str(parsed.get("message") or parsed.get("detail") or "")
    except ValueError:
        detail = raw
    detail = " ".join(detail.split())
    if secret:
        detail = detail.replace(secret, "[credential redacted]")
    if len(detail) > 240:
        detail = detail[:237] + "..."
    return detail


def json_output_error(code, message, text, secret, reason, cause=None):
    """Keep bounded, credential-redacted context at the actual JSON failure."""
    position = getattr(cause, "pos", None)
    redacted = text.replace(secret, "[credential redacted]") if secret else text
    focus = position or 0
    if secret and position is not None:
        focus = len(text[:position].replace(secret, "[credential redacted]"))
    start = max(0, min(focus - 2048, len(redacted) - 4096))
    problem = (getattr(cause, "msg", None) or str(cause)) if cause else "Expected one JSON object."
    error = ReportError(code, message, 502)
    error.json_diagnostic = {"parse_error": problem,
        "position": position, "line": getattr(cause, "lineno", None), "column": getattr(cause, "colno", None),
        "response_chars": len(text), "response_excerpt": redacted[start:start + 4096], "excerpt_offset": start,
        "redacted": redacted != text, "stop_reason": reason}
    return error


class LLMProvider:
    """Small REST transport for configured OpenAI-compatible and Anthropic suppliers."""

    def __init__(self, settings: dict, transport=None, data_dir=None):
        self.settings = settings
        self.transport = transport
        self.data_dir = data_dir

    supports_send_receipts = True

    def complete(self, model: str, system: str, data: dict, *, check=lambda: None, output_tokens: int | None = None, on_send=lambda: None) -> dict:
        settings = self.settings
        require_provider(settings, data_dir=self.data_dir)
        check()
        secret = resolve_api_key(settings, data_dir=self.data_dir)
        if any(c in secret for c in ("\r", "\n", "\x00")):
            raise ReportError("invalid_api_key", "API key environment value contains invalid header characters.")
        headers = {"Content-Type": "application/json"}
        user = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        # The selected supplier credential belongs in its auth header, never echoed in prompt data.
        if secret:
            user = user.replace(secret, "[credential redacted]")
        tokens = output_tokens or settings["output_tokens"]
        if settings["protocol"] == "openai":
            url = settings["base_url"] + "/chat/completions"
            if secret:
                headers["Authorization"] = "Bearer " + secret
            body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                settings["openai_token_parameter"]: tokens}
        else:
            url = settings["base_url"] + "/messages"
            if secret:
                headers["x-api-key"] = secret
            headers["anthropic-version"] = settings["anthropic_version"]
            body = {"model": model, "system": system, "messages": [{"role": "user", "content": user}], "max_tokens": tokens}
        try:
            timeout = httpx.Timeout(settings["timeout_seconds"], connect=min(15, settings["timeout_seconds"]))
            with provider_client(timeout, self.transport) as client:
                check()
                on_send()
                with client.stream("POST", url, headers=headers, json=body) as response:
                    if response.status_code != 200:
                        hints = {401: "Check the API key.", 403: "Check supplier access.", 404: "Check API base URL and model name."}
                        detail = _extract_error_detail(response, secret)
                        should_retry_hdr = (response.headers.get("x-should-retry") or "").strip().lower()
                        if should_retry_hdr == "true":
                            temporary = True
                        elif should_retry_hdr == "false":
                            temporary = False
                        else:
                            temporary = response.status_code in _TRANSIENT_STATUSES
                        is_context_limit = (
                            response.status_code in {400, 413, 422}
                            and bool(detail)
                            and bool(_CONTEXT_LIMIT_PATTERN.search(detail))
                        )
                        code = "provider_context_limit" if is_context_limit else "provider_temporary" if temporary else "provider_http"
                        parts = [f"Supplier returned HTTP {response.status_code}."]
                        if response.status_code in hints:
                            parts.append(hints[response.status_code])
                        elif detail:
                            parts.append(detail)
                        error = ReportError(code, " ".join(parts), 502)
                        error.retry_after = _parse_retry_after(response.headers)
                        error.http_status = response.status_code
                        raise error
                    chunks, size = [], 0
                    for chunk in response.iter_bytes(chunk_size=65536):
                        check()
                        size += len(chunk)
                        if size > 8 * 1024 * 1024:
                            raise ReportError("provider_response_limit", "Supplier response exceeded 8 MiB.", 502)
                        chunks.append(chunk)
                    raw = json.loads(b"".join(chunks))
        except httpx.TimeoutException as exc:
            raise ReportError("provider_timeout", "Supplier response timed out.", 502) from exc
        except httpx.HTTPError as exc:
            raise ReportError("provider_connection", "Supplier connection failed; check network/TLS.", 502) from exc
        except (ValueError, UnicodeError) as exc:
            if isinstance(exc, ReportError):
                raise
            raise ReportError("provider_invalid_response", "Supplier returned invalid response JSON.", 502) from exc
        try:
            return self._parse_response(raw, model, secret)
        except ReportError as exc:
            if isinstance(raw, dict):
                exc.provider_response = {"usage": raw.get("usage"), "model": raw.get("model", model)}
            raise

    def _parse_response(self, raw, model, secret):
        settings = self.settings
        try:
            if settings["protocol"] == "openai":
                choice = raw["choices"][0]
                reason = choice.get("finish_reason")
                if choice["message"].get("refusal") or reason not in {"stop", "length"}:
                    raise ReportError("provider_incomplete", "Model refused or stopped without a usable text response.", 502)
                text = choice["message"]["content"]
            else:
                reason = raw.get("stop_reason")
                if reason not in {"end_turn", "stop_sequence", "max_tokens"}:
                    known = {"refusal", "pause_turn", "model_context_window_exceeded", "tool_use"}
                    reason = reason if reason in known else "unknown"
                    raise ReportError("provider_incomplete", f"Model stopped with {reason}; check model/context settings.", 502)
                text = "\n".join(block["text"] for block in raw["content"] if block.get("type") == "text")
            if not isinstance(text, str) or not text.strip():
                raise TypeError()
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ReportError("provider_invalid_response", "Supplier returned no completed text response.", 502) from exc
        text = text.strip()
        result, parse_error = parse_model_json(text)
        if parse_error is not None:
            if reason in {"length", "max_tokens"}:
                raise json_output_error("provider_incomplete", "Output token budget ended before a complete JSON object; increase output_tokens.", text, secret, reason, parse_error) from parse_error
            raise json_output_error("model_invalid_json", "Model did not return a complete JSON object.", text, secret, reason, parse_error) from parse_error
        if not isinstance(result, dict):
            raise json_output_error("model_invalid_json", "Model response must be a JSON object.", text, secret, reason)
        return {"data": result, "model": raw.get("model", model), "usage": raw.get("usage", {}), "response_id": raw.get("id"), "stop_reason": reason}
