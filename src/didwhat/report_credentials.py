from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import yaml

from didwhat.config import get_app_data_dir
from didwhat.report_models import ReportError


_REF_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_STORE_BYTES = 1024 * 1024


def derive_key_ref(provider_id: str) -> str:
    """Derive conventional POSIX credential reference name from a lowercase provider ID (DSH convention)."""
    stem = re.sub(r"[^A-Z0-9]+", "_", provider_id.strip().upper()).strip("_")
    return f"{stem}_API_KEY" if stem else "DIDWHAT_LLM_API_KEY"


def mask_api_key(secret: str) -> str:
    """DSH-style masked preview counted in Unicode code points.

    Keeps the prefix before the first `-` or `_` (when present) plus the first 5
    chars after it and last 4 chars ONLY when at least 8 middle code points remain
    hidden; otherwise masks the entire string with dots.
    """
    if not secret:
        return ""
    sep_index = -1
    for sep in ("-", "_"):
        idx = secret.find(sep)
        if idx > 0 and (sep_index < 0 or idx < sep_index):
            sep_index = idx
    head_len = (sep_index + 1 + 5) if sep_index > 0 else 5
    tail_len = 4
    if len(secret) - head_len - tail_len < 8:
        return "••••••••"
    return f"{secret[:head_len]}••••••••{secret[-tail_len:]}"


def didwhat_credentials_path(data_dir: Path | None = None) -> Path:
    base = Path(data_dir).expanduser() if data_dir is not None else get_app_data_dir()
    return base / ".credentials.yaml"


def _dsh_credentials_path(dsh_home: str = "") -> Path:
    home = Path(dsh_home or os.environ.get("DSH_HOME") or (Path.home() / ".dsh")).expanduser()
    return home / ".credentials.yaml"


def _read_yaml_refs(path: Path, *, store_label: str, allow_missing: bool) -> dict[str, str]:
    if not path.is_file():
        if allow_missing:
            return {}
        raise ReportError("credential_store_unavailable", f"Cannot read the selected {store_label} credential store; check its location and YAML format.")
    try:
        with path.open("r", encoding="utf-8-sig") as stream:
            text = stream.read(_MAX_STORE_BYTES + 1)
        if len(text) > _MAX_STORE_BYTES:
            raise ReportError("credential_store_limit", f"{store_label} credential store exceeds the supported 1 MiB size.")
        document = yaml.safe_load(text)
    except ReportError:
        raise
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        # YAML exception messages can contain the entire credential-bearing source line.
        raise ReportError("credential_store_unavailable", f"Cannot read the selected {store_label} credential store; check its location and YAML format.") from exc
    if not isinstance(document, dict) or document.get("version") != 1 or not isinstance(document.get("refs"), dict):
        raise ReportError("credential_store_invalid", f"{store_label} credential store must have version 1 and a refs mapping.")
    refs: dict[str, str] = {}
    for key, value in document["refs"].items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ReportError("credential_store_invalid", f"The selected {store_label} credential reference must contain a string API key.")
        refs[key] = value
    return refs


def _write_didwhat_refs(path: Path, refs: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump({"version": 1, "refs": dict(sorted(refs.items()))}, allow_unicode=True, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(prefix=".credentials.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def set_stored_credential(ref_name: str, secret: str, *, data_dir: Path | None = None) -> dict:
    """Write or replace one API key in DidWhat's write-only credential store."""
    if not isinstance(ref_name, str) or not _REF_PATTERN.fullmatch(ref_name):
        raise ReportError("invalid_credential_ref", "Credential reference must be a valid environment-variable identifier.")
    if not isinstance(secret, str):
        raise ReportError("invalid_api_key", "API key must be a nonempty string.")
    cleaned = secret.strip()
    if not cleaned or any(c in cleaned for c in ("\r", "\n", "\x00")):
        raise ReportError("invalid_api_key", "API key must be nonempty and contain no control characters.")
    path = didwhat_credentials_path(data_dir)
    refs = _read_yaml_refs(path, store_label="DidWhat", allow_missing=True)
    refs[ref_name] = cleaned
    _write_didwhat_refs(path, refs)
    return {"ref": ref_name, "configured": True, "masked_preview": mask_api_key(cleaned)}


def delete_stored_credential(ref_name: str, *, data_dir: Path | None = None) -> dict:
    """Delete one entry from DidWhat's write-only credential store (never writes an empty string)."""
    if not isinstance(ref_name, str) or not _REF_PATTERN.fullmatch(ref_name):
        raise ReportError("invalid_credential_ref", "Credential reference must be a valid environment-variable identifier.")
    path = didwhat_credentials_path(data_dir)
    if not path.is_file():
        return {"ref": ref_name, "deleted": False}
    refs = _read_yaml_refs(path, store_label="DidWhat", allow_missing=True)
    existed = ref_name in refs
    if existed:
        del refs[ref_name]
        _write_didwhat_refs(path, refs)
    return {"ref": ref_name, "deleted": existed}


def resolve_api_key(settings: dict, *, data_dir: Path | None = None) -> str:
    """Read only the explicitly selected reference; never copy credentials into report state."""
    name = settings.get("api_key_env", "")
    if not name:
        return ""
    source = settings.get("credential_source", "environment")
    if source == "environment":
        return os.environ.get(name, "")
    if source == "didwhat_credentials":
        refs = _read_yaml_refs(didwhat_credentials_path(data_dir), store_label="DidWhat", allow_missing=True)
        stored = refs.get(name, "")
        if stored:
            return stored
        return os.environ.get(name, "")
    refs = _read_yaml_refs(_dsh_credentials_path(settings.get("dsh_home", "")), store_label="DSH", allow_missing=False)
    return refs.get(name, "")


def describe_credential(settings: dict, *, data_dir: Path | None = None) -> dict:
    """Return write-only credential status and masked preview; never returns plaintext keys."""
    name = settings.get("api_key_env", "")
    source = settings.get("credential_source", "environment")
    if not name:
        return {
            "ref": "",
            "credential_source": source,
            "configured": False,
            "source": "none",
            "masked_preview": None,
            "stored_present": False,
            "env_present": False,
            "error": None,
        }
    env_value = os.environ.get(name, "")
    env_present = bool(env_value)
    stored_value = ""
    error = None
    try:
        if source == "didwhat_credentials":
            stored_value = _read_yaml_refs(didwhat_credentials_path(data_dir), store_label="DidWhat", allow_missing=True).get(name, "")
        elif source == "dsh_credentials":
            stored_value = _read_yaml_refs(_dsh_credentials_path(settings.get("dsh_home", "")), store_label="DSH", allow_missing=False).get(name, "")
    except ReportError as exc:
        error = str(exc)

    stored_present = bool(stored_value)
    if source == "environment":
        effective = env_value
        effective_source = "environment" if env_present else "missing"
    elif source == "didwhat_credentials":
        effective = stored_value or env_value
        effective_source = "stored" if stored_present else "environment" if env_present else "missing"
    else:
        effective = stored_value
        effective_source = "dsh_credentials" if stored_present else "missing"

    return {
        "ref": name,
        "credential_source": source,
        "configured": bool(effective) and error is None,
        "source": effective_source,
        "masked_preview": mask_api_key(effective) if effective else None,
        "stored_present": stored_present,
        "env_present": env_present,
        "error": error,
    }
