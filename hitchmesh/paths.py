"""Canonical repository and XDG runtime path helpers for HitchMesh."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

# Resolve repository root from package directory without relative depth indexing.
PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent


def xdg_dir(env_var: str, fallback_rel: str) -> Path:
    """Resolve an XDG base directory, falling back to a path under HOME."""
    raw = os.environ.get(env_var, "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / fallback_rel


def xdg_config_home() -> Path:
    return xdg_dir("XDG_CONFIG_HOME", ".config")


def xdg_state_home() -> Path:
    return xdg_dir("XDG_STATE_HOME", ".local/state")


def xdg_cache_home() -> Path:
    return xdg_dir("XDG_CACHE_HOME", ".cache")


def xdg_data_home() -> Path:
    return xdg_dir("XDG_DATA_HOME", ".local/share")


def xdg_runtime_dir() -> Path:
    raw = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path("/tmp")


def default_orchestrator_config_path() -> Path:
    return xdg_config_home() / "hc-subagent" / "config.json"


def default_case_store_config_path() -> Path:
    return xdg_config_home() / "hc-case-store" / "config.json"


def default_index_path() -> Path:
    return xdg_state_home() / "hc-subagent" / "index.json"


def default_session_cache_dir() -> Path:
    return xdg_cache_home() / "hc-session"


def default_cases_state_dir() -> Path:
    return xdg_data_home() / "hc-cases"


def default_tmp_runs_root() -> Path:
    return Path(tempfile.gettempdir()) / "hc-runs"
