"""Canonical repository and XDG runtime path helpers for HitchMesh."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

from . import compat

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


def default_config_path() -> Path:
    return xdg_config_home() / "hitchmesh" / "config.json"


def default_orchestrator_config_path() -> Path:
    return default_config_path()


def default_case_store_config_path() -> Path:
    return default_config_path()


def default_index_path() -> Path:
    return xdg_state_home() / "hitchmesh" / "index.json"


def default_session_cache_dir() -> Path:
    return xdg_cache_home() / "hitchmesh" / "sessions"


def default_cases_state_dir() -> Path:
    return xdg_data_home() / "hitchmesh" / "cases"


def default_tmp_runs_root() -> Path:
    """Default non-Git runs container: `${XDG_RUNTIME_DIR}/hm-runs` or `/tmp/hm-runs`."""
    raw_runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if raw_runtime:
        return Path(raw_runtime).expanduser() / compat.TMP_RUNS_DIRNAME
    return Path("/tmp") / compat.TMP_RUNS_DIRNAME


def get_tmp_runs_root() -> Path:
    """Resolve non-Git runs container: `HM_TMP_ROOT` > `${XDG_RUNTIME_DIR}/hm-runs` > `/tmp/hm-runs`."""
    override = compat.get_env("HM_TMP_ROOT")
    if override and override.strip():
        return Path(override.strip()).expanduser().resolve()
    return default_tmp_runs_root()


def system_tmp_dir() -> Path:
    return Path(tempfile.gettempdir())
