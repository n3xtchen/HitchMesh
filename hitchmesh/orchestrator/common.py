"""Self-contained constants, config/path helpers, exceptions, and low-level utilities.

Zero external dependencies: relies solely on the Python standard library.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

SUPPORTED_CLIS = ("agy", "pi", "claude", "codex")
SUPPORTED_ROLES = ("coord", "dev", "review", "fix")
READ_ONLY_ROLES = ("review",)
TEMPLATE_CANDIDATES: Dict[str, Tuple[str, ...]] = {
    "review": ("reviewer", "review"),
    "dev": ("dev", "implementer"),
    "fix": ("fix", "implementer"),
    "coord": ("coordinator", "coord"),
}

ROLE_CLEANUP_ORDER: Dict[str, int] = {
    "review": 0,
    "dev": 1,
    "fix": 2,
    "coord": 100,
}

# Canonical HitchMesh contract names
LABEL_TASK = "hm.task"
LABEL_ROLE = "hm.role"
LABEL_PARENT = "hm.parent"
LABEL_WORKER = "hm.worker"
LABEL_ROUND = "hm.round"

PROJECT_RUNS_DIRNAME = ".hm-runs"
TMP_RUNS_DIRNAME = "hm-runs"
META_FILENAME = "meta.json"
CASE_VERSION_KEY = "hitchmesh"

KNOWN_CONFIG_KEYS = (
    "default_cli",
    "template_candidates",
    "cli_overrides",
    "no_space",
)
KNOWN_CLI_OVERRIDE_KEYS = ("base_args", "readonly_args")
KNOWN_FEATURE_KEYS = ("archive", "transcript_extract")
UNIFIED_CONFIG_SECTIONS = ("orchestrator", "case_store", "features")

TASK_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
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

SKILL_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class LauncherError(Exception):
    """Raised on orchestrator validation or execution errors."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


def eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


