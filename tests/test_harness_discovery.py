from __future__ import annotations

import dataclasses
import json
import tomllib
from pathlib import Path

import pytest

from didwhat.adapters import ADAPTER_REGISTRY, create_adapter
from didwhat.adapters.agy import AgyAdapter
from didwhat.config import (
    DidWhatConfig,
    _toml_key,
    _toml_value,
    discover_sources,
    get_archive_dir,
    set_source_enabled,
)
from didwhat.harness_registry import HARNESS_SPECS, HarnessSpec
from didwhat.models import SourceDescriptor


ADAPTED_KEYS = {
    "codex:default",
    "opencode",
    "zcode",
    "dsh",
    "pi",
    "agy",
    "agy:app",
    "claude",
    "orca",
}
CATALOG_KEYS = {
    "kimi",
    "cursor",
    "windsurf",
    "cline",
    "roo",
    "gemini-cli",
    "aider",
    "zed",
    "kiro",
    "codebuddy",
    "qoder",
    "trae",
    "workbuddy",
    "grok-cli",
    "copilot-cli",
}
BRAIN_REASON = "Brain artifacts without conversation databases provide no session evidence"


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    user_home = tmp_path / "userhome"
    user_home.mkdir()
    roaming = tmp_path / "roaming"
    roaming.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    xdg_config = tmp_path / "xdg-config"
    xdg_config.mkdir()
    xdg_data = tmp_path / "xdg-data"
    xdg_data.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_config))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    for name in (
        "CODEX_HOME",
        "PI_CODING_AGENT_DIR",
        "CLAUDE_CONFIG_DIR",
        "DIDWHAT_HOME",
        "DIDWHAT_DB",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _toml_string(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _by_key(sources: list[SourceDescriptor]) -> dict[str, SourceDescriptor]:
    return {source.key: source for source in sources}


def test_registry_exports_and_adapter_contract(tmp_path):
    assert dataclasses.is_dataclass(HarnessSpec)
    assert HARNESS_SPECS
    assert all(isinstance(spec, HarnessSpec) for spec in HARNESS_SPECS)
    adapted_keys = {spec.key for spec in HARNESS_SPECS if spec.adapted}
    catalog_keys = {spec.key for spec in HARNESS_SPECS if not spec.adapted}
    assert ADAPTED_KEYS <= adapted_keys
    assert {"codex:env", "codex:default"} <= adapted_keys
    assert catalog_keys == CATALOG_KEYS
    assert ADAPTER_REGISTRY["agy"] is AgyAdapter

    unadapted = SourceDescriptor(
        key="cursor",
        tool="cursor",
        instance_name="default",
        display_name="Cursor",
        path=str(tmp_path),
        exists=True,
        enabled=False,
        adapted=False,
        status_hint="detected_unadapted",
        detected_reason="Found cursor",
    )
    assert create_adapter(unadapted) is None
    assert unadapted.detected_reason == "Found cursor"
    assert SourceDescriptor("x", "x", "default", "X", str(tmp_path), False).adapted is True


def test_all_adapted_tools_keep_exact_keys_and_detect_storage(
    isolated_env, tmp_path, monkeypatch
):
    home = tmp_path / "home"
    home.mkdir()

    codex_default = tmp_path / "codex-default"
    codex_default.mkdir()
    (codex_default / "state_4.sqlite").touch()
    codex_env = tmp_path / "codex-env"
    codex_env.mkdir()
    (codex_env / "sessions").mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_env))
    cockpit = home / ".antigravity_cockpit" / "instances" / "codex" / "cockpit-work"
    (cockpit / "sessions").mkdir(parents=True)
    codex_extra = tmp_path / "codex-extra"
    codex_extra.mkdir()
    (codex_extra / "sessions").mkdir()

    roots = {
        "codex:default": codex_default,
        "opencode": tmp_path / "opencode",
        "zcode": tmp_path / "zcode",
        "dsh": tmp_path / "dsh",
        "pi": tmp_path / "pi",
        "agy": tmp_path / "agy",
        "agy:app": tmp_path / "agy-app",
        "claude": tmp_path / "claude",
        "orca": tmp_path / "orca",
    }
    (roots["opencode"]).mkdir()
    (roots["opencode"] / "opencode.db").touch()
    (roots["zcode"] / "cli" / "db").mkdir(parents=True)
    (roots["zcode"] / "cli" / "db" / "db.sqlite").touch()
    (roots["dsh"] / "sessions").mkdir(parents=True)
    (roots["pi"] / "sessions").mkdir(parents=True)
    (roots["agy"] / "conversations").mkdir(parents=True)
    (roots["agy:app"] / "conversations").mkdir(parents=True)
    (roots["claude"] / "projects").mkdir(parents=True)
    roots["orca"].mkdir()
    (roots["orca"] / "agent-session-domain.db").touch()

    cfg = DidWhatConfig(
        source_overrides={key: str(path) for key, path in roots.items()},
        extra_codex_homes=[{"name": "extra", "path": str(codex_extra)}],
    )
    sources = _by_key(discover_sources(cfg, home=home))
    expected_codex = {"codex:default", "codex:env", "codex:cockpit-work", "codex:extra"}
    expected = (ADAPTED_KEYS - {"codex:default"}) | expected_codex
    assert expected <= set(sources)
    for key in expected:
        descriptor = sources[key]
        assert descriptor.exists is True, key
        assert descriptor.enabled is True, key
        assert descriptor.adapted is True, key
        assert descriptor.status_hint == "", key
        assert descriptor.detected_reason == "", key
    assert sources["agy"].display_name == "Antigravity CLI (agy)"
    assert sources["agy"].tool == "agy"
    assert sources["agy:app"].display_name == "Antigravity App"
    assert sources["agy:app"].tool == "agy"
    assert sources["agy:app"].instance_name == "app"
    assert sources["codex:env"].path == str(codex_env)


