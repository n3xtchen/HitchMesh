"""CLI argument parser and entrypoint for the HitchMesh orchestrator."""

from __future__ import annotations

import argparse
from typing import List, Optional

from .. import herdr
from . import common
from .commands import (
    cmd_cleanup,
    cmd_init,
    cmd_list,
    cmd_prune,
    cmd_spawn,
    cmd_status,
    cmd_wait,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hm",
        description="Manage HitchMesh workflows (init, spawn, wait, status, cleanup, list, prune).",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # init
    p_init = sub.add_parser(
        "init",
        help="Initialize <repo>/.hm-runs/<task-id>/ (or $HM_TMP_ROOT / ${XDG_RUNTIME_DIR:-/tmp}/hm-runs/<task-id>/) with task.md and meta.json",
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
        help="Override runtime directory (default: <repo>/.hm-runs/<task-id> or $HM_TMP_ROOT / ${XDG_RUNTIME_DIR:-/tmp}/hm-runs/<task-id>)",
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
        "--role", required=True, choices=common.SUPPORTED_ROLES, help="Worker role"
    )
    p_spawn.add_argument("--task", help="Task ID for hm.task label and default naming")
    p_spawn.add_argument("--name", help="Terminal name (1-32 chars [a-z0-9_-])")
    p_spawn.add_argument(
        "--cwd", default=".", help="Working directory (default: current dir)"
    )
    p_spawn.add_argument(
        "--run-dir",
        help="Explicit runtime directory override (used for review hook env injection)",
    )
    p_spawn.add_argument("--prompt", help="Initial prompt text")
    p_spawn.add_argument("--prompt-file", help="Path to instruction file")
    p_spawn.add_argument(
        "--cli", choices=common.SUPPORTED_CLIS, help="Override CLI (default: inherit caller)"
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
        help="Path to optional JSON config file (default: $HM_CONFIG or ~/.config/hitchmesh/config.json)",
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
        help="Omit herdr.space label (default: true; also configurable via $HM_NO_SPACE or config.no_space)",
    )
    p_spawn.add_argument(
        "--parent", help="Override parent terminal ID / hm.parent label"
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
        choices=common.SUPPORTED_ROLES,
        help="Filter task terminals by hm.role when --terminal is omitted",
    )
    p_wait.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for resolving .hm-runs/ (default: current dir)",
    )
    p_wait.add_argument("--run-dir", help="Explicit runtime directory override")
    p_wait.add_argument(
        "--expect",
        help="Expected artifact file path (relative to <run_dir> or absolute)",
    )
    p_wait.add_argument(
        "--profile",
        choices=common.WAIT_PROFILES,
        default="auto",
        help="Native field validation profile (default: auto)",
    )
    p_wait.add_argument(
        "--min-bytes",
        type=int,
        default=common.DEFAULT_MIN_BYTES,
        help=f"Minimum artifact size in bytes (default: {common.DEFAULT_MIN_BYTES})",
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
        default=common.DEFAULT_WAIT_TIMEOUT,
        help=f"Wait timeout in seconds (default: {int(common.DEFAULT_WAIT_TIMEOUT)})",
    )
    p_wait.add_argument(
        "--auth-grace",
        type=float,
        default=common.DEFAULT_AUTH_GRACE,
        help=f"Grace window in seconds to debounce transient blocked (auth) at startup; 0 disables (default: {int(common.DEFAULT_AUTH_GRACE)})",
    )
    p_wait.add_argument(
        "--capture-review",
        action="store_true",
        help="Capture read-only review output via 3-tier fallback (Session Transcript -> `hc read`) when artifact is missing or stale (auto-enabled for missing review artifacts)",
    )
    p_wait.add_argument(
        "--read-lines",
        type=int,
        default=common.DEFAULT_READ_LINES,
        help=f"Lines to read with `hc read` during capture (default: {common.DEFAULT_READ_LINES}, recommended 600-800)",
    )
    p_wait.add_argument("--json", action="store_true", help="Output JSON")
    p_wait.set_defaults(func=cmd_wait)

    # status
    p_status = sub.add_parser("status", help="List terminals and artifacts for a task")
    p_status.add_argument("--task", required=True, help="Task ID")
    p_status.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for resolving .hm-runs/ (default: current dir)",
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
        help="Workspace directory for resolving .hm-runs/ (default: current dir)",
    )
    p_clean.add_argument("--run-dir", help="Explicit runtime directory override")
    p_clean.add_argument(
        "--role", choices=common.SUPPORTED_ROLES, help="Only clean terminals of this role"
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
        help="List managed run directories in <repo>/.hm-runs/ and temp hm-runs/ ($HM_TMP_ROOT or ${XDG_RUNTIME_DIR:-/tmp}/hm-runs/)",
    )
    p_list.add_argument(
        "--workdir",
        default=".",
        help="Workspace directory for locating <repo>/.hm-runs/ (default: current dir)",
    )
    p_list.add_argument(
        "--scope",
        choices=common.LIST_SCOPES,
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
        help="Workspace directory for locating <repo>/.hm-runs/ (default: current dir)",
    )
    p_prune.add_argument(
        "--scope",
        choices=common.LIST_SCOPES,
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
    except (common.LauncherError, herdr.HerdrError) as exc:
        common.eprint(f"error: {exc.message}")
        return exc.exit_code
