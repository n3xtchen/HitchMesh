"""Unified configuration loading for HitchMesh (`~/.config/hitchmesh/config.json`).

Loading priority (ADR-0002 section 5.3):
  1. Explicit `--config <path>` (error exit code 2 if missing)
  2. `HM_CONFIG` (with legacy fallback via `compat`;
     error exit code 2 if set but missing)
  3. Default unified path `${XDG_CONFIG_HOME:-~/.config}/hitchmesh/config.json`
  4. Legacy split-config fallback via `compat` (with deprecation warning)
  5. Built-in defaults
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import compat, paths

SUPPORTED_CLIS = ("agy", "pi", "claude", "codex")
SUPPORTED_ROLES = ("coord", "dev", "review", "fix")
DEFAULT_TEMPLATE_CANDIDATES: dict[str, tuple[str, ...]] = {
    "review": ("reviewer", "review"),
    "dev": ("dev", "implementer"),
    "fix": ("fix", "implementer"),
    "coord": ("coordinator", "coord"),
}

KNOWN_ORCHESTRATOR_KEYS = (
    "default_cli",
    "template_candidates",
    "cli_overrides",
    "no_space",
)
KNOWN_CLI_OVERRIDE_KEYS = ("base_args", "readonly_args")
KNOWN_FEATURE_KEYS = ("archive", "transcript_extract")


def default_case_store_config() -> dict[str, Any]:
    return {
        "rclone_bin": "rclone",
        "rclone_remote": "",
        "ledger_dir": "",
        "state_dir": str(paths.default_cases_state_dir()),
        "default_preset": "full",
        "with_diff": True,
        "mirror_ledger": True,
        "sweep_idle_minutes": 30,
        "spool_keep_days": 14,
    }


_eprint = compat.eprint


class ConfigError(Exception):
    """Raised when configuration loading or validation fails."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


def read_json_object(path: Path) -> dict[str, Any]:
    """Load a JSON object from *path*, returning an empty dict if missing."""
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"config must be a JSON object: {path}")
    return data


def _load_json_dict_strict(path: Path) -> dict[str, Any]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Failed to read config file {path}: {exc}", exit_code=2) from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in config file {path}: {exc}", exit_code=2) from exc
    if not isinstance(data, dict):
        raise ConfigError(
            f"Invalid config file {path}: top-level value must be a JSON object",
            exit_code=2,
        )
    return data


def _validate_str_list(value: Any, field_name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(
            f"Invalid config field '{field_name}': expected list of strings",
            exit_code=2,
        )
    return list(value)


def validate_orchestrator_section(
    data: dict[str, Any],
    source_path: Path,
) -> dict[str, Any]:
    """Validate and normalize the `orchestrator` section of unified config."""
    for key in data:
        if key not in KNOWN_ORCHESTRATOR_KEYS:
            _eprint(f"warning: unknown config key '{key}' in {source_path}; ignoring")

    validated: dict[str, Any] = {}

    if "default_cli" in data:
        raw_cli = data["default_cli"]
        if not isinstance(raw_cli, str):
            raise ConfigError(
                "Invalid config field 'default_cli': expected string", exit_code=2
            )
        validated["default_cli"] = raw_cli

    if "no_space" in data:
        raw_no_space = data["no_space"]
        if not isinstance(raw_no_space, bool):
            raise ConfigError(
                "Invalid config field 'no_space': expected boolean", exit_code=2
            )
        validated["no_space"] = raw_no_space

    if "template_candidates" in data:
        raw_tc = data["template_candidates"]
        if not isinstance(raw_tc, dict):
            raise ConfigError(
                "Invalid config field 'template_candidates': expected object mapping role to list of strings",
                exit_code=2,
            )
        tc: dict[str, list[str]] = {}
        for role_key, cand_list in raw_tc.items():
            if role_key not in SUPPORTED_ROLES:
                _eprint(
                    f"warning: unknown role '{role_key}' in config template_candidates "
                    f"(supported: {', '.join(SUPPORTED_ROLES)})"
                )
            tc[str(role_key)] = _validate_str_list(
                cand_list, f"template_candidates.{role_key}"
            )
        validated["template_candidates"] = tc

    if "cli_overrides" in data:
        raw_co = data["cli_overrides"]
        if not isinstance(raw_co, dict):
            raise ConfigError(
                "Invalid config field 'cli_overrides': expected object mapping CLI name to override object",
                exit_code=2,
            )
        co: dict[str, dict[str, list[str]]] = {}
        for cli_key, override_obj in raw_co.items():
            if not isinstance(override_obj, dict):
                raise ConfigError(
                    f"Invalid config field 'cli_overrides.{cli_key}': expected object",
                    exit_code=2,
                )
            if cli_key not in SUPPORTED_CLIS:
                _eprint(
                    f"warning: unknown CLI '{cli_key}' in config cli_overrides "
                    f"(supported: {', '.join(SUPPORTED_CLIS)})"
                )
            entry: dict[str, list[str]] = {}
            for sub_key, sub_val in override_obj.items():
                if sub_key not in KNOWN_CLI_OVERRIDE_KEYS:
                    _eprint(
                        f"warning: unknown key 'cli_overrides.{cli_key}.{sub_key}' in config; ignoring"
                    )
                    continue
                entry[sub_key] = _validate_str_list(
                    sub_val, f"cli_overrides.{cli_key}.{sub_key}"
                )
            co[str(cli_key)] = entry
        validated["cli_overrides"] = co

    return validated


def _wrap_unified_from_data(
    raw: dict[str, Any],
    cfg_path: Path,
    *,
    legacy_section_hint: str | None = None,
) -> dict[str, Any]:
    """Normalize either a unified `{orchestrator, case_store}` dict or legacy single-section dict."""
    if compat.is_legacy_single_section_config(raw):
        target_section = legacy_section_hint or "orchestrator"
        compat.warn_once(
            f"config:single_section:{cfg_path}",
            f"config file '{cfg_path}' uses legacy single-section format; "
            f"auto-wrapping under '{target_section}' (migrate to unified config.json)",
        )
        return {target_section: raw}

    for key in raw:
        if key not in compat.UNIFIED_CONFIG_SECTIONS:
            _eprint(f"warning: unknown top-level config key '{key}' in {cfg_path}; ignoring")

    result: dict[str, Any] = {}
    for section in compat.UNIFIED_CONFIG_SECTIONS:
        if section in raw:
            val = raw[section]
            if not isinstance(val, dict):
                raise ConfigError(
                    f"Invalid config section '{section}' in {cfg_path}: expected object",
                    exit_code=2,
                )
            result[section] = val
    return result


def load_unified_config(
    explicit_path: str | None = None,
    *,
    default_section_hint: str = "orchestrator",
) -> tuple[dict[str, Any], Path | None]:
    """Load unified config and return `(sections_dict, primary_source_path)`.

    `sections_dict` may contain `'orchestrator'` and/or `'case_store'` dicts.
    """
    if explicit_path is not None:
        if not explicit_path.strip():
            raise ConfigError("Invalid --config: path must not be empty", exit_code=2)
        cfg_path = Path(explicit_path.strip()).expanduser()
        if not cfg_path.exists():
            raise ConfigError(f"Config file not found: {cfg_path}", exit_code=2)
        raw = _load_json_dict_strict(cfg_path)
        return _wrap_unified_from_data(raw, cfg_path, legacy_section_hint=default_section_hint), cfg_path

    # Check only the unified env var first; do not let one legacy split var shadow the other.
    raw_hm_cfg = os.environ.get("HM_CONFIG")
    hm_cfg_val = raw_hm_cfg.strip() if raw_hm_cfg is not None and raw_hm_cfg.strip() != "" else None
    if hm_cfg_val is not None:
        cfg_path = Path(hm_cfg_val).expanduser()
        if not cfg_path.exists():
            raise ConfigError(f"Config file not found: {cfg_path}", exit_code=2)
        raw = _load_json_dict_strict(cfg_path)
        return _wrap_unified_from_data(raw, cfg_path, legacy_section_hint=default_section_hint), cfg_path

    # If caller requested a specific section, honor only its own legacy env var.
    if default_section_hint is not None:
        legacy_var = compat.LEGACY_SECTION_ENV_MAP.get(default_section_hint)
        if legacy_var:
            legacy_val = os.environ.get(legacy_var)
            if legacy_val is not None and legacy_val.strip() != "":
                compat.warn_once(
                    f"env:{legacy_var}",
                    f"environment variable '{legacy_var}' is deprecated; use 'HM_CONFIG' instead",
                )
                cfg_path = Path(legacy_val.strip()).expanduser()
                if not cfg_path.exists():
                    raise ConfigError(f"Config file not found: {cfg_path}", exit_code=2)
                raw = _load_json_dict_strict(cfg_path)
                return _wrap_unified_from_data(raw, cfg_path, legacy_section_hint=default_section_hint), cfg_path
    else:
        # Caller requested all sections: merge both legacy env vars if set.
        merged_env: dict[str, Any] = {}
        env_used_path: Path | None = None
        for section, legacy_var in compat.LEGACY_SECTION_ENV_MAP.items():
            legacy_val = os.environ.get(legacy_var)
            if legacy_val is not None and legacy_val.strip() != "":
                compat.warn_once(
                    f"env:{legacy_var}",
                    f"environment variable '{legacy_var}' is deprecated; use 'HM_CONFIG' instead",
                )
                cfg_path = Path(legacy_val.strip()).expanduser()
                if not cfg_path.exists():
                    raise ConfigError(f"Config file not found: {cfg_path}", exit_code=2)
                raw = _load_json_dict_strict(cfg_path)
                wrapped = _wrap_unified_from_data(raw, cfg_path, legacy_section_hint=section)
                if section in wrapped:
                    merged_env[section] = wrapped[section]
                elif env_used_path is None:
                    merged_env.update(wrapped)
                if env_used_path is None:
                    env_used_path = cfg_path
        if merged_env:
            return merged_env, env_used_path

    default_path = paths.default_config_path()
    if default_path.exists():
        raw = _load_json_dict_strict(default_path)
        return _wrap_unified_from_data(raw, default_path, legacy_section_hint=default_section_hint), default_path

    # Legacy fallback: read only the old split config(s) relevant to the requested section.
    merged: dict[str, Any] = {}
    used_path: Path | None = None
    cfg_home = paths.xdg_config_home()

    if default_section_hint in (None, "orchestrator"):
        legacy_orch = compat.legacy_orchestrator_config_path(cfg_home)
        if legacy_orch.is_file():
            compat.warn_once(
                f"config:legacy_file:{legacy_orch}",
                f"legacy config '{legacy_orch}' is deprecated; migrate to '{default_path}'",
            )
            raw_orch = _load_json_dict_strict(legacy_orch)
            wrapped_orch = _wrap_unified_from_data(raw_orch, legacy_orch, legacy_section_hint="orchestrator")
            merged.update(wrapped_orch)
            used_path = legacy_orch

    if default_section_hint in (None, "case_store"):
        legacy_cs = compat.legacy_case_store_config_path(cfg_home)
        if legacy_cs.is_file():
            compat.warn_once(
                f"config:legacy_file:{legacy_cs}",
                f"legacy config '{legacy_cs}' is deprecated; migrate to '{default_path}'",
            )
            raw_cs = _load_json_dict_strict(legacy_cs)
            wrapped_cs = _wrap_unified_from_data(raw_cs, legacy_cs, legacy_section_hint="case_store")
            if "case_store" in wrapped_cs:
                merged["case_store"] = wrapped_cs["case_store"]
            if used_path is None:
                used_path = legacy_cs

    return merged, used_path


def load_orchestrator_config(explicit_path: str | None = None) -> dict[str, Any]:
    """Load and validate the `orchestrator` config section."""
    sections, src_path = load_unified_config(
        explicit_path=explicit_path,
        default_section_hint="orchestrator",
    )
    orch_raw = sections.get("orchestrator")
    if not isinstance(orch_raw, dict):
        return {}
    return validate_orchestrator_section(orch_raw, src_path or paths.default_config_path())


def load_case_store_config(explicit_path: str | None = None) -> dict[str, Any]:
    """Load the `case_store` config section with defaults and env overrides."""
    cfg = default_case_store_config()
    sections, _ = load_unified_config(
        explicit_path=explicit_path,
        default_section_hint="case_store",
    )
    cs_raw = sections.get("case_store")
    if isinstance(cs_raw, dict):
        cfg.update(cs_raw)

    rclone_bin = compat.get_env("HM_CASES_RCLONE_BIN")
    if rclone_bin:
        cfg["rclone_bin"] = rclone_bin.strip()
    rclone_remote = compat.get_env("HM_CASES_RCLONE_REMOTE")
    if rclone_remote:
        cfg["rclone_remote"] = rclone_remote.strip()
    ledger_dir = compat.get_env("HM_CASES_LEDGER_DIR")
    if ledger_dir:
        cfg["ledger_dir"] = ledger_dir.strip()
    state_dir = compat.get_env("HM_CASES_STATE_DIR")
    if state_dir:
        cfg["state_dir"] = state_dir.strip()
    env_mirror = compat.parse_env_bool("HM_CASES_MIRROR_LEDGER")
    if env_mirror is not None:
        cfg["mirror_ledger"] = env_mirror

    return cfg


def validate_features_section(
    data: dict[str, Any],
    source_path: Path,
) -> dict[str, bool]:
    """Validate and normalize the optional `features` section of unified config."""
    validated: dict[str, bool] = {}
    for key, val in data.items():
        if key not in KNOWN_FEATURE_KEYS:
            _eprint(f"warning: unknown feature flag '{key}' in {source_path}; ignoring")
            continue
        if not isinstance(val, bool):
            raise ConfigError(
                f"Invalid config field 'features.{key}': expected boolean",
                exit_code=2,
            )
        validated[str(key)] = val
    return validated


def load_features_config(explicit_path: str | None = None) -> dict[str, bool]:
    """Load and validate the optional `features` config section."""
    sections, src_path = load_unified_config(
        explicit_path=explicit_path,
        default_section_hint=None,
    )
    feat_raw = sections.get("features")
    if not isinstance(feat_raw, dict):
        return {}
    return validate_features_section(feat_raw, src_path or paths.default_config_path())


def is_feature_enabled(
    feature_name: str,
    *,
    env_var: str,
    disable_env_var: str | None = None,
    default: bool = False,
    fallback_if_section_present: str | None = None,
    explicit_path: str | None = None,
) -> bool:
    """Resolve whether an optional feature is enabled.

    Precedence (highest to lowest):
      1. `disable_env_var` when truthy (e.g. legacy `HM_NO_ARCHIVE=1`) -> False
      2. `env_var` when explicitly set (e.g. `HM_ARCHIVE=1` / `0`)
      3. `features.<feature_name>` in unified `config.json`
      4. Presence of `fallback_if_section_present` in `config.json` -> True
      5. `default`
    """
    if disable_env_var:
        disabled = compat.parse_env_bool(disable_env_var)
        if disabled:
            return False

    env_override = compat.parse_env_bool(env_var)
    if env_override is not None:
        return env_override

    try:
        sections, src_path = load_unified_config(
            explicit_path=explicit_path,
            default_section_hint=None,
        )
    except ConfigError as exc:
        _eprint(f"warning: failed to load feature flag '{feature_name}': {exc.message}")
        return default

    feat_raw = sections.get("features")
    if isinstance(feat_raw, dict):
        try:
            validated = validate_features_section(
                feat_raw, src_path or paths.default_config_path()
            )
            if feature_name in validated:
                return validated[feature_name]
        except ConfigError as exc:
            _eprint(f"warning: {exc.message}; using default for '{feature_name}'")

    if fallback_if_section_present and isinstance(
        sections.get(fallback_if_section_present), dict
    ):
        return True

    return default
