from __future__ import annotations

import json
import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from didwhat.models import SourceDescriptor


@dataclass(frozen=True)
class HarnessSpec:
    """Declarative description of a harness data source and its on-disk layout."""

    key: str
    tool: str
    instance_name: str
    display_name: str
    adapted: bool = True
    default_paths: tuple[str, ...] = ()
    probe: str = "any"
    env_var: str = ""
    unsupported_reason: str = ""
    detected_reason: str = "Found {label} {kind}"


HARNESS_SPECS: tuple[HarnessSpec, ...] = (
    # Adapted harnesses (existing keys preserved exactly)
    HarnessSpec(
        "codex:default",
        "codex",
        "default",
        "Codex (Default)",
        default_paths=("~/.codex",),
        probe="codex",
    ),
    HarnessSpec(
        "codex:env",
        "codex",
        "env",
        "Codex (CODEX_HOME)",
        default_paths=("$CODEX_HOME",),
        probe="codex",
        env_var="CODEX_HOME",
    ),
    HarnessSpec(
        "opencode",
        "opencode",
        "default",
        "OpenCode",
        default_paths=("~/.local/share/opencode", "$XDG_DATA_HOME/opencode"),
        probe="opencode",
        env_var="XDG_DATA_HOME",
        unsupported_reason="Legacy OpenCode JSON storage is not supported",
    ),
    HarnessSpec(
        "zcode",
        "zcode",
        "default",
        "zCode",
        default_paths=("~/.zcode",),
        probe="zcode",
    ),
    HarnessSpec(
        "dsh",
        "dsh",
        "default",
        "DSH",
        default_paths=("~/.dsh",),
        probe="dsh",
    ),
    HarnessSpec(
        "pi",
        "pi",
        "default",
        "Pi",
        default_paths=("~/.pi/agent",),
        probe="pi",
        env_var="PI_CODING_AGENT_DIR",
    ),
    HarnessSpec(
        "agy",
        "agy",
        "default",
        "Antigravity CLI (agy)",
        default_paths=("~/.gemini/antigravity-cli",),
        probe="agy",
        unsupported_reason="Brain artifacts without conversation databases provide no session evidence",
    ),
    HarnessSpec(
        "agy:app",
        "agy",
        "app",
        "Antigravity App",
        default_paths=("~/.gemini/antigravity",),
        probe="agy_app",
        unsupported_reason="Brain artifacts without conversation databases provide no session evidence",
    ),
    HarnessSpec(
        "claude",
        "claude",
        "default",
        "Claude Code",
        default_paths=("~/.claude",),
        probe="claude",
        env_var="CLAUDE_CONFIG_DIR",
    ),
    HarnessSpec(
        "orca",
        "orca",
        "default",
        "Orca",
        default_paths=("<roaming>/orca",),
        probe="orca",
        unsupported_reason="Orchestration-only storage has no supported session journal",
    ),
    # Catalog of detected but not-yet-adapted tools (emitted only when present on disk)
    HarnessSpec(
        "kimi",
        "kimi",
        "default",
        "Kimi",
        adapted=False,
        default_paths=("~/.kimi",),
    ),
    HarnessSpec(
        "cursor",
        "cursor",
        "default",
        "Cursor",
        adapted=False,
        default_paths=("~/.cursor",),
    ),
    HarnessSpec(
        "windsurf",
        "windsurf",
        "default",
        "Windsurf",
        adapted=False,
        default_paths=("~/.codeium/windsurf", "<roaming>/Windsurf"),
    ),
    HarnessSpec(
        "cline",
        "cline",
        "default",
        "Cline",
        adapted=False,
        default_paths=(
            "<roaming>/Code/User/globalStorage/saoudrizwan.claude-dev",
            "<roaming>/Code - Insiders/User/globalStorage/saoudrizwan.claude-dev",
            "<roaming>/VSCodium/User/globalStorage/saoudrizwan.claude-dev",
            "<roaming>/vscode/globalStorage/saoudrizwan.claude-dev",
            "~/.cline",
        ),
    ),
    HarnessSpec(
        "roo",
        "roo",
        "default",
        "Roo Code",
        adapted=False,
        default_paths=(
            "<roaming>/Code/User/globalStorage/rooveterinaryinc.roo-cline",
            "<roaming>/Code - Insiders/User/globalStorage/rooveterinaryinc.roo-cline",
            "<roaming>/VSCodium/User/globalStorage/rooveterinaryinc.roo-cline",
            "<roaming>/vscode/globalStorage/rooveterinaryinc.roo-cline",
            "~/.roo",
        ),
    ),
    HarnessSpec(
        "gemini-cli",
        "gemini-cli",
        "default",
        "Gemini CLI",
        adapted=False,
        default_paths=("~/.gemini/tmp", "~/.gemini/chats"),
    ),
    HarnessSpec(
        "aider",
        "aider",
        "default",
        "Aider",
        adapted=False,
        default_paths=("~/.aider", "~/.aider.conf.yml"),
    ),
    HarnessSpec(
        "zed",
        "zed",
        "default",
        "Zed",
        adapted=False,
        default_paths=("<local>/Zed", "<roaming>/Zed"),
    ),
    HarnessSpec(
        "kiro",
        "kiro",
        "default",
        "Kiro",
        adapted=False,
        default_paths=("~/.kiro",),
    ),
    HarnessSpec(
        "codebuddy",
        "codebuddy",
        "default",
        "CodeBuddy",
        adapted=False,
        default_paths=("~/.codebuddy",),
    ),
    HarnessSpec(
        "qoder",
        "qoder",
        "default",
        "Qoder",
        adapted=False,
        default_paths=("~/.qoder",),
    ),
    HarnessSpec(
        "trae",
        "trae",
        "default",
        "Trae",
        adapted=False,
        default_paths=("~/.trae", "<roaming>/Trae", "<roaming>/Trae CN"),
    ),
    HarnessSpec(
        "workbuddy",
        "workbuddy",
        "default",
        "WorkBuddy",
        adapted=False,
        default_paths=("~/.workbuddy",),
    ),
    HarnessSpec(
        "grok-cli",
        "grok-cli",
        "default",
        "Grok CLI",
        adapted=False,
        default_paths=("~/.grok",),
    ),
    HarnessSpec(
        "copilot-cli",
        "copilot-cli",
        "default",
        "GitHub Copilot CLI",
        adapted=False,
        default_paths=("~/.copilot",),
    ),
)

