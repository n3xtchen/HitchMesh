"""Centralized read-compatibility layer for legacy `hc-*` / `hc.*` contracts.

All Python-side legacy read fallbacks live in this module (ADR-0002 section 6):
- Writes MUST always use the new `hitchmesh` / `hm` / `hm.*` / `.hm-runs/` contracts.
- Reads prefer new contracts and fall back to legacy contracts where specified.
- Legacy environment variable fallbacks emit a deprecation warning once per variable name.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping

TASK_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")


def eprint(msg: str) -> None:
    """Write a message to stderr."""
    print(msg, file=sys.stderr)

# ---------------------------------------------------------------------------
# Terminal Labels
# ---------------------------------------------------------------------------

LABEL_TASK = "hm.task"
LABEL_ROLE = "hm.role"
LABEL_PARENT = "hm.parent"
LABEL_WORKER = "hm.worker"
LABEL_ROUND = "hm.round"

LEGACY_LABEL_MAP: dict[str, str] = {
    LABEL_TASK: "hc.task",
    LABEL_ROLE: "hc.role",
    LABEL_PARENT: "hc.parent",
    LABEL_WORKER: "hc.worker",
    LABEL_ROUND: "hc.round",
}


def get_label(
    labels: Mapping[str, Any] | None,
    key: str,
    default: Any = None,
) -> Any:
    """Read a terminal label, preferring `hm.*` and falling back to legacy `hc.*`."""
    if not isinstance(labels, Mapping):
        return default
    if key in labels and labels[key] not in (None, ""):
        return labels[key]
    legacy_key = LEGACY_LABEL_MAP.get(key)
    if legacy_key and legacy_key in labels and labels[legacy_key] not in (None, ""):
        return labels[legacy_key]
    return default


def get_label_str(labels: Mapping[str, Any] | None, key: str, default: str = "") -> str:
    """Read a terminal label as a string, preferring `hm.*` over legacy `hc.*`."""
    val = get_label(labels, key, None)
    return str(val) if val not in (None, "") else default


def has_legacy_label(labels: Mapping[str, Any] | None) -> bool:
    """Return True if *labels* contains any legacy `hc.*` HitchMesh label."""
    if not isinstance(labels, Mapping):
        return False
    return any(legacy_key in labels for legacy_key in LEGACY_LABEL_MAP.values())


# ---------------------------------------------------------------------------
# Runtime artifact directories
# ---------------------------------------------------------------------------

PROJECT_RUNS_DIRNAME = ".hm-runs"
LEGACY_PROJECT_RUNS_DIRNAME = ".hc-runs"
PROJECT_RUNS_DIRNAMES: tuple[str, ...] = (
    PROJECT_RUNS_DIRNAME,
    LEGACY_PROJECT_RUNS_DIRNAME,
)

TMP_RUNS_DIRNAME = "hm-runs"
LEGACY_TMP_RUNS_DIRNAME = "hc-runs"
TMP_RUNS_DIRNAMES: tuple[str, ...] = (
    TMP_RUNS_DIRNAME,
    LEGACY_TMP_RUNS_DIRNAME,
)

LEGACY_TMP_PREFIX = "hc-"


def is_protected_runs_dirname(name: str) -> bool:
    """Return True if *name* is a managed project runs container (`.hm-runs` or `.hc-runs`)."""
    return name in PROJECT_RUNS_DIRNAMES


def iter_project_runs_roots(repo_root: Path) -> list[Path]:
    """Return project runs container paths in priority order (new first, legacy second)."""
    return [repo_root / name for name in PROJECT_RUNS_DIRNAMES]


def find_existing_project_task_dir(repo_root: Path, task_id: str) -> Path | None:
    """Return the first existing `<repo>/.hm-runs/<task>` or legacy `<repo>/.hc-runs/<task>`."""
    for root in iter_project_runs_roots(repo_root):
        cand = root / task_id
        if cand.is_dir():
            return cand
    return None


def iter_tmp_runs_roots(
    primary_root: Path,
    *,
    system_tmp: Path | None = None,
) -> list[Path]:
    """Return deduplicated temp runs container candidates including legacy `hc-runs`."""
    candidates: list[Path] = [primary_root]
    candidates.append(primary_root.parent / LEGACY_TMP_RUNS_DIRNAME)
    if system_tmp is not None:
        candidates.append(system_tmp / TMP_RUNS_DIRNAME)
        candidates.append(system_tmp / LEGACY_TMP_RUNS_DIRNAME)
    candidates.append(Path("/tmp") / TMP_RUNS_DIRNAME)
    candidates.append(Path("/tmp") / LEGACY_TMP_RUNS_DIRNAME)

    deduped: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append(path)
    return deduped


def find_legacy_tmp_task_dir(task_id: str) -> Path | None:
    """Return legacy `/tmp/hc-<task-id>` directory if it exists."""
    cand = Path("/tmp") / f"{LEGACY_TMP_PREFIX}{task_id}"
    return cand if cand.is_dir() else None


# ---------------------------------------------------------------------------
# Deprecation warnings (deduplicated per key)
# ---------------------------------------------------------------------------

_WARNED_KEYS: set[str] = set()


def reset_warnings() -> None:
    """Clear deduplicated deprecation warning state (primarily for unit tests)."""
    _WARNED_KEYS.clear()


def warn_once(key: str, message: str) -> None:
    """Write a deprecation warning to stderr at most once per *key*."""
    if key in _WARNED_KEYS:
        return
    _WARNED_KEYS.add(key)
    print(f"warning: [deprecated] {message}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Environment variables (ADR-0002 section 4)
# ---------------------------------------------------------------------------

LEGACY_ENV_MAP: dict[str, tuple[str, ...]] = {
    "HM_CONFIG": ("HC_SUBAGENT_CONFIG", "HC_CASE_STORE_CONFIG"),
    "HM_INDEX_PATH": ("HC_SUBAGENT_INDEX_PATH",),
    "HM_RUN_DIR": ("HC_SUBAGENT_RUN_DIR",),
    "HM_RUNS_ROOT": ("HC_SUBAGENT_RUNS_ROOT",),
    "HM_TMP_ROOT": ("HC_SUBAGENT_TMP_ROOT",),
    "HM_NO_SPACE": ("HC_SUBAGENT_NO_SPACE",),
    "HM_NO_ARCHIVE": ("HC_SUBAGENT_NO_ARCHIVE",),
    "HM_CALLER_CLI": ("HC_CALLER_CLI",),
    "HM_DEFAULT_CLI": ("HC_DEFAULT_CLI",),
    "HM_SESSION_CACHE_DIR": ("HC_SESSION_CACHE_DIR",),
    "HM_SESSION_AGENT_PID": ("HC_SESSION_AGENT_PID",),
    "HM_BIN_DIR": ("HC_SESSION_BIN_DIR",),
    "HM_HOOKS_CONFIG": ("HC_SESSION_HOOKS_CONFIG",),
    "HM_HOOKS_DIR": ("HC_SESSION_HOOKS_DIR",),
    "HM_PI_EXT_DIR": ("HC_SESSION_PI_EXT_DIR",),
    "HM_CASES_RCLONE_BIN": ("HC_CASES_RCLONE_BIN",),
    "HM_CASES_RCLONE_REMOTE": ("HC_CASES_RCLONE_REMOTE",),
    "HM_CASES_LEDGER_DIR": ("HC_CASES_LEDGER_DIR",),
    "HM_CASES_STATE_DIR": ("HC_CASES_STATE_DIR",),
    "HM_CASES_MIRROR_LEDGER": ("HC_CASES_MIRROR_LEDGER",),
}


def get_env_with_source(
    new_name: str,
    *,
    warn: bool = True,
) -> tuple[str | None, str | None]:
    """Read an environment variable honoring ADR-0002 fallback order.

    Returns `(value, matched_var_name)`. Emits a single deprecation warning
    to stderr when a legacy variable is used.
    """
    val = os.environ.get(new_name)
    if val is not None and val.strip() != "":
        return val, new_name

    for legacy_name in LEGACY_ENV_MAP.get(new_name, ()):
        legacy_val = os.environ.get(legacy_name)
        if legacy_val is not None and legacy_val.strip() != "":
            if warn:
                warn_once(
                    f"env:{legacy_name}",
                    f"environment variable '{legacy_name}' is deprecated; use '{new_name}' instead",
                )
            return legacy_val, legacy_name

    return None, None


def get_env(
    new_name: str,
    default: str | None = None,
    *,
    warn: bool = True,
) -> str | None:
    """Read `new_name` from environment, falling back to legacy names with a one-time warning."""
    val, _ = get_env_with_source(new_name, warn=warn)
    return val if val is not None else default


def parse_env_bool(new_name: str, *, warn: bool = True) -> bool | None:
    """Parse a boolean environment variable (with legacy fallback)."""
    raw, matched = get_env_with_source(new_name, warn=warn)
    if raw is None or not raw.strip():
        return None
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    print(
        f"warning: invalid boolean {matched or new_name}='{raw}' "
        "(expected 1/0/true/false/yes/no/on/off); ignoring",
        file=sys.stderr,
    )
    return None


# ---------------------------------------------------------------------------
# Legacy XDG paths (read fallback only)
# ---------------------------------------------------------------------------


def legacy_index_path(xdg_state_home: Path) -> Path:
    return xdg_state_home / "hc-subagent" / "index.json"


def resolve_index_read_path(
    primary_path: Path,
    xdg_state_home: Path,
    *,
    explicit: bool = False,
) -> Path:
    """Return path to read global index from, falling back to legacy path when primary is absent."""
    if explicit or primary_path.exists():
        return primary_path
    legacy = legacy_index_path(xdg_state_home)
    if legacy.exists():
        warn_once(
            "path:legacy_index",
            f"reading legacy index '{legacy}'; future writes will go to '{primary_path}'",
        )
        return legacy
    return primary_path


def legacy_orchestrator_config_path(xdg_config_home: Path) -> Path:
    return xdg_config_home / "hc-subagent" / "config.json"


def legacy_case_store_config_path(xdg_config_home: Path) -> Path:
    return xdg_config_home / "hc-case-store" / "config.json"


UNIFIED_CONFIG_SECTIONS: tuple[str, ...] = ("orchestrator", "case_store", "features")


LEGACY_SECTION_ENV_MAP: dict[str, str] = {
    "orchestrator": "HC_SUBAGENT_CONFIG",
    "case_store": "HC_CASE_STORE_CONFIG",
}


def legacy_config_section_hint(env_var_name: str | None) -> str | None:
    """Return the implied config section when a legacy split-config env var was matched."""
    if env_var_name == "HC_CASE_STORE_CONFIG":
        return "case_store"
    if env_var_name == "HC_SUBAGENT_CONFIG":
        return "orchestrator"
    return None


def is_legacy_single_section_config(data: Mapping[str, Any]) -> bool:
    """Return True if a parsed config JSON is non-empty and lacks unified top-level section keys."""
    return bool(data) and not any(section in data for section in UNIFIED_CONFIG_SECTIONS)


# ---------------------------------------------------------------------------
# case.json version metadata (permanent read fallback for `hc_subagent`)
# ---------------------------------------------------------------------------

CASE_VERSION_KEY = "hitchmesh"
LEGACY_CASE_VERSION_KEY = "hc_subagent"


def get_case_version_info(manifest_or_entry: Mapping[str, Any] | None) -> dict[str, Any]:
    """Read HitchMesh version metadata from `case.json` or index entry.

    Prefers `hitchmesh` and permanently falls back to legacy `hc_subagent`.
    """
    if not isinstance(manifest_or_entry, Mapping):
        return {}
    new_val = manifest_or_entry.get(CASE_VERSION_KEY)
    if isinstance(new_val, dict):
        return new_val
    legacy_val = manifest_or_entry.get(LEGACY_CASE_VERSION_KEY)
    if isinstance(legacy_val, dict):
        return legacy_val
    return {}
