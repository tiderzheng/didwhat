from __future__ import annotations

import json
import math
import os
import platform
import re
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from didwhat.models import SourceDescriptor


def get_home_dir() -> Path:
    return Path.home()


def get_app_data_dir() -> Path:
    """Return DidWhat's own local state directory (default: ~/.didwhat)."""
    env_home = os.environ.get("DIDWHAT_HOME")
    if env_home:
        return Path(env_home).expanduser()
    return get_home_dir() / ".didwhat"


def get_default_db_path() -> Path:
    env_db = os.environ.get("DIDWHAT_DB")
    if env_db:
        return Path(env_db).expanduser()
    return get_app_data_dir() / "didwhat.db"


def _platform_roaming_dir(app_name: str) -> Path:
    sys_name = platform.system()
    home = get_home_dir()
    if sys_name == "Windows":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
        return base / app_name
    if sys_name == "Darwin":
        return home / "Library" / "Application Support" / app_name
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else home / ".config"
    return base / app_name


def _platform_local_share_dir(app_name: str) -> Path:
    sys_name = platform.system()
    home = get_home_dir()
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / app_name
    # OpenCode uses ~/.local/share/opencode across Windows/macOS/Linux as primary
    cand = home / ".local" / "share" / app_name
    if cand.exists() or sys_name != "Darwin":
        return cand
    return home / "Library" / "Application Support" / app_name


@dataclass
class DidWhatConfig:
    data_dir: Path = field(default_factory=get_app_data_dir)
    db_path: Path = field(default_factory=get_default_db_path)
    disabled_sources: set[str] = field(default_factory=set)
    extra_codex_homes: list[dict[str, str]] = field(default_factory=list)
    source_overrides: dict[str, str] = field(default_factory=dict)
    host: str = "127.0.0.1"
    port: int = 3890
    report_settings: dict[str, Any] = field(default_factory=dict)
    archive_dir: Path | None = None

    @classmethod
    def load(cls, data_dir: Path | None = None, db_path: Path | None = None) -> "DidWhatConfig":
        resolved_dir = data_dir or get_app_data_dir()
        resolved_db = db_path or (resolved_dir / "didwhat.db" if data_dir else get_default_db_path())
        cfg = cls(data_dir=resolved_dir, db_path=resolved_db)

        toml_path = resolved_dir / "config.toml"
        if toml_path.is_file():
            try:
                raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
                for section in ("reports", "server", "sources", "archive"):
                    if section in raw and not isinstance(raw[section], dict):
                        raise ValueError(f"[{section}] must be a TOML table")
                cfg.report_settings = raw.get("reports", {})
                archive = raw.get("archive", {})
                if isinstance(archive, dict) and archive.get("dir") is not None:
                    raw_archive_dir = archive.get("dir")
                    if not isinstance(raw_archive_dir, str) or not raw_archive_dir.strip():
                        raise ValueError("archive.dir must be a non-empty string")
                    archive_path = Path(raw_archive_dir.strip()).expanduser()
                    cfg.archive_dir = (
                        archive_path
                        if archive_path.is_absolute()
                        else (resolved_dir / archive_path)
                    )
                server = raw.get("server") or {}
                if isinstance(server, dict):
                    host = server.get("host", cfg.host)
                    if not isinstance(host, str) or not host.strip():
                        raise ValueError("server.host must be a nonempty host name or address")
                    port = server.get("port", cfg.port)
                    if not (type(port) is int or isinstance(port, str) and port.strip().isdigit()) or not 1 <= int(port) <= 65535:
                        raise ValueError("server.port must be an integer from 1 to 65535")
                    cfg.host, cfg.port = host.strip(), int(port)
                sources = raw.get("sources") or {}
                if isinstance(sources, dict):
                    disabled = sources.get("disabled", [])
                    if not isinstance(disabled, list) or any(not isinstance(x, str) for x in disabled):
                        raise ValueError("sources.disabled must be a list of source names")
                    cfg.disabled_sources = {str(x) for x in disabled}
                    overrides = sources.get("overrides", {})
                    if not isinstance(overrides, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in overrides.items()):
                        raise ValueError("sources.overrides must map source names to paths")
                    if isinstance(overrides, dict):
                        cfg.source_overrides = {str(k): str(v) for k, v in overrides.items()}
                    extra = sources.get("extra_codex_homes", [])
                    if not isinstance(extra, list) or any(not isinstance(x, dict) for x in extra):
                        raise ValueError("sources.extra_codex_homes must be a list of tables")
                    if isinstance(extra, list):
                        cfg.extra_codex_homes = [x for x in extra if isinstance(x, dict)]
            except (OSError, UnicodeError, tomllib.TOMLDecodeError, TypeError, ValueError) as exc:
                raise ValueError(f"Invalid DidWhat configuration at {toml_path}: {exc}") from exc
        return cfg