def test_agy_app_default_path_and_brain_only_hint(isolated_env, tmp_path):
    home = tmp_path / "home-conversations"
    (home / ".gemini" / "antigravity" / "conversations").mkdir(parents=True)
    cfg = DidWhatConfig()
    sources = _by_key(discover_sources(cfg, home=home))
    app = sources["agy:app"]
    assert app.path == str(home / ".gemini" / "antigravity")
    assert app.exists is True
    assert app.extra == {}
    assert app.status_hint == ""

    brain_home = tmp_path / "home-brain"
    (brain_home / ".gemini" / "antigravity" / "brain").mkdir(parents=True)
    sources = _by_key(discover_sources(cfg, home=brain_home))
    app = sources["agy:app"]
    assert app.exists is False
    assert app.extra["unsupported_reason"] == BRAIN_REASON
    assert app.status_hint == "unsupported"
    assert app.enabled is True


def test_unsupported_hints_for_existing_adapted_sources(isolated_env, tmp_path):
    opencode = tmp_path / "opencode-legacy"
    (opencode / "storage").mkdir(parents=True)
    agy = tmp_path / "agy-brain"
    (agy / "brain").mkdir(parents=True)
    orca = tmp_path / "orca-orchestration"
    orca.mkdir()
    (orca / "orchestration.db").touch()
    cfg = DidWhatConfig(
        source_overrides={
            "opencode": str(opencode),
            "agy": str(agy),
            "orca": str(orca),
        }
    )
    sources = _by_key(discover_sources(cfg, home=tmp_path / "home"))
    for key in ("opencode", "agy", "orca"):
        assert sources[key].exists is False
        assert sources[key].extra["unsupported_reason"]
        assert sources[key].status_hint == "unsupported"


def test_unadapted_catalog_is_omitted_when_absent(isolated_env, tmp_path):
    home = tmp_path / "empty-home"
    home.mkdir()
    sources = discover_sources(DidWhatConfig(), home=home)
    keys = {source.key for source in sources}
    assert CATALOG_KEYS.isdisjoint(keys)
    assert ADAPTED_KEYS <= keys
    assert all(source.adapted for source in sources)


