"""Shared constants, config/path wrappers, exceptions, and low-level utilities.

Zero third-party dependencies: reuses shared core modules (`compat`, `config`,
`paths`) from the `hitchmesh` package without importing external backends or
optional modules.
"""

from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import config
from ..compat import (
    CASE_VERSION_KEY,
    LABEL_PARENT,
    LABEL_ROLE,
    LABEL_ROUND,
    LABEL_TASK,
    LABEL_WORKER,
    PROJECT_RUNS_DIRNAME,
    TASK_ID_RE,
    TMP_RUNS_DIRNAME,
    UNIFIED_CONFIG_SECTIONS,
    eprint,
    get_env,
    get_label_str,
    parse_env_bool,
)
from ..config import (
    DEFAULT_TEMPLATE_CANDIDATES as TEMPLATE_CANDIDATES,
    KNOWN_CLI_OVERRIDE_KEYS,
    KNOWN_FEATURE_KEYS,
    KNOWN_ORCHESTRATOR_KEYS as KNOWN_CONFIG_KEYS,
    SUPPORTED_CLIS,
    SUPPORTED_ROLES,
    is_feature_enabled,
)
from ..paths import (
    REPO_ROOT as SKILL_REPO_ROOT,
    default_config_path,
    default_index_path,
    get_tmp_runs_root,
    system_tmp_dir,
    xdg_config_home,
    xdg_state_home,
)

READ_ONLY_ROLES = ("review",)

ROLE_CLEANUP_ORDER: Dict[str, int] = {
    "review": 0,
    "dev": 1,
    "fix": 2,
    "coord": 100,
}

META_FILENAME = "meta.json"
TERMINAL_NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")

KNOWN_AGY_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
KNOWN_AGY_MODES = ("accept-edits", "auto", "plan")
KNOWN_PI_THINKINGS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
KNOWN_CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
KNOWN_CLAUDE_MODES = (
    "acceptEdits",
    "auto",
    "bypassPermissions",
    "manual",
    "dontAsk",
    "plan",
)

LIST_SCOPES = ("all", "project", "tmp")
WAIT_PROFILES = ("auto", "dev", "review", "final", "none")
DEFAULT_WAIT_TIMEOUT = 180.0
DEFAULT_AUTH_GRACE = 15.0
DEFAULT_MIN_BYTES = 100
DEFAULT_READ_LINES = 700

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
ROUND_ARTIFACT_RE = re.compile(r"^(dev|review)-r(\d+)\.md$")
REVIEW_PROMPT_FILENAME_RE = re.compile(r"^review-prompt-r(\d+)\.md$")
REVIEW_REPORT_HEADING_RE = re.compile(
    r"^[ \t]*(?:#{1,3}[ \t]+)?(?:Review Report|评审报告|独立评审|Code Review)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
REVIEW_VERDICT_LINE_RE = re.compile(
    r"^[ \t]*(?:[-*•][ \t]+)?\*{0,2}(?:verdict|review_verdict|final_verdict|结论|评审结论)\*{0,2}"
    r"[ \t]*[:：][ \t]*[`*]*[ \t]*(PASS|FAIL|CHANGES_REQUESTED|APPROVE)[`*]*[ \t]*(?:[（(][^)\n]*[)）])?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
REVIEW_ROUND_RE = re.compile(
    r"\bround[ \t]*[-:]?[ \t]*(\d+)\b|第[ \t]*(\d+)[ \t]*轮",
    re.IGNORECASE,
)
PROMPT_ECHO_LINE_RE = re.compile(
    r"^[ \t]*>[ \t]+(?:/plan\b|<hc\b|Round[ \t]+\d+\b|Read[ \t]+|.*review-prompt-r\d+)",
    re.IGNORECASE | re.MULTILINE,
)
TUI_CHROME_LINE_RE = re.compile(
    r"^[ \t]*(?:\[hc\][ \t]*incomplete:|\?[ \t]*for[ \t]*shortcuts|"
    r"How's the CLI experience so far\?|\[1\][ \t]*Good[ \t]+\[2\][ \t]*Fine|─{5,})",
    re.IGNORECASE,
)

DEFAULT_CONFIG_PATH = default_config_path()
DEFAULT_INDEX_PATH = default_index_path()


class LauncherError(Exception):
    """Raised on orchestrator validation or execution errors."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


# ---------------------------------------------------------------------------
# Config wrappers (translate ConfigError -> LauncherError)
# ---------------------------------------------------------------------------


def _wrap_config_error(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except config.ConfigError as exc:
        raise LauncherError(exc.message, exit_code=exc.exit_code) from exc


def _load_json_dict_strict(path: Path) -> Dict[str, Any]:
    return _wrap_config_error(config._load_json_dict_strict, path)


def _validate_str_list(value: Any, field_name: str) -> List[str]:
    return _wrap_config_error(config._validate_str_list, value, field_name)


def validate_orchestrator_section(
    data: Dict[str, Any], source_path: Path
) -> Dict[str, Any]:
    return _wrap_config_error(config.validate_orchestrator_section, data, source_path)


def load_unified_config(
    explicit_path: Optional[str] = None,
) -> Tuple[Dict[str, Any], Optional[Path]]:
    """Load unified `~/.config/hitchmesh/config.json` (or explicit / HM_CONFIG path)."""
    return _wrap_config_error(config.load_unified_config, explicit_path)


def load_orchestrator_config(explicit_path: Optional[str] = None) -> Dict[str, Any]:
    return _wrap_config_error(config.load_orchestrator_config, explicit_path)


# ---------------------------------------------------------------------------
# Time, validation, and atomic I/O helpers
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_timestamp(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def format_age(age_days: float) -> str:
    if age_days < 0:
        age_days = 0.0
    if age_days < 1.0 / 24.0:
        mins = max(1, int(age_days * 24 * 60))
        return f"{mins}m"
    if age_days < 1.0:
        return f"{age_days * 24:.1f}h"
    return f"{age_days:.1f}d"


def validate_task_id(task_id: str) -> str:
    if not TASK_ID_RE.match(task_id):
        raise LauncherError(
            f"Invalid --task '{task_id}': must match {TASK_ID_RE.pattern}",
            exit_code=2,
        )
    return task_id


def default_terminal_name(role: str, task_id: str) -> str:
    raw = f"{role}-{task_id}".lower()
    sanitized = re.sub(r"[^a-z0-9_-]+", "-", raw).strip("-")
    if not sanitized:
        sanitized = role
    return sanitized[:32]


def validate_terminal_name(name: str) -> str:
    if not TERMINAL_NAME_RE.match(name):
        raise LauncherError(
            f"Invalid --name '{name}': must be 1-32 chars of [a-z0-9_-]",
            exit_code=2,
        )
    return name


def _atomic_write_text(target: Path, content: str) -> None:
    """Atomically write UTF-8 text to target using a temp file in the same directory."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target.parent),
            prefix=f".{target.name}.tmp-",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(content)
            if not content.endswith("\n"):
                fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise
