#!/usr/bin/env python3
"""Lightweight zero-dependency launcher for hc-subagent workflows.

Supports:
  - init:    Initialize <repo>/.hc-runs/<task-id>/ (fallback /tmp/hc-runs/<task-id>/)
             with task.md skeleton and meta.json
  - spawn:   Detect herdr.space, match hc templates or build safe CLI args,
             attach standard hc.* / herdr.space labels, launch via hc run --bg,
             and verify first_message.sent
  - wait:    Single-channel wait for idle/done with artifact freshness, native
             field validation, blocked(auth) debounce, and read-only review capture
  - status:  List terminals filtered by hc.task=<task-id> and runtime artifacts
  - cleanup: Safely kill/rm task terminals (and optionally clean runtime dir)
  - list:    List managed run directories across project (.hc-runs/) and /tmp/hc-runs/
  - prune:   Safely remove orphan run directories with no live hc terminals
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

PROJECT_RUNS_DIRNAME = ".hc-runs"
META_FILENAME = "meta.json"
LIST_SCOPES = ("all", "project", "tmp")
WAIT_PROFILES = ("auto", "dev", "review", "final", "none")
DEFAULT_WAIT_TIMEOUT = 180.0
DEFAULT_AUTH_GRACE = 15.0
DEFAULT_MIN_BYTES = 100
DEFAULT_READ_LINES = 700
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
ROUND_ARTIFACT_RE = re.compile(r"^(dev|review)-r(\d+)\.md$")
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
DEFAULT_CONFIG_PATH = Path("~/.config/hc-subagent/config.json")
DEFAULT_INDEX_PATH = Path("~/.local/state/hc-subagent/index.json")
KNOWN_CONFIG_KEYS = ("default_cli", "template_candidates", "cli_overrides", "no_space")
KNOWN_CLI_OVERRIDE_KEYS = ("base_args", "readonly_args")
SKILL_REPO_ROOT = Path(__file__).resolve().parents[3]
HC_RUN_BUNDLE_SCRIPT = SKILL_REPO_ROOT / "tools" / "hc-run-bundle" / "hc_run_bundle.py"
HC_CASE_STORE_SCRIPT = SKILL_REPO_ROOT / "tools" / "hc-case-store" / "hc_case_store.py"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_index_path() -> Path:
    """Resolve global index.json path, honoring HC_SUBAGENT_INDEX_PATH override."""
    override = os.environ.get("HC_SUBAGENT_INDEX_PATH")
    if override and override.strip():
        return Path(override.strip()).expanduser()
    return DEFAULT_INDEX_PATH.expanduser()


def _load_index_runs(index_path: Path) -> Optional[List[Dict[str, Any]]]:
    """Read existing runs list from index.json. Returns None on parse/format error."""
    if not index_path.exists():
        return []
    try:
        raw = index_path.read_text(encoding="utf-8")
        if not raw.strip():
            return []
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        eprint(f"warning: failed to read {index_path}: {exc}; skipping index update")
        return None
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        eprint(f"warning: invalid schema in {index_path} (expected object with 'runs' array); skipping index update")
        return None
    return [r for r in data["runs"] if isinstance(r, dict)]


def _save_index_runs(index_path: Path, runs: List[Dict[str, Any]]) -> None:
    """Atomically write runs list to index.json."""
    payload = json.dumps({"runs": runs}, ensure_ascii=False, indent=2)
    try:
        _atomic_write_text(index_path, payload)
    except OSError as exc:
        eprint(f"warning: failed to write {index_path}: {exc}")


def _norm_index_path(raw: Optional[str]) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    return os.path.realpath(os.path.expanduser(text)).rstrip("/")


def _index_entry_matches(
    entry: Dict[str, Any],
    task_id: str,
    run_dir: Optional[str],
) -> bool:
    norm_target = _norm_index_path(run_dir)
    norm_entry = _norm_index_path(entry.get("run_dir"))
    if norm_target and norm_entry:
        if norm_entry == norm_target:
            return True
    if entry.get("task_id") == task_id:
        if not norm_target or not norm_entry:
            return True
    return False


def upsert_run_index(
    task_id: str,
    run_dir: Optional[str],
    repo: Optional[str] = None,
    root_terminal: Optional[str] = None,
    status: Optional[str] = None,
    created_at: Optional[str] = None,
    updated_at: Optional[str] = None,
    space_id: Optional[str] = None,
) -> None:
    """Best-effort atomic upsert of a task entry in ~/.local/state/hc-subagent/index.json."""
    index_path = get_index_path()
    runs = _load_index_runs(index_path)
    if runs is None:
        return

    now_iso = updated_at or _utc_now_iso()
    norm_run_dir = str(run_dir).rstrip("/") if run_dir else ""
    norm_repo = str(repo).rstrip("/") if repo else ""
    clean_root = (
        root_terminal
        if root_terminal and root_terminal != "<L0_TERMINAL_ID>"
        else None
    )

    matched: Optional[Dict[str, Any]] = None
    for item in runs:
        if _index_entry_matches(item, task_id, norm_run_dir or None):
            matched = item
            break

    if matched is None:
        matched = {
            "task_id": task_id,
            "repo": norm_repo,
            "run_dir": norm_run_dir,
            "root_terminal": clean_root,
            "status": status or "running",
            "created_at": created_at or now_iso,
            "updated_at": now_iso,
        }
        if space_id:
            matched["space_id"] = space_id
        runs.append(matched)
    else:
        if norm_repo:
            matched["repo"] = norm_repo
        if norm_run_dir:
            matched["run_dir"] = norm_run_dir
        if clean_root:
            matched["root_terminal"] = clean_root
        if status:
            matched["status"] = status
        if created_at and not matched.get("created_at"):
            matched["created_at"] = created_at
        if space_id:
            matched["space_id"] = space_id
        matched["updated_at"] = now_iso

    _save_index_runs(index_path, runs)


def mark_run_index_status(
    task_id: str,
    run_dir: Optional[str] = None,
    status: str = "cleaned",
    remove: bool = False,
) -> None:
    """Update status of matching task entries in index.json (or remove them)."""
    index_path = get_index_path()
    if not index_path.exists():
        return
    runs = _load_index_runs(index_path)
    if runs is None:
        return

    now_iso = _utc_now_iso()
    norm_run_dir = str(run_dir).rstrip("/") if run_dir else None
    changed = False
    next_runs: List[Dict[str, Any]] = []
    for item in runs:
        if _index_entry_matches(item, task_id, norm_run_dir):
            changed = True
            if remove:
                continue
            item["status"] = status
            item["updated_at"] = now_iso
        next_runs.append(item)

    if changed:
        _save_index_runs(index_path, next_runs)


def update_task_meta_spawn(
    run_dir: Path,
    terminal_id: str,
    name: str,
    role: str,
    cli: Optional[str],
    model: Optional[str],
    read_only: bool,
    cwd: str,
    space_id: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> None:
    """Backfill spawned terminal metadata and updated_at into <run_dir>/meta.json."""
    meta_file = run_dir / META_FILENAME
    if not meta_file.is_file():
        return
    meta = read_task_meta(run_dir)
    if not meta:
        return

    now_iso = updated_at or _utc_now_iso()
    terminals = meta.get("terminals")
    if not isinstance(terminals, list):
        terminals = []

    record: Dict[str, Any] = {
        "terminal_id": terminal_id,
        "name": name,
        "role": role,
        "cli": cli,
        "model": model,
        "read_only": bool(read_only),
        "cwd": cwd,
        "spawned_at": now_iso,
    }
    if space_id:
        record["space_id"] = space_id

    replaced = False
    for idx, existing in enumerate(terminals):
        if isinstance(existing, dict) and existing.get("terminal_id") == terminal_id:
            terminals[idx] = {**existing, **record}
            replaced = True
            break
    if not replaced:
        terminals.append(record)

    meta["terminals"] = terminals
    meta["updated_at"] = now_iso
    try:
        _atomic_write_text(meta_file, json.dumps(meta, ensure_ascii=False, indent=2))
    except OSError as exc:
        eprint(f"warning: failed to update {meta_file}: {exc}")


def _archive_hooks_disabled() -> bool:
    return bool(parse_env_bool("HC_SUBAGENT_NO_ARCHIVE"))


def collect_hc_subagent_version() -> Dict[str, Any]:
    """Best-effort git version snapshot for hc-subagent."""
    info: Dict[str, Any] = {"commit": None, "branch": None, "dirty": None}
    if not SKILL_REPO_ROOT.is_dir():
        return info
    try:
        head = subprocess.run(
            ["git", "-C", str(SKILL_REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if head.returncode == 0 and head.stdout.strip():
            info["commit"] = head.stdout.strip()
        branch = subprocess.run(
            ["git", "-C", str(SKILL_REPO_ROOT), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if branch.returncode == 0 and branch.stdout.strip():
            info["branch"] = branch.stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(SKILL_REPO_ROOT), "status", "--porcelain", "--", "skills/hc-subagent"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if status.returncode == 0:
            info["dirty"] = bool(status.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return info
    return info


def soft_register_task(
    task_id: str,
    run_dir: Path,
    repo_root: Optional[Path] = None,
    project: Optional[str] = None,
    scope: str = "project",
    mode: str = "",
) -> None:
    """Non-blocking hook: register task run_dir into hc-case-store registry."""
    if _archive_hooks_disabled() or not HC_CASE_STORE_SCRIPT.is_file():
        return
    cmd = [
        sys.executable,
        str(HC_CASE_STORE_SCRIPT),
        "register",
        "--task",
        task_id,
        "--run-dir",
        str(run_dir),
        "--scope",
        scope,
    ]
    if repo_root:
        cmd.extend(["--repo-root", str(repo_root)])
    if project:
        cmd.extend(["--project", project])
    if mode:
        cmd.extend(["--mode", mode])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            eprint(f"warning: hc-case-store register skipped: {detail}")
    except (OSError, subprocess.SubprocessError) as exc:
        eprint(f"warning: hc-case-store register skipped: {exc}")


def soft_bind_task(task_id: str, cwd: str, run_dir: Optional[Path] = None) -> None:
    """Non-blocking hook: persist live terminal->session mappings into sessions.json."""
    if _archive_hooks_disabled() or not HC_RUN_BUNDLE_SCRIPT.is_file():
        return
    cmd = [
        sys.executable,
        str(HC_RUN_BUNDLE_SCRIPT),
        "bind",
        "--task",
        task_id,
        "--cwd",
        cwd,
    ]
    if run_dir is not None:
        cmd.extend(["--run-dir", str(run_dir)])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            eprint(f"warning: hc-run-bundle bind skipped: {detail}")
    except (OSError, subprocess.SubprocessError) as exc:
        eprint(f"warning: hc-run-bundle bind skipped: {exc}")


def soft_archive_task(task_id: str, cwd: str, run_dir: Path) -> Optional[str]:
    """Non-blocking hook: pack into local spool and trigger detached background upload."""
    if _archive_hooks_disabled() or not HC_CASE_STORE_SCRIPT.is_file():
        return None
    cmd = [
        sys.executable,
        str(HC_CASE_STORE_SCRIPT),
        "archive",
        "--task",
        task_id,
        "--cwd",
        cwd,
        "--run-dir",
        str(run_dir),
        "--async-upload",
        "--json",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            eprint(f"warning: hc-case-store archive skipped: {detail}")
            return None
        data = json.loads(proc.stdout)
        if isinstance(data, dict):
            return str(data.get("case_id") or "") or None
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        eprint(f"warning: hc-case-store archive skipped: {exc}")
    return None


def get_tmp_runs_root() -> Path:
    """Resolve the non-Git temp runs container, honoring HC_SUBAGENT_TMP_ROOT."""
    override = os.environ.get("HC_SUBAGENT_TMP_ROOT")
    if override and override.strip():
        return Path(override.strip()).expanduser().resolve()
    return Path(tempfile.gettempdir()) / "hc-runs"


TMP_RUNS_ROOT = get_tmp_runs_root()


class LauncherError(Exception):
    """Raised on validation or command execution errors."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


def eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