def _resolve_norm_key(p: Path) -> str:
    try:
        resolved = p.expanduser().resolve()
    except Exception:
        resolved = p.expanduser()
    s = str(resolved)
    return s.lower() if platform.system() == "Windows" else s


def _discover_cockpit_codex_instances(home: Path) -> list[tuple[str, Path]]:
    """Auto-discover multi-instance Codex homes managed by Cockpit Tools (if installed)."""
    found: dict[str, tuple[str, Path]] = {}
    for cockpit_dir_name in (".antigravity_cockpit", ".cockpit_tools"):
        meta_file = home / cockpit_dir_name / "codex_instances.json"
        if not meta_file.is_file():
            continue
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
            instances = data.get("instances") if isinstance(data, dict) else data
            if not isinstance(instances, list):
                continue
            for inst in instances:
                if not isinstance(inst, dict):
                    continue
                user_dir = inst.get("userDataDir")
                if not user_dir:
                    continue
                p = Path(str(user_dir)).expanduser()
                norm_key = _resolve_norm_key(p)
                name = str(inst.get("name") or p.name).strip() or p.name
                if norm_key not in found:
                    found[norm_key] = (name, p)
        except Exception:
            continue

    # Fallback: scan instances/codex/* if metadata file is missing or incomplete
    for cockpit_dir_name in (".antigravity_cockpit", ".cockpit_tools"):
        inst_root = home / cockpit_dir_name / "instances" / "codex"
        if not inst_root.is_dir():
            continue
        try:
            for sub in inst_root.iterdir():
                if not sub.is_dir():
                    continue
                norm_key = _resolve_norm_key(sub)
                if norm_key not in found and ((sub / "sessions").is_dir() or any((sub / n).is_file() for n in ("state_5.sqlite", "state_4.sqlite", "state.sqlite"))):
                    found[norm_key] = (sub.name, sub)
        except Exception:
            continue

    return list(found.values())


def discover_sources(config: DidWhatConfig | None = None, home: Path | None = None) -> list[SourceDescriptor]:
    """Cross-platform auto-discovery delegated to the declarative harness registry."""
    from didwhat.harness_registry import discover_sources as _discover_sources

    return _discover_sources(config, home=home)


def get_archive_dir(config: DidWhatConfig) -> Path:
    if config.archive_dir is not None:
        return (
            config.archive_dir
            if isinstance(config.archive_dir, Path)
            else Path(config.archive_dir)
        )
    return Path(config.data_dir) / "archive"


_BARE_TOML_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(key: str) -> str:
    text = str(key)
    return (
        text
        if _BARE_TOML_KEY.match(text)
        else json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")
    )


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = ", ".join(
            f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items()
        )
        return "{ " + items + " }"
    raise ValueError(f"Unsupported TOML value type: {type(value).__name__}")


def _is_array_of_tables(value: Any) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, dict) for item in value)
    )


def _emit_toml_table(lines: list[str], table: dict[str, Any], path: list[str]) -> None:
    scalar_items: list[tuple[str, Any]] = []
    table_items: list[tuple[str, dict[str, Any]]] = []
    array_table_items: list[tuple[str, list[dict[str, Any]]]] = []
    for key, value in table.items():
        if isinstance(value, dict):
            table_items.append((key, value))
        elif _is_array_of_tables(value):
            array_table_items.append((key, value))
        else:
            scalar_items.append((key, value))
    for key, value in scalar_items:
        lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    for key, value in table_items:
        child_path = path + [key]
        if lines and lines[-1] != "":
            lines.append("")
        header = ".".join(_toml_key(part) for part in child_path)
        lines.append(f"[{header}]")
        _emit_toml_table(lines, value, child_path)
    for key, values in array_table_items:
        child_path = path + [key]
        header = ".".join(_toml_key(part) for part in child_path)
        for item in values:
            if lines and lines[-1] != "":
                lines.append("")
            lines.append(f"[[{header}]]")
            _emit_toml_table(lines, item, child_path)