def test_unadapted_catalog_emitted_only_when_detected(isolated_env, tmp_path):
    home = tmp_path / "catalog-home"
    home.mkdir()
    override_root = tmp_path / "catalog"
    overrides: dict[str, str] = {}
    for key in sorted(CATALOG_KEYS):
        path = override_root / key
        path.mkdir(parents=True)
        overrides[key] = str(path)
    cfg = DidWhatConfig(source_overrides=overrides)
    sources = _by_key(discover_sources(cfg, home=home))
    assert CATALOG_KEYS <= set(sources)
    for key in CATALOG_KEYS:
        descriptor = sources[key]
        assert descriptor.key == key
        assert descriptor.tool == key
        assert descriptor.instance_name == "default"
        assert descriptor.path == str(override_root / key)
        assert descriptor.exists is True
        assert descriptor.enabled is False
        assert descriptor.adapted is False
        assert descriptor.status_hint == "detected_unadapted"
        assert descriptor.detected_reason
        assert "sources.overrides" in descriptor.detected_reason

    missing_cfg = DidWhatConfig(
        source_overrides={"cursor": str(tmp_path / "does-not-exist")}
    )
    missing = _by_key(discover_sources(missing_cfg, home=home))
    assert "cursor" not in missing


def test_unadapted_catalog_default_home_detection(isolated_env, tmp_path):
    home = tmp_path / "default-home"
    home.mkdir()
    (home / ".cursor").mkdir()
    (home / ".kimi").mkdir()
    (home / ".codeium" / "windsurf").mkdir(parents=True)
    (home / ".cline").mkdir()
    (home / ".roo").mkdir()
    (home / ".gemini" / "tmp").mkdir(parents=True)
    (home / ".aider.conf.yml").write_text("model: test\n", encoding="utf-8")
    (home / ".kiro").mkdir()
    (home / ".codebuddy").mkdir()
    (home / ".qoder").mkdir()
    (home / ".trae").mkdir()
    (home / ".workbuddy").mkdir()
    (home / ".grok").mkdir()
    (home / ".copilot").mkdir()
    cfg = DidWhatConfig(source_overrides={"zed": str(tmp_path / "zed-data")})
    (tmp_path / "zed-data").mkdir()

    sources = _by_key(discover_sources(cfg, home=home))
    expected = CATALOG_KEYS
    assert expected <= set(sources)
    assert sources["cursor"].path == str(home / ".cursor")
    assert "~/.cursor" in sources["cursor"].detected_reason
    assert sources["aider"].path == str(home / ".aider.conf.yml")
    assert "file" in sources["aider"].detected_reason
    assert all(sources[key].status_hint == "detected_unadapted" for key in expected)


def test_adapted_enabled_defaults_and_disabled_keys(isolated_env, tmp_path):
    home = tmp_path / "disabled-home"
    home.mkdir()
    sources = _by_key(discover_sources(DidWhatConfig(), home=home))
    for key in ADAPTED_KEYS:
        assert sources[key].enabled is True

    sources = _by_key(
        discover_sources(DidWhatConfig(disabled_sources={"opencode"}), home=home)
    )
    assert sources["opencode"].enabled is False
    assert sources["zcode"].enabled is True

    sources = _by_key(discover_sources(DidWhatConfig(disabled_sources={"codex"}), home=home))
    assert sources["codex:default"].enabled is False

    sources = _by_key(discover_sources(DidWhatConfig(disabled_sources={"agy"}), home=home))
    assert sources["agy"].enabled is False
    assert sources["agy:app"].enabled is False

    sources = _by_key(
        discover_sources(DidWhatConfig(disabled_sources={"agy:app"}), home=home)
    )
    assert sources["agy"].enabled is True
    assert sources["agy:app"].enabled is False


def test_archive_config_loading_validation_and_default(isolated_env, tmp_path):
    relative_dir = tmp_path / "relative"
    relative_dir.mkdir()
    (relative_dir / "config.toml").write_text(
        '[archive]\ndir = "backups/archive"\n', encoding="utf-8"
    )
    cfg = DidWhatConfig.load(data_dir=relative_dir)
    assert cfg.archive_dir == relative_dir / "backups" / "archive"
    assert get_archive_dir(cfg) == relative_dir / "backups" / "archive"

    absolute_dir = tmp_path / "absolute"
    absolute_dir.mkdir()
    target = tmp_path / "elsewhere" / "archive"
    absolute_value = str(target).replace("\\", "/")
    (absolute_dir / "config.toml").write_text(
        f"[archive]\ndir = {_toml_string(absolute_value)}\n", encoding="utf-8"
    )
    cfg_abs = DidWhatConfig.load(data_dir=absolute_dir)
    assert cfg_abs.archive_dir == target
    assert get_archive_dir(cfg_abs) == target

    default_dir = tmp_path / "default-archive"
    default_dir.mkdir()
    cfg_default = DidWhatConfig.load(data_dir=default_dir)
    assert cfg_default.archive_dir is None
    assert get_archive_dir(cfg_default) == default_dir / "archive"

    invalid_texts = [
        '[archive]\ndir = ""\n',
        '[archive]\ndir = "   "\n',
        "[archive]\ndir = 123\n",
        'archive = "not-a-table"\n',
    ]
    for index, text in enumerate(invalid_texts):
        invalid_dir = tmp_path / f"invalid-{index}"
        invalid_dir.mkdir()
        (invalid_dir / "config.toml").write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match="archive"):
            DidWhatConfig.load(data_dir=invalid_dir)