__all__ = ["HarnessSpec", "HARNESS_SPECS", "discover_sources"]


def _platform_roaming_dir(app_name: str, home: Path) -> Path:
    sys_name = platform.system()
    if sys_name == "Windows":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
        return base / app_name
    if sys_name == "Darwin":
        return home / "Library" / "Application Support" / app_name
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else home / ".config"
    return base / app_name


def _platform_local_app_dir(app_name: str, home: Path) -> Path:
    sys_name = platform.system()
    if sys_name == "Windows":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else home / "AppData" / "Local"
        return base / app_name
    if sys_name == "Darwin":
        return home / "Library" / "Application Support" / app_name
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else home / ".local" / "share"
    return base / app_name


def _platform_local_share_dir(app_name: str, home: Path) -> Path:
    # OpenCode uses ~/.local/share/opencode across Windows/macOS/Linux as primary.
    sys_name = platform.system()
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg).expanduser() / app_name
    cand = home / ".local" / "share" / app_name
    if cand.exists() or sys_name != "Darwin":
        return cand
    return home / "Library" / "Application Support" / app_name


def _resolve_norm_key(path: Path) -> str:
    try:
        resolved = path.expanduser().resolve()
    except Exception:
        resolved = path.expanduser()
    value = str(resolved)
    return value.lower() if platform.system() == "Windows" else value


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
                path = Path(str(user_dir)).expanduser()
                norm_key = _resolve_norm_key(path)
                name = str(inst.get("name") or path.name).strip() or path.name
                if norm_key not in found:
                    found[norm_key] = (name, path)
        except Exception:
            continue

    for cockpit_dir_name in (".antigravity_cockpit", ".cockpit_tools"):
        inst_root = home / cockpit_dir_name / "instances" / "codex"
        if not inst_root.is_dir():
            continue
        try:
            for sub in inst_root.iterdir():
                if not sub.is_dir():
                    continue
                norm_key = _resolve_norm_key(sub)
                if norm_key not in found and (
                    (sub / "sessions").is_dir()
                    or any(
                        (sub / name).is_file()
                        for name in ("state_5.sqlite", "state_4.sqlite", "state.sqlite")
                    )
                ):
                    found[norm_key] = (sub.name, sub)
        except Exception:
            continue

    return list(found.values())