def get_env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Read a non-empty environment variable."""
    val = os.environ.get(name)
    if val is not None and val.strip() != "":
        return val
    return default


def parse_env_bool(var_name: str) -> Optional[bool]:
    """Parse a boolean environment variable (1/0/true/false/yes/no/on/off)."""
    raw = get_env(var_name)
    if raw is None or not raw.strip():
        return None
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    eprint(
        f"warning: invalid boolean {var_name}='{raw}' "
        "(expected 1/0/true/false/yes/no/on/off); ignoring"
    )
    return None


def get_label_str(
    labels: Optional[Mapping[str, Any]], key: str, default: str = ""
) -> str:
    """Read a canonical terminal label value as string."""
    if not isinstance(labels, Mapping):
        return default
    val = labels.get(key)
    return str(val) if val not in (None, "") else default


# ---------------------------------------------------------------------------
# Self-contained XDG & path helpers
# ---------------------------------------------------------------------------


def xdg_config_home() -> Path:
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(raw).expanduser() if raw else (Path.home() / ".config")


def xdg_state_home() -> Path:
    raw = os.environ.get("XDG_STATE_HOME", "").strip()
    return Path(raw).expanduser() if raw else (Path.home() / ".local" / "state")


def default_config_path() -> Path:
    return xdg_config_home() / "hitchmesh" / "config.json"


def default_index_path() -> Path:
    return xdg_state_home() / "hitchmesh" / "index.json"


def system_tmp_dir() -> Path:
    return Path(tempfile.gettempdir())


def get_tmp_runs_root() -> Path:
    """Resolve non-Git temp runs dir: HM_TMP_ROOT > ${XDG_RUNTIME_DIR}/hm-runs > /tmp/hm-runs."""
    explicit = get_env("HM_TMP_ROOT")
    if explicit:
        return Path(explicit).expanduser()
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime:
        return Path(runtime).expanduser() / TMP_RUNS_DIRNAME
    return Path("/tmp") / TMP_RUNS_DIRNAME


DEFAULT_CONFIG_PATH = default_config_path()
DEFAULT_INDEX_PATH = default_index_path()


# ---------------------------------------------------------------------------
# Self-contained JSON config & feature flag helpers
# ---------------------------------------------------------------------------


def _load_json_dict_strict(path: Path) -> Dict[str, Any]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LauncherError(
            f"Failed to read config file {path}: {exc}", exit_code=2
        ) from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise LauncherError(
            f"Invalid JSON in config file {path}: {exc}", exit_code=2
        ) from exc
    if not isinstance(data, dict):
        raise LauncherError(
            f"Invalid config file {path}: top-level value must be a JSON object",
            exit_code=2,
        )
    return data


def load_unified_config(
    explicit_path: Optional[str] = None,
) -> Tuple[Dict[str, Any], Optional[Path]]:
    """Load unified `~/.config/hitchmesh/config.json` (or explicit / HM_CONFIG path)."""
    cfg_path: Optional[Path] = None
    if explicit_path is not None:
        if not explicit_path.strip():
            raise LauncherError("Invalid --config: path must not be empty", exit_code=2)
        cfg_path = Path(explicit_path.strip()).expanduser()
        if not cfg_path.exists():
            raise LauncherError(f"Config file not found: {cfg_path}", exit_code=2)
    else:
        env_cfg = get_env("HM_CONFIG")
        if env_cfg is not None:
            cfg_path = Path(env_cfg.strip()).expanduser()
            if not cfg_path.exists():
                raise LauncherError(f"Config file not found: {cfg_path}", exit_code=2)
        else:
            cand = default_config_path()
            if cand.exists():
                cfg_path = cand

    if cfg_path is None:
        return {}, None

    raw = _load_json_dict_strict(cfg_path)
    if (
        raw
        and not any(section in raw for section in UNIFIED_CONFIG_SECTIONS)
        and any(key in KNOWN_CONFIG_KEYS for key in raw)
    ):
        return {"orchestrator": raw}, cfg_path

    result: Dict[str, Any] = {}
    for key, val in raw.items():
        if key not in UNIFIED_CONFIG_SECTIONS:
            eprint(f"warning: unknown top-level config key '{key}' in {cfg_path}; ignoring")
            continue
        if not isinstance(val, dict):
            raise LauncherError(
                f"Invalid config section '{key}' in {cfg_path}: expected object",
                exit_code=2,
            )
        result[key] = val
    return result, cfg_path


def _validate_str_list(value: Any, field_name: str) -> List[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise LauncherError(
            f"Invalid config field '{field_name}': expected list of strings",
            exit_code=2,
        )
    return list(value)


def validate_orchestrator_section(
    data: Dict[str, Any], source_path: Path
) -> Dict[str, Any]:
    for key in data:
        if key not in KNOWN_CONFIG_KEYS:
            eprint(f"warning: unknown config key '{key}' in {source_path}; ignoring")

    validated: Dict[str, Any] = {}
    if "default_cli" in data:
        if not isinstance(data["default_cli"], str):
            raise LauncherError(
                "Invalid config field 'default_cli': expected string", exit_code=2
            )
        validated["default_cli"] = data["default_cli"]

    if "no_space" in data:
        if not isinstance(data["no_space"], bool):
            raise LauncherError(
                "Invalid config field 'no_space': expected boolean", exit_code=2
            )
        validated["no_space"] = data["no_space"]

    if "template_candidates" in data:
        raw_tc = data["template_candidates"]
        if not isinstance(raw_tc, dict):
            raise LauncherError(
                "Invalid config field 'template_candidates': expected object mapping role to list of strings",
                exit_code=2,
            )
        tc: Dict[str, List[str]] = {}
        for role_key, cand_list in raw_tc.items():
            if role_key not in SUPPORTED_ROLES:
                eprint(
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
            raise LauncherError(
                "Invalid config field 'cli_overrides': expected object mapping CLI name to override object",
                exit_code=2,
            )
        co: Dict[str, Dict[str, List[str]]] = {}
        for cli_key, override_obj in raw_co.items():
            if not isinstance(override_obj, dict):
                raise LauncherError(
                    f"Invalid config field 'cli_overrides.{cli_key}': expected object",
                    exit_code=2,
                )
            if cli_key not in SUPPORTED_CLIS:
                eprint(
                    f"warning: unknown CLI '{cli_key}' in config cli_overrides "
                    f"(supported: {', '.join(SUPPORTED_CLIS)})"
                )
            entry: Dict[str, List[str]] = {}
            for sub_key, sub_val in override_obj.items():
                if sub_key not in KNOWN_CLI_OVERRIDE_KEYS:
                    eprint(
                        f"warning: unknown key 'cli_overrides.{cli_key}.{sub_key}' in config; ignoring"
                    )
                    continue
                entry[sub_key] = _validate_str_list(
                    sub_val, f"cli_overrides.{cli_key}.{sub_key}"
                )
            co[str(cli_key)] = entry
        validated["cli_overrides"] = co

    return validated


def load_orchestrator_config(explicit_path: Optional[str] = None) -> Dict[str, Any]:
    sections, src_path = load_unified_config(explicit_path)
    orch_raw = sections.get("orchestrator")
    if not isinstance(orch_raw, dict):
        return {}
    return validate_orchestrator_section(orch_raw, src_path or default_config_path())


def is_feature_enabled(
    feature_name: str,
    *,
    env_var: str,
    disable_env_var: Optional[str] = None,
    default: bool = False,
    fallback_if_section_present: Optional[str] = None,
    explicit_path: Optional[str] = None,
) -> bool:
    """Resolve an optional feature flag from env vars and unified config.json."""
    if disable_env_var and parse_env_bool(disable_env_var):
        return False

    env_override = parse_env_bool(env_var)
    if env_override is not None:
        return env_override

    try:
        sections, src_path = load_unified_config(explicit_path)
    except LauncherError as exc:
        eprint(f"warning: failed to load feature flag '{feature_name}': {exc.message}")
        return default

    feat_raw = sections.get("features")
    if isinstance(feat_raw, dict) and feature_name in feat_raw:
        val = feat_raw[feature_name]
        if isinstance(val, bool):
            return val
        eprint(
            f"warning: invalid config field 'features.{feature_name}' in {src_path or default_config_path()}: "
            "expected boolean; using default"
        )

    if fallback_if_section_present and isinstance(
        sections.get(fallback_if_section_present), dict
    ):
        return True

    return default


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