def test_set_source_enabled_atomic_round_trip_preserves_sections(isolated_env, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cursor_path = tmp_path / "cursor-detected"
    cursor_path.mkdir()
    opencode_path = tmp_path / "opencode-override"
    extra_path = tmp_path / "extra-codex"
    extra_path.mkdir()
    config_text = (
        "[server]\n"
        'host = "127.0.0.1"\n'
        "port = 4010\n\n"
        "[reports]\n"
        'range = "week"\n'
        'language = "zh"\n\n'
        "[archive]\n"
        'dir = "archives"\n\n'
        "[sources]\n"
        'disabled = ["zcode"]\n\n'
        "[sources.overrides]\n"
        f'"cursor" = {_toml_string(cursor_path)}\n'
        f'"opencode" = {_toml_string(opencode_path)}\n\n'
        "[[sources.extra_codex_homes]]\n"
        'name = "work"\n'
        f"path = {_toml_string(extra_path)}\n"
    )
    toml_path = data_dir / "config.toml"
    toml_path.write_text(config_text, encoding="utf-8")
    cfg = DidWhatConfig.load(data_dir=data_dir, db_path=data_dir / "index.db")

    updated = set_source_enabled(cfg, "opencode", False)
    assert updated.disabled_sources == {"opencode", "zcode"}
    assert updated.db_path == data_dir / "index.db"
    assert get_archive_dir(updated) == data_dir / "archives"
    raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    assert raw["server"] == {"host": "127.0.0.1", "port": 4010}
    assert raw["reports"] == {"range": "week", "language": "zh"}
    assert raw["archive"] == {"dir": "archives"}
    assert raw["sources"]["disabled"] == ["opencode", "zcode"]
    assert raw["sources"]["overrides"] == {
        "cursor": str(cursor_path),
        "opencode": str(opencode_path),
    }
    assert raw["sources"]["extra_codex_homes"] == [
        {"name": "work", "path": str(extra_path)}
    ]
    assert list(data_dir.glob(".config.*.tmp")) == []

    reenabled = set_source_enabled(updated, "opencode", True)
    assert reenabled.disabled_sources == {"zcode"}
    raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    assert raw["sources"]["disabled"] == ["zcode"]
    assert raw["sources"]["overrides"]["cursor"] == str(cursor_path)
    assert raw["sources"]["extra_codex_homes"][0]["name"] == "work"

    with pytest.raises(ValueError, match="Unknown source"):
        set_source_enabled(cfg, "not-a-source", False)
    with pytest.raises(ValueError, match="not adapted"):
        set_source_enabled(cfg, "cursor", False)


def test_set_source_enabled_parent_guard_and_fresh_config(isolated_env, tmp_path):
    data_dir = tmp_path / "guard-data"
    data_dir.mkdir()
    toml_path = data_dir / "config.toml"
    original = '[sources]\ndisabled = ["agy", "codex"]\n'
    toml_path.write_text(original, encoding="utf-8")
    cfg = DidWhatConfig.load(data_dir=data_dir)

    with pytest.raises(ValueError, match="parent tool 'codex'"):
        set_source_enabled(cfg, "codex:default", True)
    with pytest.raises(ValueError, match="parent tool 'agy'"):
        set_source_enabled(cfg, "agy:app", True)
    assert toml_path.read_text(encoding="utf-8") == original

    enabled_codex = set_source_enabled(cfg, "codex", True)
    assert enabled_codex.disabled_sources == {"agy"}
    assert tomllib.loads(toml_path.read_text(encoding="utf-8"))["sources"][
        "disabled"
    ] == ["agy"]
    disabled_instance = set_source_enabled(enabled_codex, "codex:default", False)
    assert disabled_instance.disabled_sources == {"agy", "codex:default"}

    fresh_dir = tmp_path / "fresh"
    fresh_cfg = DidWhatConfig(data_dir=fresh_dir, db_path=fresh_dir / "db.sqlite")
    fresh_updated = set_source_enabled(fresh_cfg, "pi", False)
    assert fresh_updated.disabled_sources == {"pi"}
    raw = tomllib.loads((fresh_dir / "config.toml").read_text(encoding="utf-8"))
    assert raw["sources"]["disabled"] == ["pi"]
    assert list(fresh_dir.glob(".config.*.tmp")) == []


def test_discovery_survives_inaccessible_paths(isolated_env, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    healthy_root = tmp_path / "healthy"
    healthy_root.mkdir()

    healthy_roots = {
        "codex:default": tmp_path / "codex-default",
        "opencode": tmp_path / "opencode",
        "zcode": tmp_path / "zcode",
        "pi": tmp_path / "pi",
        "agy": tmp_path / "agy",
        "agy:app": tmp_path / "agy-app",
        "claude": tmp_path / "claude",
        "orca": tmp_path / "orca",
    }
    (healthy_roots["codex:default"] / "sessions").mkdir(parents=True)
    healthy_roots["opencode"].mkdir()
    (healthy_roots["opencode"] / "opencode.db").touch()
    (healthy_roots["zcode"] / "cli" / "db").mkdir(parents=True)
    (healthy_roots["zcode"] / "cli" / "db" / "db.sqlite").touch()
    (healthy_roots["pi"] / "sessions").mkdir(parents=True)
    (healthy_roots["agy"] / "conversations").mkdir(parents=True)
    (healthy_roots["agy:app"] / "conversations").mkdir(parents=True)
    (healthy_roots["claude"] / "projects").mkdir(parents=True)
    healthy_roots["orca"].mkdir()
    (healthy_roots["orca"] / "agent-session-domain.db").touch()

    extra_healthy = tmp_path / "codex-extra-healthy"
    (extra_healthy / "sessions").mkdir(parents=True)
    unreachable = tmp_path / "unreachable-share"
    unreachable_key = str(unreachable)
    codex_extra_bad = unreachable / "codex-extra"
    dsh_bad = unreachable / "dsh"
    catalog_bad = unreachable / "kimi"
    catalog_good = tmp_path / "cursor-catalog"
    catalog_good.mkdir()

    original_is_dir = Path.is_dir
    original_is_file = Path.is_file
    original_exists = Path.exists

    def fail_unreachable(original):
        def wrapper(self, *args, **kwargs):
            if str(self).startswith(unreachable_key):
                raise OSError(5, "Input/output error", str(self))
            return original(self, *args, **kwargs)

        return wrapper

    monkeypatch.setattr(Path, "is_dir", fail_unreachable(original_is_dir))
    monkeypatch.setattr(Path, "is_file", fail_unreachable(original_is_file))
    monkeypatch.setattr(Path, "exists", fail_unreachable(original_exists))

    overrides = {key: str(path) for key, path in healthy_roots.items()}
    overrides["dsh"] = str(dsh_bad)
    overrides["cursor"] = str(catalog_good)
    overrides["kimi"] = str(catalog_bad)
    cfg = DidWhatConfig(
        source_overrides=overrides,
        extra_codex_homes=[
            {"name": "healthy-extra", "path": str(extra_healthy)},
            {"name": "bad-extra", "path": str(codex_extra_bad)},
        ],
    )

    sources = _by_key(discover_sources(cfg, home=home))
    for key, descriptor in healthy_roots.items():
        assert key in sources, key
        if key == "dsh":
            continue
        assert sources[key].exists is True, key
        assert "access_error" not in sources[key].extra, key
    assert sources["codex:healthy-extra"].exists is True
    assert sources["dsh"].exists is False
    assert sources["dsh"].extra["access_error"]
    assert sources["codex:bad-extra"].exists is False
    assert sources["codex:bad-extra"].extra["access_error"]
    assert "cursor" in sources
    assert sources["cursor"].exists is True
    assert "kimi" not in sources


def test_set_source_enabled_normalizes_disabled_entries_to_lowercase(
    isolated_env, tmp_path
):
    data_dir = tmp_path / "normalize-data"
    data_dir.mkdir()
    toml_path = data_dir / "config.toml"
    toml_path.write_text(
        '[sources]\ndisabled = ["OpenCode", "ZCode"]\n', encoding="utf-8"
    )
    cfg = DidWhatConfig.load(data_dir=data_dir)

    enabled = set_source_enabled(cfg, "opencode", True)
    assert enabled.disabled_sources == {"zcode"}
    raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    assert raw["sources"]["disabled"] == ["zcode"]

    disabled = set_source_enabled(enabled, "Codex:Default", False)
    assert disabled.disabled_sources == {"codex:default", "zcode"}
    raw_text = toml_path.read_text(encoding="utf-8")
    assert "OpenCode" not in raw_text
    assert "ZCode" not in raw_text
    assert "Codex:Default" not in raw_text
    raw = tomllib.loads(raw_text)
    assert raw["sources"]["disabled"] == ["codex:default", "zcode"]

    reenabled = set_source_enabled(disabled, "codex:default", True)
    assert reenabled.disabled_sources == {"zcode"}
    raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    assert raw["sources"]["disabled"] == ["zcode"]


def test_toml_serializer_escapes_del_and_round_trips(isolated_env, tmp_path):
    assert _toml_value("a\x7fb") == '"a\\u007fb"'
    assert _toml_key("a\x7fb") == '"a\\u007fb"'
    serialized = _toml_value("a\x7fb")
    parsed = tomllib.loads(f"value = {serialized}\n")
    assert parsed["value"] == "a\x7fb"

    data_dir = tmp_path / "del-data"
    data_dir.mkdir()
    toml_path = data_dir / "config.toml"
    toml_path.write_text(
        '[reports]\nlabel = "a\\u007fb"\n', encoding="utf-8"
    )
    cfg = DidWhatConfig.load(data_dir=data_dir)
    assert cfg.report_settings["label"] == "a\x7fb"

    updated = set_source_enabled(cfg, "pi", False)
    assert updated.disabled_sources == {"pi"}
    raw_text = toml_path.read_text(encoding="utf-8")
    assert "\x7f" not in raw_text
    assert "\\u007f" in raw_text
    raw = tomllib.loads(raw_text)
    assert raw["reports"]["label"] == "a\x7fb"