def _discover_codex_sources(
    config: Any,
    home: Path,
    disabled: set[str],
    specs: dict[str, HarnessSpec],
) -> list[SourceDescriptor]:
    overrides = getattr(config, "source_overrides", {}) or {}
    sources: list[SourceDescriptor] = []
    seen_codex_paths: set[str] = set()
    default_spec = specs.get("codex:default")
    default_display = default_spec.display_name if default_spec else "Codex (Default)"

    def add_codex(instance_name: str, path: Path, display_name: str) -> None:
        norm_key = _resolve_norm_key(path)
        if norm_key in seen_codex_paths:
            return
        seen_codex_paths.add(norm_key)
        key = f"codex:{instance_name}"
        extra: dict[str, Any] = {}
        try:
            exists = path.is_dir() and (
                (path / "sessions").is_dir()
                or any(
                    (path / name).is_file()
                    for name in ("state_5.sqlite", "state_4.sqlite", "state.sqlite")
                )
                or (path / "archived_sessions").is_dir()
            )
        except OSError as exc:
            exists = False
            extra["access_error"] = str(exc)
        sources.append(
            SourceDescriptor(
                key=key,
                tool="codex",
                instance_name=instance_name,
                display_name=display_name,
                path=str(path),
                exists=exists,
                enabled=(key not in disabled and "codex" not in disabled),
                extra=extra,
                adapted=True,
                status_hint="",
                detected_reason="",
            )
        )

    default_codex = (
        Path(overrides["codex:default"]).expanduser()
        if "codex:default" in overrides
        else (home / ".codex")
    )
    add_codex("default", default_codex, default_display)

    env_codex = os.environ.get("CODEX_HOME")
    if env_codex:
        env_path = Path(env_codex).expanduser()
        if _resolve_norm_key(env_path) != _resolve_norm_key(default_codex):
            add_codex("env", env_path, f"Codex (CODEX_HOME: {env_path.name})")

    for inst_name, inst_path in _discover_cockpit_codex_instances(home):
        add_codex(inst_name, inst_path, f"Codex ({inst_name})")

    for idx, extra in enumerate(getattr(config, "extra_codex_homes", []) or []):
        extra_path = extra.get("path")
        if extra_path:
            extra_name = str(extra.get("name") or f"custom-{idx + 1}")
            add_codex(
                extra_name,
                Path(str(extra_path)).expanduser(),
                f"Codex ({extra_name})",
            )

    return sources


def _default_adapted_path(spec: HarnessSpec, home: Path) -> Path:
    if spec.key == "opencode":
        return _platform_local_share_dir("opencode", home)
    if spec.key == "zcode":
        return home / ".zcode"
    if spec.key == "dsh":
        return home / ".dsh"
    if spec.key == "pi":
        env_pi = os.environ.get("PI_CODING_AGENT_DIR")
        return Path(env_pi).expanduser() if env_pi else home / ".pi" / "agent"
    if spec.key == "agy":
        return home / ".gemini" / "antigravity-cli"
    if spec.key == "agy:app":
        return home / ".gemini" / "antigravity"
    if spec.key == "claude":
        env_claude = os.environ.get("CLAUDE_CONFIG_DIR")
        return Path(env_claude).expanduser() if env_claude else home / ".claude"
    if spec.key == "orca":
        return _platform_roaming_dir("orca", home)
    return home / spec.key