def _dump_toml(data: dict[str, Any]) -> str:
    lines: list[str] = []
    _emit_toml_table(lines, data, [])
    return "\n".join(lines) + ("\n" if lines else "")


def _canonical_source(config: DidWhatConfig, source_key: str) -> tuple[str, str]:
    raw_key = str(source_key).strip()
    if not raw_key:
        raise ValueError("source_key must not be empty")
    discovered = discover_sources(config)
    exact = next((desc for desc in discovered if desc.key == raw_key), None)
    if exact is None:
        exact = next(
            (desc for desc in discovered if desc.key.casefold() == raw_key.casefold()),
            None,
        )
    if exact is not None:
        if not exact.adapted:
            raise ValueError(
                f"Source '{exact.key}' is not adapted; it cannot be enabled or toggled"
            )
        return exact.key, exact.tool
    tool_match = next(
        (
            desc
            for desc in discovered
            if desc.adapted and desc.tool.casefold() == raw_key.casefold()
        ),
        None,
    )
    if tool_match is not None:
        return tool_match.tool, tool_match.tool
    from didwhat.harness_registry import HARNESS_SPECS

    catalog = next(
        (
            spec
            for spec in HARNESS_SPECS
            if not spec.adapted
            and (
                spec.key.casefold() == raw_key.casefold()
                or spec.tool.casefold() == raw_key.casefold()
            )
        ),
        None,
    )
    if catalog is not None:
        raise ValueError(
            f"Source '{catalog.key}' is not adapted; it cannot be enabled or toggled"
        )
    raise ValueError(f"Unknown source: {source_key}")


def set_source_enabled(config: DidWhatConfig, source_key: str, enabled: bool) -> DidWhatConfig:
    canonical_key, parent_tool = _canonical_source(config, source_key)
    canonical_key = canonical_key.lower()
    parent_tool = parent_tool.lower()
    normalized_disabled = {str(item).lower() for item in config.disabled_sources}
    if enabled and ":" in canonical_key and parent_tool in normalized_disabled:
        raise ValueError(
            f"Cannot enable '{canonical_key}' while parent tool '{parent_tool}' is disabled; "
            f"enable '{parent_tool}' first"
        )

    toml_path = Path(config.data_dir) / "config.toml"
    raw: dict[str, Any] = {}
    if toml_path.is_file():
        try:
            raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
            raise ValueError(f"Invalid DidWhat configuration at {toml_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid DidWhat configuration at {toml_path}: root must be a table")
    sources_table = raw.get("sources")
    if sources_table is None:
        sources_table = {}
    elif not isinstance(sources_table, dict):
        raise ValueError(
            f"Invalid DidWhat configuration at {toml_path}: [sources] must be a TOML table"
        )

    disabled = set(normalized_disabled)
    existing_disabled = sources_table.get("disabled")
    if existing_disabled is not None:
        if not isinstance(existing_disabled, list) or any(
            not isinstance(item, str) for item in existing_disabled
        ):
            raise ValueError(
                f"Invalid DidWhat configuration at {toml_path}: "
                "sources.disabled must be a list of source names"
            )
        disabled.update(str(item).lower() for item in existing_disabled)
    if enabled and ":" in canonical_key and parent_tool in disabled:
        raise ValueError(
            f"Cannot enable '{canonical_key}' while parent tool '{parent_tool}' is disabled; "
            f"enable '{parent_tool}' first"
        )
    if enabled:
        disabled = {item for item in disabled if item != canonical_key}
    else:
        disabled.add(canonical_key)
    sources_table["disabled"] = sorted(disabled)
    raw["sources"] = sources_table

    serialized = _dump_toml(raw)
    try:
        parsed = tomllib.loads(serialized)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Failed to serialize configuration: {exc}") from exc
    parsed_sources = parsed.get("sources")
    if not isinstance(parsed_sources, dict) or parsed_sources.get(
        "disabled"
    ) != sorted(disabled):
        raise ValueError("Serialized configuration failed round-trip validation")

    toml_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".config.", suffix=".toml.tmp", dir=str(toml_path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
        os.replace(temp_path, toml_path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return DidWhatConfig.load(data_dir=config.data_dir, db_path=config.db_path)
