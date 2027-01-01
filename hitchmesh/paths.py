"""Canonical repository and XDG runtime path helpers for HitchMesh."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

# Resolve repository root from package directory without relative depth indexing.
PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent

PROJECT_RUNS_DIRNAME = ".hm-runs"
TMP_RUNS_DIRNAME = "hm-runs"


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
        return Path(raw_runtime).expanduser() / TMP_RUNS_DIRNAME
    return Path("/tmp") / TMP_RUNS_DIRNAME


def get_tmp_runs_root() -> Path:
    """Resolve non-Git runs container: `HM_TMP_ROOT` > `${XDG_RUNTIME_DIR}/hm-runs` > `/tmp/hm-runs`."""
    override = os.environ.get("HM_TMP_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return default_tmp_runs_root()


def find_existing_project_task_dir(repo_root: Path, task_id: str) -> Path | None:
    """Return `<repo>/.hm-runs/<task>` if it exists."""
    cand = repo_root / PROJECT_RUNS_DIRNAME / task_id
    return cand if cand.is_dir() else None


def iter_tmp_runs_roots(
    primary_root: Path,
    *,
    system_tmp: Path | None = None,
) -> list[Path]:
    """Return deduplicated temp runs container candidates (`hm-runs`)."""
    candidates: list[Path] = [primary_root]
    if system_tmp is not None:
        candidates.append(system_tmp / TMP_RUNS_DIRNAME)
    candidates.append(Path("/tmp") / TMP_RUNS_DIRNAME)

    deduped: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append(path)
    return deduped


def system_tmp_dir() -> Path:
    return Path(tempfile.gettempdir())