def _discover_adapted_spec(
    spec: HarnessSpec,
    config: Any,
    home: Path,
    disabled: set[str],
) -> SourceDescriptor:
    overrides = getattr(config, "source_overrides", {}) or {}
    path = (
        Path(overrides[spec.key]).expanduser()
        if spec.key in overrides
        else _default_adapted_path(spec, home)
    )
    extra: dict[str, Any] = {}

    try:
        if spec.key == "opencode":
            exists = (path / "opencode.db").is_file()
            if not exists and (path / "storage").is_dir():
                extra["unsupported_reason"] = spec.unsupported_reason
        elif spec.key == "zcode":
            exists = (path / "cli" / "db" / "db.sqlite").is_file()
        elif spec.key == "dsh":
            exists = (path / "sessions").is_dir() or (
                path / "storages" / "session_projcache"
            ).is_dir()
        elif spec.key == "pi":
            exists = (path / "sessions").is_dir()
        elif spec.key in {"agy", "agy:app"}:
            exists = (path / "conversations").is_dir()
            if not exists and (path / "brain").is_dir():
                extra["unsupported_reason"] = spec.unsupported_reason
        elif spec.key == "claude":
            exists = (path / "projects").is_dir()
        elif spec.key == "orca":
            exists = (path / "agent-session-domain.db").is_file()
            if not exists and (path / "orchestration.db").is_file():
                extra["unsupported_reason"] = spec.unsupported_reason
        else:
            exists = path.exists()
    except OSError as exc:
        exists = False
        extra.pop("unsupported_reason", None)
        extra["access_error"] = str(exc)

    status_hint = (
        "unsupported"
        if not exists and extra.get("unsupported_reason")
        else ""
    )
    return SourceDescriptor(
        key=spec.key,
        tool=spec.tool,
        instance_name=spec.instance_name,
        display_name=spec.display_name,
        path=str(path),
        exists=exists,
        enabled=(spec.key not in disabled and spec.tool not in disabled),
        extra=extra,
        adapted=True,
        status_hint=status_hint,
        detected_reason="",
    )


def _expand_catalog_path(token: str, home: Path) -> Path:
    if token == "~":
        return home
    if token.startswith("~/"):
        return home / token[2:]
    if token.startswith("<roaming>/"):
        rest = token[len("<roaming>/") :]
        parts = rest.split("/")
        base = _platform_roaming_dir(parts[0], home)
        return base.joinpath(*parts[1:]) if len(parts) > 1 else base
    if token.startswith("<local>/"):
        rest = token[len("<local>/") :]
        parts = rest.split("/")
        base = _platform_local_app_dir(parts[0], home)
        return base.joinpath(*parts[1:]) if len(parts) > 1 else base
    return Path(token).expanduser()


def _catalog_label(token: str) -> str:
    return token.replace("<roaming>", "roaming").replace("<local>", "local")


def _discover_catalog_sources(config: Any, home: Path) -> list[SourceDescriptor]:
    overrides = getattr(config, "source_overrides", {}) or {}
    sources: list[SourceDescriptor] = []
    for spec in HARNESS_SPECS:
        if spec.adapted:
            continue
        if spec.key in overrides:
            path = Path(overrides[spec.key]).expanduser()
            candidates = [(path, f"sources.overrides[{spec.key!r}]", True)]
        else:
            candidates = [
                (_expand_catalog_path(token, home), _catalog_label(token), False)
                for token in spec.default_paths
            ]
        detected = None
        for item in candidates:
            try:
                candidate_exists = item[0].exists()
            except OSError:
                continue
            if candidate_exists:
                detected = item
                break
        if detected is None:
            continue
        path, label, from_override = detected
        try:
            kind = (
                "directory"
                if path.is_dir()
                else "file"
                if path.is_file()
                else "path"
            )
        except OSError:
            continue
        if from_override:
            reason = (
                f"Found {spec.display_name} data at {path} "
                f"(configured in sources.overrides['{spec.key}'])"
            )
        else:
            reason = f"Found {label} {kind}"
        sources.append(
            SourceDescriptor(
                key=spec.key,
                tool=spec.tool,
                instance_name="default",
                display_name=spec.display_name,
                path=str(path),
                exists=True,
                enabled=False,
                extra={},
                adapted=False,
                status_hint="detected_unadapted",
                detected_reason=reason,
            )
        )
    return sources


def discover_sources(config: Any = None, home: Path | None = None) -> list[SourceDescriptor]:
    """Cross-platform auto-discovery of adapted harnesses and detected unadapted tools."""
    if config is None:
        from didwhat.config import DidWhatConfig

        config = DidWhatConfig.load()
    resolved_home = Path(home).expanduser() if home is not None else Path.home()
    disabled = set(getattr(config, "disabled_sources", set()) or set())
    specs_by_key = {spec.key: spec for spec in HARNESS_SPECS}
    sources: list[SourceDescriptor] = []
    sources.extend(_discover_codex_sources(config, resolved_home, disabled, specs_by_key))
    for spec in HARNESS_SPECS:
        if not spec.adapted or spec.tool == "codex":
            continue
        sources.append(
            _discover_adapted_spec(spec, config, resolved_home, disabled)
        )
    sources.extend(_discover_catalog_sources(config, resolved_home))
    return sources