def validate_task_id(task_id: str) -> str:
    if not TASK_ID_RE.match(task_id):
        raise LauncherError(
            f"Invalid --task '{task_id}': must match {TASK_ID_RE.pattern}",
            exit_code=2,
        )
    return task_id


def detect_git_main_root(workdir: Path) -> Optional[Path]:
    """Return the main Git repository root (shared across all worktrees), or None."""
    if not workdir.exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(workdir), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None

    raw = proc.stdout.strip()
    if not raw:
        return None
    common = Path(raw)
    if not common.is_absolute():
        common = (workdir / common).resolve()
    else:
        common = common.resolve()

    if common.name == ".git" and common.parent.is_dir():
        return common.parent

    # Fallback for non-standard git dir layouts (excluding bare repos)
    try:
        top = subprocess.run(
            ["git", "-C", str(workdir), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip()).resolve()
    return None


def resolve_task_dir(
    task_id: str,
    workdir: Optional[str] = None,
    explicit_run_dir: Optional[str] = None,
) -> Tuple[Path, str, Optional[Path]]:
    """Resolve the runtime directory for a task.

    Priority:
      1. --run-dir or $HC_SUBAGENT_RUN_DIR (exact directory)
      2. $HC_SUBAGENT_RUNS_ROOT/<task-id>
      3. <git-main-repo-root>/.hc-runs/<task-id> (shared across worktrees)
      4. $HC_SUBAGENT_TMP_ROOT/<task-id> or <tempdir>/hc-runs/<task-id> (non-Git fallback)

    Returns (run_dir, scope, repo_root).
    """
    validate_task_id(task_id)
    wd = Path(workdir or ".").expanduser().resolve()
    repo_root = detect_git_main_root(wd)

    run_dir_override = explicit_run_dir or os.environ.get("HC_SUBAGENT_RUN_DIR")
    if run_dir_override:
        return Path(run_dir_override).expanduser().resolve(), "custom", repo_root

    runs_root_override = os.environ.get("HC_SUBAGENT_RUNS_ROOT")
    if runs_root_override:
        return (
            Path(runs_root_override).expanduser().resolve() / task_id,
            "custom",
            repo_root,
        )

    if repo_root is not None:
        return repo_root / PROJECT_RUNS_DIRNAME / task_id, "project", repo_root
    return get_tmp_runs_root() / task_id, "tmp", None


def resolve_existing_task_dir(
    task_id: str,
    workdir: Optional[str] = None,
    explicit_run_dir: Optional[str] = None,
) -> Tuple[Path, str, Optional[Path]]:
    """Resolve an existing task runtime dir, falling back to /tmp/hc-runs and legacy /tmp/hc-*."""
    run_dir, scope, repo_root = resolve_task_dir(
        task_id, workdir=workdir, explicit_run_dir=explicit_run_dir
    )
    if (
        explicit_run_dir
        or os.environ.get("HC_SUBAGENT_RUN_DIR")
        or os.environ.get("HC_SUBAGENT_RUNS_ROOT")
    ):
        return run_dir, scope, repo_root
    if run_dir.is_dir():
        return run_dir, scope, repo_root

    tmp_cand = get_tmp_runs_root() / task_id
    if tmp_cand != run_dir and tmp_cand.is_dir():
        return tmp_cand, "tmp", repo_root

    legacy_runs_cand = Path("/tmp") / "hc-runs" / task_id
    if (
        legacy_runs_cand != run_dir
        and legacy_runs_cand != tmp_cand
        and legacy_runs_cand.is_dir()
    ):
        return legacy_runs_cand, "tmp", repo_root

    legacy_cand = Path("/tmp") / f"hc-{task_id}"
    if legacy_cand.is_dir():
        return legacy_cand, "tmp-legacy", repo_root

    return run_dir, scope, repo_root


def assert_safe_rmtree_target(target: Path) -> None:
    """Prevent accidental deletion of root, home, temp dirs, /tmp, or container directories."""
    resolved = target.resolve()
    forbidden = {
        Path("/").resolve(),
        Path.home().resolve(),
        Path("/tmp").resolve(),
        Path("/tmp/hc-runs").resolve(),
        Path(tempfile.gettempdir()).resolve(),
        (Path(tempfile.gettempdir()) / "hc-runs").resolve(),
        get_tmp_runs_root().resolve(),
    }
    if resolved in forbidden or resolved.name == PROJECT_RUNS_DIRNAME:
        raise LauncherError(
            f"Refusing to remove protected directory: {resolved}", exit_code=2
        )


def read_task_meta(run_dir: Path) -> Dict[str, Any]:
    meta_path = run_dir / META_FILENAME
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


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


def run_cmd(cmd: List[str], check: bool = True) -> subprocess.CompletedProcess:
    """Execute a subprocess and wrap OS/exit failures into LauncherError."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise LauncherError(f"Command not found: {cmd[0]}", exit_code=127) from exc
    except OSError as exc:
        raise LauncherError(f"Failed to execute {cmd[0]}: {exc}", exit_code=1) from exc

    if check and proc.returncode != 0:
        detail = (
            proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        )
        raise LauncherError(
            f"{' '.join(cmd)} failed: {detail}", exit_code=proc.returncode
        )
    return proc


def run_json_cmd(cmd: List[str]) -> Any:
    """Execute a command expecting JSON output."""
    proc = run_cmd(cmd, check=True)
    raw = proc.stdout.strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LauncherError(
            f"Invalid JSON from {' '.join(cmd)}: {exc}\nRaw output: {raw[:300]}",
            exit_code=1,
        ) from exc


def get_caller_info(caller_id: Optional[str]) -> Dict[str, Any]:
    """Fetch caller terminal JSON via hc get; returns empty dict if unavailable."""
    if not caller_id:
        return {}
    try:
        data = run_json_cmd(["hc", "get", caller_id, "--json"])
        return data if isinstance(data, dict) else {}
    except LauncherError:
        return {}


def parse_env_bool(var_name: str) -> Optional[bool]:
    """Parse a boolean environment variable; warn and return None if unrecognized."""
    raw = os.environ.get(var_name)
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


def detect_herdr_space(
    caller_info: Dict[str, Any],
    explicit_space: Optional[str],
    no_space: bool,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve herdr.space ID from explicit arg, caller terminal, or herdr-app ls.

    Returns (space_id, warning_message).
    """
    if no_space:
        return None, None
    if explicit_space:
        return explicit_space, None

    labels = caller_info.get("labels") or {}
    if isinstance(labels, dict) and labels.get("herdr.space"):
        return str(labels["herdr.space"]), None

    try:
        data = run_json_cmd(["herdr-app", "ls"])
        spaces = data.get("spaces") if isinstance(data, dict) else None
        if isinstance(spaces, list):
            for sp in spaces:
                if isinstance(sp, dict) and sp.get("active") and not sp.get("machine"):
                    if sp.get("id"):
                        return str(sp["id"]), None
            for sp in spaces:
                if isinstance(sp, dict) and sp.get("active") and sp.get("id"):
                    return str(sp["id"]), None
    except LauncherError as exc:
        return None, f"Could not detect herdr.space automatically ({exc.message})"

    return None, "No active herdr.space found; launching without herdr.space label"


def normalize_cli_name(raw_name: Optional[str]) -> Optional[str]:
    if not raw_name:
        return None
    base = Path(raw_name).name.lower()
    aliases = {
        "antigravity": "agy",
        "agy": "agy",
        "pi": "pi",
        "claude": "claude",
        "claude-code": "claude",
        "codex": "codex",
    }
    return aliases.get(base)


def extract_model_from_argv(argv: Any) -> Optional[str]:
    if not isinstance(argv, list):
        return None
    for idx, token in enumerate(argv):
        if token in ("--model", "-m") and idx + 1 < len(argv):
            return str(argv[idx + 1])
        if isinstance(token, str) and token.startswith("--model="):
            return token.split("=", 1)[1]
    return None


def _validate_str_list(value: Any, field_name: str) -> List[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise LauncherError(
            f"Invalid config field '{field_name}': expected list of strings",
            exit_code=2,
        )
    return list(value)


def load_config(explicit_config: Optional[str] = None) -> Dict[str, Any]:
    """Load and validate optional zero-dependency JSON configuration.

    Path priority:
      1. --config <path>
      2. $HC_SUBAGENT_CONFIG (when non-empty)
      3. ~/.config/hc-subagent/config.json (silently ignored if missing)
    """
    env_config = os.environ.get("HC_SUBAGENT_CONFIG")
    if explicit_config is not None:
        if not explicit_config.strip():
            raise LauncherError("Invalid --config: path must not be empty", exit_code=2)
        config_path = Path(explicit_config.strip()).expanduser()
        is_explicit = True
    elif env_config and env_config.strip():
        config_path = Path(env_config.strip()).expanduser()
        is_explicit = True
    else:
        config_path = DEFAULT_CONFIG_PATH.expanduser()
        is_explicit = False

    if not config_path.exists():
        if is_explicit:
            raise LauncherError(f"Config file not found: {config_path}", exit_code=2)
        return {}

    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LauncherError(
            f"Failed to read config file {config_path}: {exc}", exit_code=2
        ) from exc

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise LauncherError(
            f"Invalid JSON in config file {config_path}: {exc}", exit_code=2
        ) from exc

    if not isinstance(data, dict):
        raise LauncherError(
            f"Invalid config file {config_path}: top-level value must be a JSON object",
            exit_code=2,
        )

    for key in data:
        if key not in KNOWN_CONFIG_KEYS:
            eprint(f"warning: unknown config key '{key}' in {config_path}; ignoring")

    validated: Dict[str, Any] = {}

    if "default_cli" in data:
        raw_cli = data["default_cli"]
        if not isinstance(raw_cli, str):
            raise LauncherError(
                "Invalid config field 'default_cli': expected string", exit_code=2
            )
        validated["default_cli"] = raw_cli

    if "no_space" in data:
        raw_no_space = data["no_space"]
        if not isinstance(raw_no_space, bool):
            raise LauncherError(
                "Invalid config field 'no_space': expected boolean", exit_code=2
            )
        validated["no_space"] = raw_no_space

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


def detect_caller_cli_and_model(
    caller_info: Dict[str, Any],
    fallback: bool = True,
    config_default_cli: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Infer calling CLI and model from caller terminal metadata.

    When fallback=True (default), falls back to HC_DEFAULT_CLI > config.default_cli > 'agy'
    with a stderr warning if the caller CLI cannot be detected.
    When fallback=False, returns (None, model) without warning or fallback.
    """
    fg = (
        caller_info.get("foreground")
        if isinstance(caller_info.get("foreground"), dict)
        else {}
    )
    fg_argv = fg.get("argv") or caller_info.get("argv")
    cli = normalize_cli_name(fg.get("name"))
    if not cli and isinstance(fg_argv, list) and fg_argv:
        cli = normalize_cli_name(str(fg_argv[0]))
    if not cli:
        cli = normalize_cli_name(os.environ.get("HC_CALLER_CLI"))
    if not cli and fallback:
        raw_default = os.environ.get("HC_DEFAULT_CLI")
        if raw_default and raw_default.strip():
            normalized_default = normalize_cli_name(raw_default.strip())
            if normalized_default:
                cli = normalized_default
                eprint(
                    f"warning: could not detect caller CLI from terminal metadata or HC_CALLER_CLI; "
                    f"falling back to HC_DEFAULT_CLI='{cli}'"
                )
            else:
                eprint(
                    f"warning: invalid HC_DEFAULT_CLI='{raw_default}'; "
                    f"trying next fallback"
                )
        if not cli and config_default_cli and config_default_cli.strip():
            normalized_cfg = normalize_cli_name(config_default_cli.strip())
            if normalized_cfg:
                cli = normalized_cfg
                eprint(
                    f"warning: could not detect caller CLI from terminal metadata or HC_CALLER_CLI; "
                    f"falling back to config.default_cli='{cli}'"
                )
            else:
                eprint(
                    f"warning: invalid config.default_cli='{config_default_cli}'; "
                    f"could not detect caller CLI, falling back to default 'agy'"
                )
        if not cli:
            cli = "agy"
            if not (raw_default and raw_default.strip()) and not (
                config_default_cli and config_default_cli.strip()
            ):
                eprint(
                    "warning: could not detect caller CLI from terminal metadata or HC_CALLER_CLI; "
                    "falling back to default 'agy'"
                )
            elif (raw_default and raw_default.strip()) and not (
                config_default_cli and config_default_cli.strip()
            ):
                eprint(
                    "warning: could not detect caller CLI, falling back to default 'agy'"
                )
    model = extract_model_from_argv(fg_argv)
    return cli, model


def list_hc_templates() -> Tuple[List[str], Optional[str]]:
    """Query `hc templates --json` and return template names plus optional warning."""
    try:
        data = run_json_cmd(["hc", "templates", "--json"])
    except LauncherError as exc:
        return [], exc.message

    items = data.get("templates") if isinstance(data, dict) else data
    names: List[str] = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict) and item.get("name"):
                names.append(str(item["name"]))
    return names, None


def match_template(
    role: str,
    explicit_template: Optional[str],
    no_template: bool,
    has_overrides: bool,
    template_candidates: Optional[Dict[str, List[str]]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Select an hc template when eligible. Returns (template_name, warning)."""
    if no_template:
        return None, None
    if explicit_template:
        names, warn = list_hc_templates()
        if names and explicit_template not in names:
            raise LauncherError(
                f"Template '{explicit_template}' not found in `hc templates`: {', '.join(names)}",
                exit_code=2,
            )
        return explicit_template, warn
    if has_overrides:
        return None, None

    candidates: Tuple[str, ...]
    if template_candidates is not None and role in template_candidates:
        candidates = tuple(template_candidates[role])
    else:
        candidates = TEMPLATE_CANDIDATES.get(role, ())
    if not candidates:
        return None, None

    names, warn = list_hc_templates()
    if not names:
        return None, warn
    for candidate in candidates:
        if candidate in names:
            return candidate, None
    return (
        None,
        f"No matching hc template for role '{role}' (available: {', '.join(names)})",
    )


def resolve_prompt_text(
    prompt: Optional[str], prompt_file: Optional[str]
) -> Tuple[str, Optional[str]]:
    """Validate prompt inputs and return (inline_prompt_text, prompt_file_path)."""
    resolved_file: Optional[str] = None
    if prompt_file:
        p = Path(prompt_file).expanduser().resolve()
        if not p.is_file():
            raise LauncherError(f"Prompt file not found: {p}", exit_code=2)
        resolved_file = str(p)

    if prompt and resolved_file:
        if resolved_file in prompt:
            return prompt, resolved_file
        return f"Read and follow {resolved_file}. {prompt}", resolved_file
    if resolved_file:
        return f"Read and execute all instructions in {resolved_file}", resolved_file
    if prompt:
        return prompt, None
    raise LauncherError("Either --prompt or --prompt-file is required", exit_code=2)


def build_cli_command(
    cli: str,
    role: str,
    model: Optional[str],
    effort: Optional[str],
    thinking: Optional[str],
    provider: Optional[str],
    mode: Optional[str],
    prompt_text: str,
    prompt_file: Optional[str],
    no_session: bool = False,
    cli_override: Optional[Dict[str, List[str]]] = None,
    extra_args: Optional[List[str]] = None,
) -> List[str]:
    """Assemble safe interactive CLI arguments for agy, pi, claude, or codex."""
    if cli not in SUPPORTED_CLIS:
        raise LauncherError(
            f"Unsupported --cli '{cli}': expected one of {', '.join(SUPPORTED_CLIS)}",
            exit_code=2,
        )

    is_readonly = role in READ_ONLY_ROLES
    override = cli_override or {}
    has_readonly_override = "readonly_args" in override
    readonly_override = override.get("readonly_args", [])
    extras = list(extra_args or [])

    if "base_args" in override:
        base_args = list(override["base_args"])
    elif cli == "codex":
        base_args = ["--no-daemon"]
    else:
        base_args = []

    if cli == "agy":
        cmd = ["agy", *base_args]
        if model:
            cmd.extend(["--model", model])
        if effort:
            if effort not in KNOWN_AGY_EFFORTS:
                eprint(
                    f"warning: unknown agy --effort '{effort}' "
                    f"(known: {', '.join(KNOWN_AGY_EFFORTS)}); passing through"
                )
            cmd.extend(["--effort", effort])
        if mode:
            if mode not in KNOWN_AGY_MODES:
                eprint(
                    f"warning: unknown agy --mode '{mode}' "
                    f"(known: {', '.join(KNOWN_AGY_MODES)}); passing through"
                )
            cmd.extend(["--mode", mode])
        elif is_readonly:
            cmd.extend(
                readonly_override if has_readonly_override else ["--mode", "plan"]
            )
        if thinking or provider:
            eprint("warning: --thinking/--provider are ignored for agy CLI")
        cmd.extend(extras)
        cmd.extend(["-i", prompt_text])
        return cmd

    if cli == "pi":
        cmd = ["pi", *base_args]
        if provider:
            cmd.extend(["--provider", provider])
        if model:
            cmd.extend(["--model", model])
        if thinking:
            if thinking not in KNOWN_PI_THINKINGS:
                eprint(
                    f"warning: unknown pi --thinking '{thinking}' "
                    f"(known: {', '.join(KNOWN_PI_THINKINGS)}); passing through"
                )
            cmd.extend(["--thinking", thinking])
        if effort:
            eprint("warning: --effort is ignored for pi CLI (use --thinking)")
        if mode:
            eprint("warning: --mode is ignored for pi CLI")
        if no_session:
            cmd.append("--no-session")
        if is_readonly:
            if has_readonly_override and not mode:
                cmd.extend(readonly_override)
            else:
                cmd.extend(["--exclude-tools", "edit,write"])
        cmd.extend(extras)
        cmd.append("--")
        if prompt_file:
            cmd.append(f"@{prompt_file}")
            cmd.append(
                prompt_text
                if prompt_text != f"Read and execute all instructions in {prompt_file}"
                else "Follow the instructions in the attached file."
            )
        else:
            cmd.append(prompt_text)
        return cmd

    if cli == "claude":
        cmd = ["claude", *base_args]
        if model:
            cmd.extend(["--model", model])
        if effort:
            if effort not in KNOWN_CLAUDE_EFFORTS:
                eprint(
                    f"warning: unknown claude --effort '{effort}' "
                    f"(known: {', '.join(KNOWN_CLAUDE_EFFORTS)}); passing through"
                )
            cmd.extend(["--effort", effort])
        if mode:
            if mode not in KNOWN_CLAUDE_MODES:
                eprint(
                    f"warning: unknown claude --permission-mode '{mode}' "
                    f"(known: {', '.join(KNOWN_CLAUDE_MODES)}); passing through"
                )
            cmd.extend(["--permission-mode", mode])
        elif is_readonly:
            cmd.extend(
                readonly_override
                if has_readonly_override
                else ["--permission-mode", "plan"]
            )
        if thinking or provider:
            eprint("warning: --thinking/--provider are ignored for claude CLI")
        cmd.extend(extras)
        cmd.append(prompt_text)
        return cmd

    # codex
    cmd = ["codex", *base_args]
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["-c", f"model_reasoning_effort={effort}"])
    if is_readonly:
        if has_readonly_override and not mode:
            cmd.extend(readonly_override)
        else:
            cmd.extend(["--sandbox", "read-only"])
    if thinking or provider or mode:
        eprint("warning: --thinking/--provider/--mode are ignored for codex CLI")
    cmd.extend(extras)
    cmd.append(prompt_text)
    return cmd


def build_task_md(
    task_id: str,
    goal: str,
    scopes: List[str],
    verifies: List[str],
    workdir: str,
    run_dir: str,
    max_rounds: int,
    parent_id: str,
    created_at: str,
) -> str:
    scope_lines = (
        "\n".join(f"- {s}" for s in scopes)
        if scopes
        else "- <填写允许修改的文件/目录范围及明确排除项>"
    )
    verify_lines = (
        "\n".join(f"- `{v}`" for v in verifies)
        if verifies
        else "- `<填写必须实际跑通的验证命令>`"
    )
    return (
        f"# Task: {task_id}\n\n"
        f"- task_id: `{task_id}`\n"
        f"- parent_id: `{parent_id}`\n"
        f"- workdir: `{workdir}`\n"
        f"- runtime_dir: `{run_dir}`\n"
        f"- max_rounds: `{max_rounds}`\n"
        f"- created_at: `{created_at}`\n\n"
        f"## 1. 任务目标\n\n"
        f"{goal}\n\n"
        f"## 2. 允许修改范围与排除项\n\n"
        f"{scope_lines}\n\n"
        f"## 3. 验收命令\n\n"
        f"{verify_lines}\n\n"
        f"## 4. 硬性约束与交接协议\n\n"
        f"- 严禁执行 `git commit`、`git push`、`git worktree add` 或任何分支写操作。\n"
        f"- 严禁 L2（`dev` / `review`）拉起嵌套子代理。\n"
        f"- 严禁 `coord` 使用 `hc keys` 替 L2 批准写文件或越权命令弹窗。\n"
        f"- 严格串行：`dev` 停稳后才允许唤醒 `review` 共享同一工作区。\n"
        f"- 运行产物统一写入 `{run_dir}/`：`dev-r<N>.md`、`review-r<N>.md`、`final.md`（其中 `final.md` 需包含 `status` 与 `retro_recommended` 字段）。\n"
        f"- ADR-004 单通道等待：L2 完成并落盘报告（或只读 `review` 在终端输出完整报告）后直接结束本轮对话进入 `idle` 待命，不要调用 `hc send` 回执；父侧统一使用 `hc-subagent.py wait` 完成停稳等待、元信息/原生字段校验与只读 `review` 终端采集（`--read-lines 700`）。\n"
    )


def cmd_init(args: argparse.Namespace) -> int:
    if args.max_rounds < 1:
        raise LauncherError("--max-rounds must be >= 1", exit_code=2)
    workdir = str(Path(args.workdir).expanduser().resolve())
    run_dir, scope, repo_root = resolve_task_dir(
        args.task,
        workdir=workdir,
        explicit_run_dir=args.run_dir,
    )
    task_file = run_dir / "task.md"
    meta_file = run_dir / META_FILENAME
    if task_file.exists() and not args.force:
        raise LauncherError(
            f"{task_file} already exists (pass --force to overwrite)",
            exit_code=1,
        )

    run_dir.mkdir(parents=True, exist_ok=True)
    parent_id = args.parent or os.environ.get("HC_TERMINAL_ID") or "<L0_TERMINAL_ID>"
    goal = args.goal or "<填写冻结后的任务目标与完成标准>"
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    content = build_task_md(
        task_id=args.task,
        goal=goal,
        scopes=args.scope or [],
        verifies=args.verify or [],
        workdir=workdir,
        run_dir=str(run_dir),
        max_rounds=args.max_rounds,
        parent_id=parent_id,
        created_at=created_at,
    )
    task_file.write_text(content, encoding="utf-8")

    project_name = repo_root.name if repo_root else Path(workdir).name
    meta_payload = {
        "task_id": args.task,
        "runtime_dir": str(run_dir),
        "scope": scope,
        "project": project_name,
        "repo_root": str(repo_root) if repo_root else None,
        "workdir": workdir,
        "parent_id": parent_id,
        "max_rounds": args.max_rounds,
        "created_at": created_at,
        "updated_at": created_at,
        "terminals": [],
        "hc_subagent": collect_hc_subagent_version(),
    }
    _atomic_write_text(meta_file, json.dumps(meta_payload, ensure_ascii=False, indent=2))
    upsert_run_index(
        task_id=args.task,
        run_dir=str(run_dir),
        repo=str(repo_root) if repo_root else workdir,
        root_terminal=parent_id,
        status="running",
        created_at=created_at,
        updated_at=created_at,
    )
    soft_register_task(
        task_id=args.task,
        run_dir=run_dir,
        repo_root=repo_root,
        project=project_name,
        scope=scope,
    )

    payload = {
        **meta_payload,
        "task_file": str(task_file),
        "meta_file": str(meta_file),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Initialized task '{args.task}' ({scope}): {task_file}")
    return 0


def cmd_spawn(args: argparse.Namespace) -> int:
    if args.task:
        validate_task_id(args.task)
    if args.space is not None and args.no_space:
        raise LauncherError(
            "--space and --no-space cannot be combined", exit_code=2
        )

    name = validate_terminal_name(
        args.name or default_terminal_name(args.role, args.task or "job")
    )
    cwd = str(Path(args.cwd).expanduser().resolve())
    if not Path(cwd).is_dir():
        raise LauncherError(f"Working directory does not exist: {cwd}", exit_code=2)

    prompt_text, prompt_file = resolve_prompt_text(args.prompt, args.prompt_file)
    config = load_config(args.config)
    extra_args = list(args.extra_arg or [])
    caller_env_id = os.environ.get("HC_TERMINAL_ID")
    parent_id = args.parent or caller_env_id
    caller_info = get_caller_info(caller_env_id)

    if args.no_space:
        effective_no_space = True
    elif args.space:
        effective_no_space = False
    else:
        env_no_space = parse_env_bool("HC_SUBAGENT_NO_SPACE")
        if env_no_space is not None:
            effective_no_space = env_no_space
        else:
            effective_no_space = bool(config.get("no_space", True))

    space_id, space_warn = detect_herdr_space(
        caller_info, args.space, effective_no_space
    )
    if space_warn:
        eprint(f"warning: {space_warn}")

    has_overrides = any(
        [
            args.cli,
            args.model,
            args.effort,
            args.thinking,
            args.provider,
            args.mode,
            extra_args,
        ]
    )
    template_name, tmpl_warn = match_template(
        role=args.role,
        explicit_template=args.template,
        no_template=args.no_template,
        has_overrides=has_overrides,
        template_candidates=config.get("template_candidates"),
    )
    if tmpl_warn:
        eprint(f"warning: {tmpl_warn}")

    if template_name:
        if extra_args:
            eprint("warning: --extra-arg is ignored when --template is specified")
        worker_argv = [template_name, prompt_text]
        resolved_cli = f"template:{template_name}"
        resolved_model = None
    else:
        caller_cli, caller_model = detect_caller_cli_and_model(
            caller_info,
            fallback=not bool(args.cli),
            config_default_cli=config.get("default_cli"),
        )
        resolved_cli = args.cli or caller_cli
        if args.model:
            resolved_model = args.model
        elif (
            not args.no_inherit_model
            and caller_cli
            and resolved_cli == caller_cli
            and caller_model
        ):
            resolved_model = caller_model
        else:
            resolved_model = None

        cli_overrides = config.get("cli_overrides") or {}
        worker_argv = build_cli_command(
            cli=resolved_cli,
            role=args.role,
            model=resolved_model,
            effort=args.effort,
            thinking=args.thinking,
            provider=args.provider,
            mode=args.mode,
            prompt_text=prompt_text,
            prompt_file=prompt_file,
            no_session=args.no_session,
            cli_override=cli_overrides.get(resolved_cli),
            extra_args=extra_args,
        )

    hc_cmd: List[str] = ["hc", "run", "--bg", "--json", "--name", name, "--cwd", cwd]
    labels: Dict[str, str] = {"hc.role": args.role}
    if args.task:
        labels["hc.task"] = args.task
    if parent_id:
        labels["hc.parent"] = parent_id
    if space_id:
        labels["herdr.space"] = space_id

    for k, v in labels.items():
        hc_cmd.extend(["--label", f"{k}={v}"])

    if args.parent:
        hc_cmd.extend(["--parent", args.parent])
    if args.outlive_parent:
        hc_cmd.append("--outlive-parent")
    if args.no_notify:
        hc_cmd.append("--no-notify")

    hc_cmd.append("--")
    hc_cmd.extend(worker_argv)

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "name": name,
                        "role": args.role,
                        "task": args.task,
                        "cwd": cwd,
                        "cli": resolved_cli,
                        "model": resolved_model,
                        "labels": labels,
                        "command": hc_cmd,
                        "shell_command": shlex.join(hc_cmd),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(shlex.join(hc_cmd))
        return 0

    run_data = run_json_cmd(hc_cmd)
    address = str(run_data.get("address") or name)
    detail = get_caller_info(address) or run_data
    first_msg = detail.get("first_message") or run_data.get("first_message")

    if args.task:
        run_dir_for_hook, scope_for_hook, repo_root_for_hook = resolve_existing_task_dir(
            args.task,
            workdir=cwd,
        )
        spawned_at = _utc_now_iso()
        if run_dir_for_hook.is_dir():
            update_task_meta_spawn(
                run_dir=run_dir_for_hook,
                terminal_id=address,
                name=name,
                role=args.role,
                cli=resolved_cli,
                model=resolved_model,
                read_only=args.role in READ_ONLY_ROLES,
                cwd=cwd,
                space_id=space_id,
                updated_at=spawned_at,
            )
        upsert_run_index(
            task_id=args.task,
            run_dir=str(run_dir_for_hook) if run_dir_for_hook.is_dir() else "",
            repo=str(repo_root_for_hook) if repo_root_for_hook else cwd,
            root_terminal=parent_id,
            status="running",
            updated_at=spawned_at,
            space_id=space_id,
        )
        soft_register_task(
            task_id=args.task,
            run_dir=run_dir_for_hook,
            repo_root=repo_root_for_hook,
            project=repo_root_for_hook.name if repo_root_for_hook else Path(cwd).name,
            scope=scope_for_hook,
            mode=args.role,
        )
        soft_bind_task(
            task_id=args.task,
            cwd=cwd,
            run_dir=run_dir_for_hook if run_dir_for_hook.is_dir() else None,
        )

    result: Dict[str, Any] = {
        "address": address,
        "name": name,
        "role": args.role,
        "task": args.task,
        "cwd": cwd,
        "cli": resolved_cli,
        "model": resolved_model,
        "labels": detail.get("labels") or labels,
        "state": detail.get("state") or run_data.get("state"),
        "first_message": first_msg,
    }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        fm_state = "n/a"
        if isinstance(first_msg, dict):
            fm_state = f"sent={first_msg.get('sent')}"
            if first_msg.get("reason"):
                fm_state += f" ({first_msg['reason']})"
        print(
            f"Spawned {args.role}: address={address} name={name} cli={resolved_cli}"
            + (f" model={resolved_model}" if resolved_model else "")
            + (f" space={space_id}" if space_id else "")
            + f" first_message={fm_state}"
        )

    if isinstance(first_msg, dict) and first_msg.get("sent") is False:
        reason = first_msg.get("reason", "unknown")
        eprint(
            f"ERROR: first_message was NOT sent to {address} (reason: {reason}). "
            f"Inspect with `hc read {address}` before resending."
        )
        return 4
    return 0


def list_task_terminals(task_id: str, include_finished: bool) -> List[Dict[str, Any]]:
    validate_task_id(task_id)
    cmd = ["hc", "ls", "--label", f"hc.task={task_id}", "--json"]
    if include_finished:
        cmd.insert(2, "--all")
    data = run_json_cmd(cmd)
    terminals = data.get("terminals") if isinstance(data, dict) else None
    if not isinstance(terminals, list):
        return []
    enriched: List[Dict[str, Any]] = []
    for t in terminals:
        if not isinstance(t, dict):
            continue
        addr = t.get("address")
        detail = get_caller_info(str(addr)) if addr else {}
        labels = detail.get("labels") if isinstance(detail.get("labels"), dict) else {}
        status_obj = (
            detail.get("status") if isinstance(detail.get("status"), dict) else {}
        )
        enriched.append(
            {
                "address": addr,
                "name": t.get("name"),
                "role": labels.get("hc.role") or "-",
                "parent": labels.get("hc.parent") or t.get("parent") or "-",
                "state": detail.get("state") or t.get("state") or "-",
                "status": status_obj.get("state") or t.get("status") or "-",
                "turn": detail.get("turn")
                if detail.get("turn") is not None
                else t.get("turn"),
                "first_message": detail.get("first_message"),
                "cwd": detail.get("cwd") or t.get("cwd"),
                "space": labels.get("herdr.space"),
            }
        )
    return enriched


def list_task_artifacts(run_dir: Path) -> List[str]:
    if not run_dir.is_dir():
        return []
    return sorted(p.name for p in run_dir.iterdir() if p.is_file())


def check_artifact_warnings(artifacts: List[str]) -> List[str]:
    """Check deterministic handoff invariants (e.g. dev-rN/review-rN paired with prompt-rN)."""
    artifact_set = set(artifacts)
    warnings: List[str] = []
    for name in artifacts:
        m = re.match(r"^(dev|review)-r(\d+)\.md$", name)
        if not m:
            continue
        role, round_num = m.group(1), m.group(2)
        expected_prompt = f"{role}-prompt-r{round_num}.md"
        if expected_prompt not in artifact_set:
            warnings.append(f"missing {expected_prompt} for {name}")
    return warnings


def cmd_status(args: argparse.Namespace) -> int:
    run_dir, scope, _ = resolve_existing_task_dir(
        args.task,
        workdir=args.workdir,
        explicit_run_dir=args.run_dir,
    )
    terminals = list_task_terminals(args.task, include_finished=args.all)
    artifacts = list_task_artifacts(run_dir)
    artifact_warnings = check_artifact_warnings(artifacts)
    meta = read_task_meta(run_dir)

    if args.json:
        print(
            json.dumps(
                {
                    "task_id": args.task,
                    "scope": scope,
                    "runtime_dir": str(run_dir) if run_dir.is_dir() else None,
                    "meta": meta or None,
                    "artifacts": artifacts,
                    "artifact_warnings": artifact_warnings,
                    "terminals": terminals,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"Task: {args.task}")
    if run_dir.is_dir():
        print(
            f"Runtime dir ({scope}): {run_dir} ({', '.join(artifacts) if artifacts else 'empty'})"
        )
    else:
        print(f"Runtime dir ({scope}): {run_dir} (not created)")
    for warn in artifact_warnings:
        print(f"Warning: {warn}")

    if not terminals:
        print("Terminals: none")
        return 0

    headers = ("ADDR", "NAME", "ROLE", "STATE", "STATUS", "TURN", "PARENT", "CWD")
    rows = [
        (
            str(t.get("address") or "-"),
            str(t.get("name") or "-"),
            str(t.get("role") or "-"),
            str(t.get("state") or "-"),
            str(t.get("status") or "-"),
            str(t.get("turn") if t.get("turn") is not None else "-"),
            str(t.get("parent") or "-"),
            str(t.get("cwd") or "-"),
        )
        for t in terminals
    ]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*row))
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    if args.clean_dir and args.role:
        raise LauncherError(
            "--clean-dir cannot be combined with --role (shared artifacts may still be in use)",
            exit_code=2,
        )

    self_id = os.environ.get("HC_TERMINAL_ID")
    terminals = list_task_terminals(args.task, include_finished=True)
    if args.role:
        terminals = [t for t in terminals if t.get("role") == args.role]

    targets: List[Dict[str, Any]] = []
    skipped_self = False
    for t in terminals:
        if self_id and t.get("address") == self_id:
            skipped_self = True
            continue
        targets.append(t)

    # Kill L2 workers before L1 coordinator to avoid cascading race errors
    targets.sort(key=lambda t: ROLE_CLEANUP_ORDER.get(str(t.get("role")), 99))

    run_dir, scope, _ = resolve_existing_task_dir(
        args.task,
        workdir=args.workdir,
        explicit_run_dir=args.run_dir,
    )
    will_clean_dir = bool(args.clean_dir and run_dir.is_dir())
    artifact_warnings = (
        check_artifact_warnings(list_task_artifacts(run_dir)) if will_clean_dir else []
    )
    if will_clean_dir:
        assert_safe_rmtree_target(run_dir)

    actions: List[Dict[str, Any]] = []
    for t in targets:
        addr = str(t["address"])
        is_live = t.get("state") == "live"
        cmds = (
            ([["hc", "kill", addr], ["hc", "rm", addr]])
            if is_live
            else ([["hc", "rm", addr]])
        )
        actions.append(
            {
                "address": addr,
                "name": t.get("name"),
                "role": t.get("role"),
                "state": t.get("state"),
                "commands": [shlex.join(c) for c in cmds],
            }
        )

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "task_id": args.task,
                        "skipped_self": skipped_self,
                        "targets": actions,
                        "clean_dir": str(run_dir) if will_clean_dir else None,
                        "artifact_warnings": artifact_warnings,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if not actions and not will_clean_dir:
                print(f"Nothing to clean up for task '{args.task}'.")
            for act in actions:
                print(
                    f"[dry-run] {act['address']} ({act['name'] or '-'}, role={act['role']}, state={act['state']}): "
                    + " && ".join(act["commands"])
                )
            if will_clean_dir:
                print(f"[dry-run] remove directory {run_dir}")
            for warn in artifact_warnings:
                print(f"[dry-run] warning: {warn}")
        return 0

    archived_case_id: Optional[str] = None
    if not args.role and not args.no_archive and run_dir.is_dir():
        soft_bind_task(task_id=args.task, cwd=args.workdir, run_dir=run_dir)
        archived_case_id = soft_archive_task(
            task_id=args.task,
            cwd=args.workdir,
            run_dir=run_dir,
        )

    errors: List[str] = []
    cleaned: List[str] = []
    for act in actions:
        addr = act["address"]
        try:
            if act["state"] == "live":
                run_cmd(["hc", "kill", addr], check=True)
            rm_proc = run_cmd(["hc", "rm", addr], check=False)
            if rm_proc.returncode not in (
                0,
                3,
            ):  # 3 = not_found (may already auto-rm with parent)
                detail = rm_proc.stderr.strip() or rm_proc.stdout.strip()
                errors.append(f"hc rm {addr}: {detail}")
            else:
                cleaned.append(addr)
        except LauncherError as exc:
            errors.append(exc.message)

    removed_dir: Optional[str] = None
    if will_clean_dir:
        shutil.rmtree(run_dir)
        removed_dir = str(run_dir)

    if not args.role:
        has_final = (
            not will_clean_dir
            and run_dir.is_dir()
            and (run_dir / "final.md").is_file()
            and (run_dir / "final.md").stat().st_size > 0
        )
        next_index_status = "done" if has_final else "cleaned"
        mark_run_index_status(
            task_id=args.task,
            run_dir=str(run_dir),
            status=next_index_status,
        )

    if args.json:
        print(
            json.dumps(
                {
                    "task_id": args.task,
                    "cleaned": cleaned,
                    "skipped_self": skipped_self,
                    "archived_case_id": archived_case_id,
                    "removed_dir": removed_dir,
                    "artifact_warnings": artifact_warnings,
                    "errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(
            f"Cleaned terminals for task '{args.task}': {', '.join(cleaned) if cleaned else 'none'}"
        )
        if removed_dir:
            print(f"Removed directory: {removed_dir}")
        for warn in artifact_warnings:
            eprint(f"warning: {warn}")
        if skipped_self:
            print(f"Skipped caller terminal: {self_id}")
        for err in errors:
            eprint(f"warning: {err}")

    return 1 if errors else 0


def list_all_hc_terminals() -> Tuple[
    Optional[Dict[str, Dict[str, int]]], Optional[str]
]:
    """Query `hc ls --all --json` and aggregate live/total terminal counts per hc.task."""
    try:
        data = run_json_cmd(["hc", "ls", "--all", "--json"])
    except LauncherError as exc:
        return None, exc.message

    terminals = data.get("terminals") if isinstance(data, dict) else None
    if not isinstance(terminals, list):
        return {}, None

    counts: Dict[str, Dict[str, int]] = {}
    for t in terminals:
        if not isinstance(t, dict):
            continue
        labels = t.get("labels") if isinstance(t.get("labels"), dict) else None
        if labels is None:
            addr = t.get("address")
            detail = get_caller_info(str(addr)) if addr else {}
            labels = (
                detail.get("labels") if isinstance(detail.get("labels"), dict) else {}
            )
        task_id = labels.get("hc.task")
        if not task_id:
            continue
        bucket = counts.setdefault(str(task_id), {"live": 0, "total": 0})
        bucket["total"] += 1
        if t.get("state") == "live":
            bucket["live"] += 1
    return counts, None


def scan_run_entries(
    workdir: str,
    scope: str,
    runs_root: Optional[str],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Dict[str, int]]], Optional[str]]:
    """Scan managed run directories and join with live/total hc terminal counts."""
    roots: List[Tuple[Path, str]] = []
    if runs_root:
        roots.append((Path(runs_root).expanduser().resolve(), "custom"))
    else:
        wd = Path(workdir or ".").expanduser().resolve()
        repo_root = detect_git_main_root(wd)
        if scope in ("all", "project") and repo_root is not None:
            roots.append((repo_root / PROJECT_RUNS_DIRNAME, "project"))
        if scope in ("all", "tmp"):
            roots.append((get_tmp_runs_root(), "tmp"))

    hc_counts, hc_warn = list_all_hc_terminals()
    now = datetime.now(timezone.utc)
    entries: List[Dict[str, Any]] = []
    seen_paths: set[Path] = set()

    for root, root_scope in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            resolved = child.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)

            meta = read_task_meta(child)
            task_id = str(meta.get("task_id") or child.name)
            created_dt = parse_iso_timestamp(meta.get("created_at"))
            if created_dt is None:
                try:
                    created_dt = datetime.fromtimestamp(
                        child.stat().st_mtime, tz=timezone.utc
                    )
                except OSError:
                    created_dt = now
            age_days = max(0.0, (now - created_dt).total_seconds() / 86400.0)
            artifacts = sorted(p.name for p in child.iterdir() if p.is_file())

            if hc_counts is None:
                live_count: Optional[int] = None
                total_count: Optional[int] = None
                state = "unknown"
            else:
                bucket = hc_counts.get(task_id, {"live": 0, "total": 0})
                live_count = bucket["live"]
                total_count = bucket["total"]
                state = "active" if live_count > 0 else "orphan"

            entries.append(
                {
                    "task_id": task_id,
                    "scope": str(meta.get("scope") or root_scope),
                    "state": state,
                    "live_terminals": live_count,
                    "total_terminals": total_count,
                    "artifact_count": len(artifacts),
                    "artifacts": artifacts,
                    "age_days": round(age_days, 3),
                    "age_human": format_age(age_days),
                    "created_at": created_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "project": str(meta.get("project") or "-"),
                    "workdir": meta.get("workdir"),
                    "path": str(child),
                }
            )

    entries.sort(
        key=lambda e: (0 if e["state"] == "active" else 1, e["age_days"], e["task_id"])
    )
    return entries, hc_counts, hc_warn


def cmd_list(args: argparse.Namespace) -> int:
    entries, _, hc_warn = scan_run_entries(
        workdir=args.workdir,
        scope=args.scope,
        runs_root=args.runs_root,
    )
    if hc_warn and not args.json:
        eprint(
            f"warning: could not query hc terminals ({hc_warn}); terminal counts unknown"
        )

    if args.json:
        print(
            json.dumps(
                {
                    "scope": args.scope,
                    "hc_warning": hc_warn,
                    "runs": entries,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not entries:
        print("No managed hc-subagent run directories found.")
        return 0

    headers = ("TASK", "SCOPE", "STATE", "LIVE/TOT", "FILES", "AGE", "PROJECT", "PATH")
    rows = [
        (
            e["task_id"],
            e["scope"],
            e["state"],
            f"{e['live_terminals']}/{e['total_terminals']}"
            if e["live_terminals"] is not None
            else "?/?",
            str(e["artifact_count"]),
            e["age_human"],
            e["project"],
            e["path"],
        )
        for e in entries
    ]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*row))
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    if args.older_than < 0:
        raise LauncherError("--older-than must be >= 0", exit_code=2)

    entries, hc_counts, hc_warn = scan_run_entries(
        workdir=args.workdir,
        scope=args.scope,
        runs_root=args.runs_root,
    )
    if hc_counts is None and not args.force:
        raise LauncherError(
            f"Cannot verify live hc terminals ({hc_warn}); pass --force to prune without hc check",
            exit_code=1,
        )

    candidates: List[Dict[str, Any]] = []
    skipped_active: List[Dict[str, Any]] = []
    skipped_recent: List[Dict[str, Any]] = []
    for e in entries:
        if e["state"] == "active":
            skipped_active.append(e)
            continue
        if e["age_days"] < args.older_than:
            skipped_recent.append(e)
            continue
        assert_safe_rmtree_target(Path(e["path"]))
        candidates.append(e)

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "older_than_days": args.older_than,
                        "hc_warning": hc_warn,
                        "would_remove": candidates,
                        "skipped_active": skipped_active,
                        "skipped_recent": skipped_recent,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if not candidates:
                print("Nothing to prune.")
            for e in candidates:
                print(
                    f"[dry-run] remove {e['path']} (task={e['task_id']}, scope={e['scope']}, age={e['age_human']})"
                )
            if skipped_active:
                print(
                    f"Skipped active tasks ({len(skipped_active)}): {', '.join(e['task_id'] for e in skipped_active)}"
                )
            if skipped_recent:
                print(
                    f"Skipped recent tasks (< {args.older_than}d): {len(skipped_recent)}"
                )
        return 0

    removed: List[str] = []
    errors: List[str] = []
    for e in candidates:
        target = Path(e["path"])
        try:
            shutil.rmtree(target)
            removed.append(str(target))
            mark_run_index_status(
                task_id=e["task_id"],
                run_dir=str(target),
                status="cleaned",
            )
        except OSError as exc:
            errors.append(f"{target}: {exc}")

    if args.json:
        print(
            json.dumps(
                {
                    "older_than_days": args.older_than,
                    "hc_warning": hc_warn,
                    "removed": removed,
                    "skipped_active": [e["task_id"] for e in skipped_active],
                    "skipped_recent": [e["task_id"] for e in skipped_recent],
                    "errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if removed:
            for p in removed:
                print(f"Removed: {p}")
        else:
            print("Nothing pruned.")
        if skipped_active:
            print(
                f"Skipped active tasks ({len(skipped_active)}): {', '.join(e['task_id'] for e in skipped_active)}"
            )
        for err in errors:
            eprint(f"warning: {err}")
    return 1 if errors else 0


def _parse_since_value(raw: str) -> Tuple[float, str]:
    """Parse --since value: 0 disables freshness check; accepts Unix epoch or ISO-8601."""
    text = raw.strip()
    if not text:
        raise LauncherError("Invalid --since: value must not be empty", exit_code=2)
    try:
        numeric = float(text)
    except ValueError:
        dt = parse_iso_timestamp(text)
        if dt is None:
            raise LauncherError(
                f"Invalid --since '{raw}': expected unix timestamp, ISO-8601 timestamp, or 0",
                exit_code=2,
            )
        return dt.timestamp(), "explicit_iso"
    if not math.isfinite(numeric):
        raise LauncherError(
            f"Invalid --since '{raw}': timestamp must be finite", exit_code=2
        )
    if numeric < 0:
        raise LauncherError(
            f"Invalid --since '{raw}': timestamp must be >= 0", exit_code=2
        )
    if numeric == 0.0:
        return 0.0, "disabled"
    return numeric, "explicit_unix"


def _resolve_since_baseline(
    explicit_since: Optional[str],
    artifact_path: Optional[Path],
    wait_started_ts: float,
    terminal_detail: Dict[str, Any],
) -> Tuple[float, str]:
    """Resolve freshness mtime baseline for wait.

    Priority when --since is omitted:
      1. Matching sibling <role>-prompt-r<N>.md mtime (for dev-r<N>.md / review-r<N>.md)
      2. Terminal created_ms / started_ms (Unix ms from hc get)
      3. Terminal created_at / started_at ISO timestamp if available
      4. Wait invocation start timestamp
    """
    if explicit_since is not None:
        return _parse_since_value(explicit_since)

    if artifact_path is not None:
        m = ROUND_ARTIFACT_RE.match(artifact_path.name)
        if m:
            role, round_num = m.group(1), m.group(2)
            prompt_path = artifact_path.parent / f"{role}-prompt-r{round_num}.md"
            if prompt_path.is_file():
                try:
                    return prompt_path.stat().st_mtime, f"prompt_mtime:{prompt_path.name}"
                except OSError:
                    pass

    for key in ("created_ms", "started_ms"):
        raw_ms = terminal_detail.get(key)
        if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool):
            ms_val = float(raw_ms)
            if math.isfinite(ms_val) and ms_val > 0:
                return ms_val / 1000.0, f"terminal_{key}"

    for key in ("created_at", "started_at"):
        dt = parse_iso_timestamp(terminal_detail.get(key))
        if dt is not None:
            return dt.timestamp(), f"terminal_{key}"

    return wait_started_ts, "wait_start"


def _infer_wait_profile(
    requested_profile: str,
    artifact_path: Optional[Path],
    role: Optional[str],
) -> str:
    """Infer validation profile when --profile auto is selected."""
    if requested_profile != "auto":
        return requested_profile
    if artifact_path is not None:
        name = artifact_path.name.lower()
        if ROUND_ARTIFACT_RE.match(name) and name.startswith("dev-"):
            return "dev"
        if ROUND_ARTIFACT_RE.match(name) and name.startswith("review-"):
            return "review"
        if name.startswith("dev-"):
            return "dev"
        if name.startswith("review-"):
            return "review"
        if name == "final.md":
            return "final"
    if role:
        lowered = role.lower()
        if lowered in ("dev", "fix"):
            return "dev"
        if lowered == "review":
            return "review"
    return "none"


def validate_artifact_content(text: str, profile: str) -> Tuple[bool, List[str]]:
    """Lightweight native terminal-field validation (never depends on HTML end markers)."""
    issues: List[str] = []
    if profile == "none":
        return True, issues

    if profile == "review":
        has_verdict = False
        for m in REVIEW_VERDICT_LINE_RE.finditer(text):
            line = m.group(0)
            after_sep = re.split(r"[:：]", line, maxsplit=1)[1] if (":" in line or "：" in line) else line
            value_head = re.split(r"[（(]", after_sep, maxsplit=1)[0]
            if re.search(r"/|\bor\b|或", value_head, re.IGNORECASE):
                continue
            has_verdict = True
            break
        if not has_verdict:
            issues.append(
                "missing structured review verdict line (expected e.g. 'verdict: PASS' / '结论: CHANGES_REQUESTED')"
            )
        return not issues, issues

    if profile == "dev":
        has_verify_section = bool(
            re.search(
                r"(实际验证|验证命令|验证结果|测试命令|测试结果|verification|pytest|unittest|py_compile|npm\s+test|go\s+test|cargo\s+test|make\s+test)",
                text,
                re.IGNORECASE,
            )
        )
        has_result_token = bool(
            re.search(
                r"\b(PASS|PASSED|FAIL|FAILED|OK|0\s+errors?)\b|通过|失败|exit\s*code\s*[:=]?\s*\d+|退出码\s*[:：]?\s*\d+",
                text,
                re.IGNORECASE,
            )
        )
        if not has_verify_section:
            issues.append(
                "missing verification/test command section or evidence in dev report"
            )
        if not has_result_token:
            issues.append(
                "missing verification result marker (e.g. PASS/FAIL/通过/失败/exit code) in dev report"
            )
        return not issues, issues

    if profile == "final":
        has_status = bool(
            re.search(
                r"\*{0,2}\bstatus\b\*{0,2}\s*[:：]\s*[`*]*\s*(PASS|ESCALATED|BLOCKED)\b",
                text,
                re.IGNORECASE,
            )
        )
        has_retro = bool(
            re.search(
                r"\*{0,2}\bretro_recommended\b\*{0,2}\s*[:：]\s*[`*]*\s*(yes|no|true|false)\b",
                text,
                re.IGNORECASE,
            )
        )
        if not has_status:
            issues.append(
                "missing final status field (expected status: PASS/ESCALATED/BLOCKED)"
            )
        if not has_retro:
            issues.append(
                "missing final retro_recommended field (expected retro_recommended: yes/no/true/false)"
            )
        return not issues, issues

    raise LauncherError(f"Unsupported profile: {profile}", exit_code=2)


def _strip_trailing_tui_chrome(text: str) -> str:
    """Drop trailing TUI status bars / feedback prompts / [hc] incomplete markers."""
    lines = text.split("\n")
    # Cut feedback prompt block if it appears near the tail
    for idx in range(len(lines) - 1, max(-1, len(lines) - 20), -1):
        if "How's the CLI experience so far?" in lines[idx]:
            lines = lines[:idx]
            break
    while lines and (not lines[-1].strip() or TUI_CHROME_LINE_RE.match(lines[-1])):
        lines.pop()
    return "\n".join(lines).strip()


def _extract_expected_round(artifact_path: Optional[Path]) -> Optional[int]:
    if artifact_path is None:
        return None
    m = ROUND_ARTIFACT_RE.match(artifact_path.name)
    if not m:
        return None
    return int(m.group(2))


def _extract_review_report(
    raw_output: str, expected_round: Optional[int] = None
) -> Tuple[str, Optional[str]]:
    """Strip ANSI codes/TUI chrome, scope to the latest turn, and extract review report.

    Returns (extracted_text, round_mismatch_error).
    """
    cleaned = ANSI_ESCAPE_RE.sub("", raw_output).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _strip_trailing_tui_chrome(cleaned)

    # Prefer slicing after the last echoed user prompt block to avoid capturing older rounds
    search_scope = cleaned
    echo_matches = list(PROMPT_ECHO_LINE_RE.finditer(cleaned))
    if echo_matches:
        last_echo_end = cleaned.find("\n", echo_matches[-1].end())
        if last_echo_end != -1:
            search_scope = cleaned[last_echo_end + 1 :]
        else:
            search_scope = ""

    matches = list(REVIEW_REPORT_HEADING_RE.finditer(search_scope))
    if matches:
        extracted = search_scope[matches[-1].start() :].strip()
    elif echo_matches:
        # An explicit new prompt echo exists, so do not fall back to older rounds above it.
        extracted = search_scope.strip()
    else:
        fallback_matches = list(REVIEW_REPORT_HEADING_RE.finditer(cleaned))
        if fallback_matches:
            extracted = cleaned[fallback_matches[-1].start() :].strip()
        else:
            extracted = cleaned.strip()

    if expected_round is not None and extracted:
        first_line = extracted.split("\n", 1)[0]
        if REVIEW_REPORT_HEADING_RE.match(first_line):
            rm = REVIEW_ROUND_RE.search(first_line)
            if rm:
                found_round = int(rm.group(1) or rm.group(2))
                if found_round != expected_round:
                    return (
                        "",
                        f"extracted review report heading indicates Round {found_round}, expected Round {expected_round}",
                    )
    return extracted, None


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


def _extract_wait_state(payload: Dict[str, Any]) -> Tuple[str, str, str, str]:
    """Extract (state, status_state, wait_reason, detail_text) from hc wait or hc get JSON."""
    terminal_obj = (
        payload.get("terminal") if isinstance(payload.get("terminal"), dict) else {}
    )
    state = str(payload.get("state") or terminal_obj.get("state") or "").strip().lower()

    status_obj = payload.get("status")
    if not isinstance(status_obj, dict):
        status_obj = (
            terminal_obj.get("status")
            if isinstance(terminal_obj.get("status"), dict)
            else {}
        )
    raw_status_str = ""
    if isinstance(payload.get("status"), str):
        raw_status_str = payload["status"]
    elif isinstance(terminal_obj.get("status"), str):
        raw_status_str = terminal_obj["status"]
    status_state = str(status_obj.get("state") or raw_status_str or "").strip().lower()

    wait_reason = str(payload.get("reason") or "").strip().lower()

    detail_parts: List[str] = []
    for src in (status_obj, payload, terminal_obj):
        for key in ("reason", "msg", "title", "detail", "message", "error", "blocked_reason"):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                part = val.strip()
                if part in ("status", "blocked", "exit") and key == "reason":
                    continue
                if part not in detail_parts:
                    detail_parts.append(part)
    detail_text = "; ".join(detail_parts)
    return state, status_state, wait_reason, detail_text


def _is_transient_auth_blocked(
    payload: Dict[str, Any], detail_override: Optional[str] = None
) -> bool:
    """Return True only when blocked reason looks like transient auth/OAuth handshake."""
    state, status_state, wait_reason, detail_text = _extract_wait_state(payload)
    if status_state != "blocked" and wait_reason != "blocked" and state != "blocked":
        return False

    combined = detail_override if detail_override is not None else detail_text
    lowered = combined.lower().strip()
    if not lowered:
        return False
    # Never swallow real permission/question/trust prompts
    if re.search(
        r"\b(permission|question|confirm|approve|approval|trust|tool|sandbox)\b",
        lowered,
    ):
        return False
    return bool(
        re.search(r"\b(auth|oauth|login|signin|sign-in|authenticat\w*)\b", lowered)
    )


def _resolve_wait_target(
    args: argparse.Namespace,
) -> Tuple[str, Dict[str, Any], Optional[Path], Optional[str]]:
    """Locate target terminal address and optional task runtime dir for wait."""
    run_dir: Optional[Path] = None
    if args.task:
        run_dir, _, _ = resolve_existing_task_dir(
            args.task,
            workdir=args.workdir,
            explicit_run_dir=args.run_dir,
        )
    elif args.run_dir:
        run_dir = Path(args.run_dir).expanduser().resolve()

    if args.terminal:
        addr = args.terminal.strip()
        if not addr:
            raise LauncherError("--terminal must not be empty", exit_code=2)
        info = get_caller_info(addr)
        labels = info.get("labels") if isinstance(info.get("labels"), dict) else {}
        resolved_role = args.role or (
            str(labels["hc.role"]) if labels.get("hc.role") else None
        )
        return addr, info, run_dir, resolved_role

    if not args.task:
        raise LauncherError(
            "Either --terminal or --task is required for wait", exit_code=2
        )

    terminals = list_task_terminals(args.task, include_finished=True)
    if args.role:
        terminals = [t for t in terminals if t.get("role") == args.role]

    live = [t for t in terminals if t.get("state") == "live"]
    if len(live) == 1:
        chosen = live[0]
    elif len(live) > 1:
        addrs = ", ".join(str(t.get("address") or "-") for t in live)
        role_hint = f" role='{args.role}'" if args.role else ""
        raise LauncherError(
            f"Multiple live terminals match task='{args.task}'{role_hint}: {addrs}; "
            "specify --role or --terminal",
            exit_code=2,
        )
    elif len(terminals) == 1:
        chosen = terminals[0]
    elif len(terminals) > 1:
        addrs = ", ".join(str(t.get("address") or "-") for t in terminals)
        role_hint = f" role='{args.role}'" if args.role else ""
        raise LauncherError(
            f"Multiple terminals match task='{args.task}'{role_hint}: {addrs}; "
            "specify --role or --terminal",
            exit_code=2,
        )
    else:
        role_hint = f" role='{args.role}'" if args.role else ""
        raise LauncherError(
            f"No terminal found for task='{args.task}'{role_hint}", exit_code=1
        )

    addr = str(chosen.get("address") or "")
    info = get_caller_info(addr) or chosen
    resolved_role = args.role or (
        str(chosen["role"]) if chosen.get("role") and chosen["role"] != "-" else None
    )
    return addr, info, run_dir, resolved_role


def _evaluate_existing_artifact(
    artifact_path: Path,
    min_bytes: int,
    since_ts: float,
    profile: str,
) -> Tuple[bool, Dict[str, Any], List[str]]:
    """Validate an on-disk artifact for existence, size, mtime freshness, and profile fields."""
    checks: Dict[str, Any] = {
        "exists": False,
        "size_bytes": 0,
        "min_bytes": min_bytes,
        "size_ok": False,
        "mtime": None,
        "since": since_ts,
        "fresh_ok": False,
        "profile": profile,
        "profile_ok": False,
        "profile_issues": [],
    }
    errors: List[str] = []

    if not artifact_path.is_file():
        errors.append(f"artifact not found: {artifact_path}")
        return False, checks, errors

    checks["exists"] = True
    try:
        st = artifact_path.stat()
    except OSError as exc:
        errors.append(f"failed to stat artifact {artifact_path}: {exc}")
        return False, checks, errors

    checks["size_bytes"] = st.st_size
    checks["mtime"] = st.st_mtime
    if st.st_size >= min_bytes:
        checks["size_ok"] = True
    else:
        errors.append(
            f"artifact too small: {st.st_size} bytes < min_bytes {min_bytes}"
        )

    if since_ts == 0.0 or st.st_mtime > since_ts:
        checks["fresh_ok"] = True
    else:
        errors.append(
            f"stale artifact: mtime {st.st_mtime:.3f} <= since {since_ts:.3f}"
        )

    try:
        text = artifact_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"failed to read artifact {artifact_path}: {exc}")
        checks["profile_issues"] = [str(exc)]
        return False, checks, errors

    profile_ok, profile_issues = validate_artifact_content(text, profile)
    checks["profile_ok"] = profile_ok
    checks["profile_issues"] = profile_issues
    if not profile_ok:
        errors.extend(profile_issues)

    ok = checks["exists"] and checks["size_ok"] and checks["fresh_ok"] and checks["profile_ok"]
    return ok, checks, errors


def _emit_wait_result(result: Dict[str, Any], as_json: bool) -> int:
    """Print wait result in JSON or concise human-readable text and return exit code."""
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status_label = "OK" if result["ok"] else "FAILED"
        line = (
            f"WAIT {status_label}: terminal={result.get('terminal') or '-'} "
            f"state={result.get('state') or '-'} "
            f"status={result.get('status') or '-'} "
            f"reason={result.get('reason') or '-'}"
        )
        if result.get("artifact_path"):
            line += f" artifact={result['artifact_path']}"
        if result.get("captured"):
            line += " (captured)"
        print(line)
        if result.get("diagnostic"):
            eprint(f"diagnostic: {result['diagnostic']}")
    return 0 if result["ok"] else 1


def cmd_wait(args: argparse.Namespace) -> int:
    """ADR-004 single-channel wait: wait for idle/done, then verify artifact or capture read-only review."""
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise LauncherError("--timeout must be finite and > 0", exit_code=2)
    if not math.isfinite(args.auth_grace) or args.auth_grace < 0:
        raise LauncherError("--auth-grace must be finite and >= 0", exit_code=2)
    if args.min_bytes < 0:
        raise LauncherError("--min-bytes must be >= 0", exit_code=2)
    if args.read_lines < 1:
        raise LauncherError("--read-lines must be >= 1", exit_code=2)

    wait_started_wall = time.time()
    addr, terminal_info, run_dir, resolved_role = _resolve_wait_target(args)

    artifact_path: Optional[Path] = None
    if args.expect:
        expect_path = Path(args.expect).expanduser()
        if expect_path.is_absolute():
            artifact_path = expect_path.resolve()
        elif run_dir is not None:
            artifact_path = (run_dir / expect_path).resolve()
        else:
            artifact_path = (Path(args.workdir).expanduser().resolve() / expect_path).resolve()

    expected_round = _extract_expected_round(artifact_path)
    profile = _infer_wait_profile(args.profile, artifact_path, resolved_role)
    since_ts, since_source = _resolve_since_baseline(
        explicit_since=args.since,
        artifact_path=artifact_path,
        wait_started_ts=wait_started_wall,
        terminal_detail=terminal_info,
    )

    result: Dict[str, Any] = {
        "ok": False,
        "reason": "",
        "terminal": addr,
        "role": resolved_role,
        "task": args.task,
        "state": None,
        "status": None,
        "profile": profile,
        "since_source": since_source,
        "checks": {},
        "artifact_path": str(artifact_path) if artifact_path else None,
        "captured": False,
        "auth_retries": 0,
        "diagnostic": "",
    }

    start_mono = time.monotonic()
    deadline = start_mono + args.timeout
    auth_grace_deadline = start_mono + args.auth_grace

    # Strictly single-channel waiting via `hc wait <addr> --json --timeout <remaining>`
    while True:
        rem_float = deadline - time.monotonic()
        if rem_float <= 0:
            result["reason"] = "timeout"
            result["diagnostic"] = (
                f"Timed out waiting for terminal {addr} after {args.timeout:g}s. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return _emit_wait_result(result, args.json)

        remaining = max(1, int(math.ceil(rem_float)))
        proc = run_cmd(
            ["hc", "wait", addr, "--json", "--timeout", str(remaining)],
            check=False,
        )
        raw_out = proc.stdout.strip()
        payload: Dict[str, Any] = {}
        if raw_out:
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, dict):
                    payload = parsed
            except json.JSONDecodeError:
                payload = {}

        state, status_state, wait_reason, detail_text = _extract_wait_state(payload)

        # Real `hc wait --json` returns flat payload without `state`, and `status: "blocked"` without msg/title.
        # Handle timeout and exit first before optional `hc get` enrichment.
        if wait_reason == "timeout" or proc.returncode == 124:
            result["state"] = state or None
            result["status"] = status_state or None
            result["reason"] = "timeout"
            result["diagnostic"] = (
                f"Timed out waiting for terminal {addr} after {args.timeout:g}s. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return _emit_wait_result(result, args.json)

        has_exit_signal = (
            wait_reason == "exit"
            or payload.get("exit_code") is not None
            or payload.get("signal") is not None
        )
        if has_exit_signal:
            exit_bits: List[str] = []
            if payload.get("exit_code") is not None:
                exit_bits.append(f"exit_code={payload['exit_code']}")
            if payload.get("signal") is not None:
                exit_bits.append(f"signal={payload['signal']}")
            if detail_text:
                exit_bits.append(detail_text)
            result["state"] = state or "exited"
            result["status"] = status_state or None
            result["reason"] = "exited"
            result["diagnostic"] = (
                f"Terminal {addr} exited before becoming idle/done"
                + (f": {'; '.join(exit_bits)}" if exit_bits else "")
                + f". Inspect with `hc read {addr} --lines 100`."
            )
            return _emit_wait_result(result, args.json)

        # Enrich from `hc get <addr> --json` when `state` is missing or blocked lacks detail
        if not state or (status_state == "blocked" and not detail_text):
            live_info = get_caller_info(addr)
            if live_info:
                l_state, l_status, _, l_detail = _extract_wait_state(live_info)
                if not state and l_state:
                    state = l_state
                if not status_state and l_status:
                    status_state = l_status
                if l_detail:
                    if not detail_text:
                        detail_text = l_detail
                    elif l_detail not in detail_text:
                        detail_text = f"{detail_text}; {l_detail}"

        result["state"] = state or None
        result["status"] = status_state or None

        if state == "live" and status_state in ("idle", "done"):
            break

        if status_state == "blocked" or state == "blocked" or wait_reason == "blocked":
            now_mono = time.monotonic()
            is_auth = _is_transient_auth_blocked(payload, detail_override=detail_text)
            if (
                args.auth_grace > 0
                and is_auth
                and now_mono < auth_grace_deadline
                and now_mono < deadline
            ):
                result["auth_retries"] += 1
                debounce = min(1.0, max(0.0, min(auth_grace_deadline, deadline) - now_mono))
                if debounce > 0:
                    time.sleep(debounce)
                continue
            if is_auth:
                result["reason"] = "blocked_auth_timeout"
                result["diagnostic"] = (
                    f"Terminal {addr} remained blocked (auth) beyond auth-grace ({args.auth_grace:g}s)"
                    + (f": {detail_text}" if detail_text else "")
                    + f". Inspect with `hc read {addr} --lines 100`."
                )
            else:
                result["reason"] = "blocked"
                result["diagnostic"] = (
                    f"Terminal {addr} entered blocked state"
                    + (f": {detail_text}" if detail_text else "")
                    + f". Inspect with `hc read {addr} --lines 100`."
                )
            return _emit_wait_result(result, args.json)

        if state in ("exited", "finished", "dead") or status_state in ("exited", "finished"):
            result["reason"] = "exited"
            result["diagnostic"] = (
                f"Terminal {addr} exited before becoming idle/done"
                + (f": {detail_text}" if detail_text else "")
                + f". Inspect with `hc read {addr} --lines 100`."
            )
            return _emit_wait_result(result, args.json)

        if state == "error" or status_state == "error" or wait_reason == "error":
            result["reason"] = "error"
            result["diagnostic"] = (
                f"Terminal {addr} entered error state"
                + (f": {detail_text}" if detail_text else "")
                + f". Inspect with `hc read {addr} --lines 100`."
            )
            return _emit_wait_result(result, args.json)

        if status_state == "working" or wait_reason == "working":
            result["reason"] = "working"
            result["diagnostic"] = (
                f"Terminal {addr} is still working; refusing to accept artifact before idle/done. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return _emit_wait_result(result, args.json)

        if proc.returncode != 0:
            err_detail = proc.stderr.strip() or raw_out or f"exit code {proc.returncode}"
            result["reason"] = "wait_failed"
            result["diagnostic"] = (
                f"hc wait failed for {addr}: {err_detail}. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return _emit_wait_result(result, args.json)

        result["reason"] = "unexpected_state"
        result["diagnostic"] = (
            f"Terminal {addr} returned unexpected state='{state}' status='{status_state}' "
            f"reason='{wait_reason}'. Inspect with `hc read {addr} --lines 100`."
        )
        return _emit_wait_result(result, args.json)

    # Terminal is live and idle/done. Now validate artifact or capture read-only review output.
    if artifact_path is None:
        if args.capture_review:
            read_proc = run_cmd(
                ["hc", "read", addr, "--lines", str(args.read_lines)], check=False
            )
            if read_proc.returncode != 0:
                detail = read_proc.stderr.strip() or read_proc.stdout.strip()
                result["reason"] = "capture_read_failed"
                result["diagnostic"] = (
                    f"hc read {addr} --lines {args.read_lines} failed: {detail}"
                )
                return _emit_wait_result(result, args.json)
            extracted, round_err = _extract_review_report(
                read_proc.stdout, expected_round=expected_round
            )
            size_bytes = len(extracted.encode("utf-8"))
            profile_ok, profile_issues = (
                (False, [round_err])
                if round_err
                else validate_artifact_content(extracted, profile)
            )
            checks = {
                "capture_attempted": True,
                "read_lines": args.read_lines,
                "size_bytes": size_bytes,
                "min_bytes": args.min_bytes,
                "size_ok": size_bytes >= args.min_bytes,
                "profile": profile,
                "profile_ok": profile_ok,
                "profile_issues": profile_issues,
            }
            result["checks"] = checks
            if not checks["size_ok"] or not profile_ok:
                problems = []
                if not checks["size_ok"]:
                    problems.append(
                        f"captured output too small: {size_bytes} bytes < min_bytes {args.min_bytes}"
                    )
                problems.extend(profile_issues)
                result["reason"] = "capture_validation_failed"
                result["diagnostic"] = (
                    "; ".join(problems)
                    + f". Inspect with `hc read {addr} --lines {args.read_lines}`."
                )
                return _emit_wait_result(result, args.json)
            result["captured"] = True
            result["ok"] = True
            result["reason"] = "ok_captured"
            return _emit_wait_result(result, args.json)

        result["ok"] = True
        result["reason"] = "ok"
        return _emit_wait_result(result, args.json)

    # First check if target artifact already exists on disk and is fresh & valid (never overwrite valid file)
    disk_ok, disk_checks, disk_errors = _evaluate_existing_artifact(
        artifact_path=artifact_path,
        min_bytes=args.min_bytes,
        since_ts=since_ts,
        profile=profile,
    )
    if disk_ok:
        if profile == "final":
            task_for_index = args.task
            if not task_for_index and artifact_path is not None:
                meta_for_index = read_task_meta(artifact_path.parent)
                task_for_index = str(meta_for_index.get("task_id") or "") or None
            if task_for_index:
                mark_run_index_status(
                    task_id=task_for_index,
                    run_dir=str(artifact_path.parent) if artifact_path else None,
                    status="done",
                )
        result["ok"] = True
        result["reason"] = "ok"
        result["checks"] = disk_checks
        return _emit_wait_result(result, args.json)

    should_capture = bool(
        args.capture_review
        or (profile == "review" and not disk_checks["exists"])
    )
    if should_capture:
        read_proc = run_cmd(
            ["hc", "read", addr, "--lines", str(args.read_lines)], check=False
        )
        if read_proc.returncode != 0:
            detail = read_proc.stderr.strip() or read_proc.stdout.strip()
            result["reason"] = "capture_read_failed"
            result["checks"] = {**disk_checks, "capture_attempted": True, "read_lines": args.read_lines}
            result["diagnostic"] = (
                f"hc read {addr} --lines {args.read_lines} failed: {detail}"
            )
            return _emit_wait_result(result, args.json)

        extracted, round_err = _extract_review_report(
            read_proc.stdout, expected_round=expected_round
        )
        size_bytes = len(extracted.encode("utf-8"))
        size_ok = size_bytes >= args.min_bytes
        profile_ok, profile_issues = (
            (False, [round_err])
            if round_err
            else validate_artifact_content(extracted, profile)
        )
        capture_checks = {
            **disk_checks,
            "capture_attempted": True,
            "read_lines": args.read_lines,
            "size_bytes": size_bytes,
            "size_ok": size_ok,
            "profile_ok": profile_ok,
            "profile_issues": profile_issues,
        }
        result["checks"] = capture_checks
        if not size_ok or not profile_ok:
            problems = []
            if not size_ok:
                problems.append(
                    f"captured output too small: {size_bytes} bytes < min_bytes {args.min_bytes}"
                )
            problems.extend(profile_issues)
            result["reason"] = "capture_validation_failed"
            result["diagnostic"] = (
                "; ".join(problems)
                + f". Refused to overwrite {artifact_path}. "
                + f"Inspect with `hc read {addr} --lines {args.read_lines}`."
            )
            return _emit_wait_result(result, args.json)

        _atomic_write_text(artifact_path, extracted)
        st = artifact_path.stat()
        capture_checks["exists"] = True
        capture_checks["mtime"] = st.st_mtime
        capture_checks["fresh_ok"] = True
        result["ok"] = True
        result["captured"] = True
        result["reason"] = "ok_captured"
        return _emit_wait_result(result, args.json)

    result["reason"] = "artifact_validation_failed"
    result["checks"] = disk_checks
    result["diagnostic"] = (
        "; ".join(disk_errors)
        + f". Inspect with `hc read {addr} --lines 100`."
    )
    return _emit_wait_result(result, args.json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hc-subagent.py",
        description="Manage hc-subagent workflows (init, spawn, wait, status, cleanup, list, prune).",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # init
    p_init = sub.add_parser(
        "init",
        help="Initialize <repo>/.hc-runs/<task-id>/ (or $HC_SUBAGENT_TMP_ROOT / <tempdir>/hc-runs/<task-id>/) with task.md and meta.json",
    )
    p_init.add_argument("--task", required=True, help="Task ID (e.g. auth-fix)")
    p_init.add_argument("--goal", help="Frozen task goal")
    p_init.add_argument(
        "--scope", action="append", help="Allowed file/dir scope (repeatable)"
    )
    p_init.add_argument(
        "--verify", action="append", help="Required verification command (repeatable)"
    )
    p_init.add_argument(
        "--workdir", default=".", help="Workspace directory (default: current dir)"
    )
    p_init.add_argument(
        "--run-dir",
        help="Override runtime directory (default: <repo>/.hc-runs/<task-id> or $HC_SUBAGENT_TMP_ROOT / <tempdir>/hc-runs/<task-id>)",
    )
    p_init.add_argument(
        "--max-rounds", type=int, default=3, help="Max coord iterations (default: 3)"
    )
    p_init.add_argument(
        "--parent", help="L0 parent terminal ID (default: $HC_TERMINAL_ID)"
    )
    p_init.add_argument(
        "--force", action="store_true", help="Overwrite existing task.md"
    )
    p_init.add_argument("--json", action="store_true", help="Output JSON")
    p_init.set_defaults(func=cmd_init)

    # spawn
    p_spawn = sub.add_parser(
        "spawn", help="Launch a coord/dev/review/fix terminal via hc run --bg"
    )
    p_spawn.add_argument(
        "--role", required=True, choices=SUPPORTED_ROLES, help="Worker role"
    )
    p_spawn.add_argument("--task", help="Task ID for hc.task label and default naming")
    p_spawn.add_argument("--name", help="Terminal name (1-32 chars [a-z0-9_-])")
    p_spawn.add_argument(
        "--cwd", default=".", help="Working directory (default: current dir)"
    )
    p_spawn.add_argument("--prompt", help="Initial prompt text")
    p_spawn.add_argument("--prompt-file", help="Path to instruction file")
    p_spawn.add_argument(
        "--cli", choices=SUPPORTED_CLIS, help="Override CLI (default: inherit caller)"
    )
    p_spawn.add_argument("--model", help="Override model ID")
    p_spawn.add_argument("--effort", help="Reasoning effort (agy/claude/codex)")
    p_spawn.add_argument("--thinking", help="Thinking level (pi)")
    p_spawn.add_argument("--provider", help="Provider name (pi)")
    p_spawn.add_argument(
        "--mode", help="Execution mode (agy --mode / claude --permission-mode)"
    )
    p_spawn.add_argument(
        "--config",
        help="Path to optional JSON config file (default: $HC_SUBAGENT_CONFIG or ~/.config/hc-subagent/config.json)",
    )
    p_spawn.add_argument(
        "--extra-arg",
        action="append",
        default=[],
        help="Extra argument passed to target CLI before prompt/-- (repeatable; prefer --extra-arg=--flag)",
    )
    p_spawn.add_argument("--template", help="Explicit hc template name")
    p_spawn.add_argument(
        "--no-template", action="store_true", help="Disable auto-matching hc templates"
    )
    p_spawn.add_argument(
        "--no-inherit-model", action="store_true", help="Do not inherit caller --model"
    )
    p_spawn.add_argument(
        "--no-session",
        action="store_true",
        help="Pass --no-session to pi (ephemeral, do not persist session JSONL)",
    )
    p_spawn.add_argument("--space", help="Explicit herdr.space ID")
    p_spawn.add_argument(
        "--no-space",
        action="store_true",
        help="Omit herdr.space label (default: true; also configurable via $HC_SUBAGENT_NO_SPACE or config.no_space)",
    )
    p_spawn.add_argument(
        "--parent", help="Override parent terminal ID / hc.parent label"
    )
    p_spawn.add_argument(
        "--outlive-parent", action="store_true", help="Pass --outlive-parent to hc run"
    )
    p_spawn.add_argument(
        "--no-notify", action="store_true", help="Pass --no-notify to hc run"
    )
    p_spawn.add_argument(
        "--dry-run",
        action="store_true",
        help="Print resolved hc command without running",
    )
    p_spawn.add_argument("--json", action="store_true", help="Output JSON")
    p_spawn.set_defaults(func=cmd_spawn)

    # wait
    p_wait = sub.add_parser(
        "wait",
        help="Wait for a terminal to become idle/done (single-channel) and validate artifact or capture read-only review",
    )
    p_wait.add_argument("--terminal", help="Target terminal address")
    p_wait.add_argument("--task", help="Task ID for resolving terminal and runtime dir")
    p_wait.add_argument(
        "--role",
        choices=SUPPORTED_ROLES,
        help="Filter task terminals by hc.role when --terminal is omitted",
    )
    p_wait.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for resolving .hc-runs/ (default: current dir)",
    )
    p_wait.add_argument("--run-dir", help="Explicit runtime directory override")
    p_wait.add_argument(
        "--expect",
        help="Expected artifact file path (relative to <run_dir> or absolute)",
    )
    p_wait.add_argument(
        "--profile",
        choices=WAIT_PROFILES,
        default="auto",
        help="Native field validation profile (default: auto)",
    )
    p_wait.add_argument(
        "--min-bytes",
        type=int,
        default=DEFAULT_MIN_BYTES,
        help=f"Minimum artifact size in bytes (default: {DEFAULT_MIN_BYTES})",
    )
    p_wait.add_argument(
        "--since",
        help=(
            "Freshness mtime baseline (unix timestamp, ISO-8601, or 0 to disable). "
            "When omitted: prefers matching <role>-prompt-r<N>.md mtime for dev-r<N>.md/review-r<N>.md, "
            "else terminal created_at, else wait start time"
        ),
    )
    p_wait.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_WAIT_TIMEOUT,
        help=f"Wait timeout in seconds (default: {int(DEFAULT_WAIT_TIMEOUT)})",
    )
    p_wait.add_argument(
        "--auth-grace",
        type=float,
        default=DEFAULT_AUTH_GRACE,
        help=f"Grace window in seconds to debounce transient blocked (auth) at startup; 0 disables (default: {int(DEFAULT_AUTH_GRACE)})",
    )
    p_wait.add_argument(
        "--capture-review",
        action="store_true",
        help="Capture read-only review output via `hc read` when artifact is missing or stale (auto-enabled for missing review artifacts)",
    )
    p_wait.add_argument(
        "--read-lines",
        type=int,
        default=DEFAULT_READ_LINES,
        help=f"Lines to read with `hc read` during capture (default: {DEFAULT_READ_LINES}, recommended 600-800)",
    )
    p_wait.add_argument("--json", action="store_true", help="Output JSON")
    p_wait.set_defaults(func=cmd_wait)

    # status
    p_status = sub.add_parser("status", help="List terminals and artifacts for a task")
    p_status.add_argument("--task", required=True, help="Task ID")
    p_status.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for resolving .hc-runs/ (default: current dir)",
    )
    p_status.add_argument("--run-dir", help="Explicit runtime directory override")
    p_status.add_argument(
        "--all", action="store_true", help="Include finished terminals"
    )
    p_status.add_argument("--json", action="store_true", help="Output JSON")
    p_status.set_defaults(func=cmd_status)

    # cleanup
    p_clean = sub.add_parser("cleanup", help="Kill/rm terminals for a task")
    p_clean.add_argument("--task", required=True, help="Task ID")
    p_clean.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for resolving .hc-runs/ (default: current dir)",
    )
    p_clean.add_argument("--run-dir", help="Explicit runtime directory override")
    p_clean.add_argument(
        "--role", choices=SUPPORTED_ROLES, help="Only clean terminals of this role"
    )
    p_clean.add_argument(
        "--clean-dir",
        action="store_true",
        help="Also delete the task runtime directory",
    )
    p_clean.add_argument(
        "--no-archive",
        action="store_true",
        help="Skip automatic case archive hook before cleanup",
    )
    p_clean.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview cleanup actions without executing",
    )
    p_clean.add_argument("--json", action="store_true", help="Output JSON")
    p_clean.set_defaults(func=cmd_cleanup)

    # list
    p_list = sub.add_parser(
        "list",
        help="List managed run directories in <repo>/.hc-runs/ and temp hc-runs/ ($HC_SUBAGENT_TMP_ROOT or <tempdir>/hc-runs/)",
    )
    p_list.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for locating <repo>/.hc-runs/ (default: current dir)",
    )
    p_list.add_argument(
        "--scope",
        choices=LIST_SCOPES,
        default="all",
        help="Which scopes to scan (default: all)",
    )
    p_list.add_argument(
        "--runs-root",
        help="Scan an explicit runs container directory instead of defaults",
    )
    p_list.add_argument("--json", action="store_true", help="Output JSON")
    p_list.set_defaults(func=cmd_list)

    # prune
    p_prune = sub.add_parser(
        "prune", help="Remove orphan run directories with no live hc terminals"
    )
    p_prune.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for locating <repo>/.hc-runs/ (default: current dir)",
    )
    p_prune.add_argument(
        "--scope",
        choices=LIST_SCOPES,
        default="all",
        help="Which scopes to prune (default: all)",
    )
    p_prune.add_argument(
        "--runs-root",
        help="Prune an explicit runs container directory instead of defaults",
    )
    p_prune.add_argument(
        "--older-than",
        type=float,
        default=0.0,
        help="Only prune orphan dirs older than N days (default: 0)",
    )
    p_prune.add_argument(
        "--force",
        action="store_true",
        help="Allow pruning even if `hc ls` is unavailable",
    )
    p_prune.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview directories to remove without deleting",
    )
    p_prune.add_argument("--json", action="store_true", help="Output JSON")
    p_prune.set_defaults(func=cmd_prune)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except LauncherError as exc:
        eprint(f"error: {exc.message}")
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
