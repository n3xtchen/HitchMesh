"""Self-contained zero-dependency orchestrator package for HitchMesh workflows.

Layered architecture (strictly acyclic, zero imports outside stdlib + orchestrator):
  - common.py:      Shared constants, config/path helpers, LauncherError, and atomic I/O
  - ports.py:       Dependency-inversion Protocols (TerminalBackend, TranscriptProvider)
  - hooks.py:       LifecycleHook Protocol and non-blocking event dispatcher
  - workspace.py:   Task runtime dir resolution, meta.json, global index.json, scan_run_entries, task.md
  - cli_builder.py: Config loading, caller CLI/model inference, and multi-CLI argv builders
  - artifacts.py:   Freshness/profile validation and injected TranscriptProvider extraction
  - commands/:      Individual subcommand handlers (init, spawn, wait, status, cleanup, list, prune)
  - parser.py:      CLI argparse definition and `main()` entrypoint
"""

from __future__ import annotations

import time
from typing import Any, Optional, Sequence

# NOTE: Private `_...` re-exports below are retained for backward compatibility
# with existing tests originally written against the monolithic orchestrator.py.
# New callers should import public symbols or the specific submodule directly.
from . import artifacts, cli_builder, common, hooks, parser, ports, workspace
from .artifacts import (
    _capture_review_from_session_transcript,
    _check_review_round_heading,
    _evaluate_existing_artifact,
    _extract_expected_round,
    _extract_review_report,
    _infer_wait_profile,
    _parse_since_value,
    _resolve_since_baseline,
    _strip_trailing_tui_chrome,
    is_transcript_extract_enabled,
    validate_artifact_content,
)
from .cli_builder import (
    _expand_template_command_for_review,
    build_cli_command,
    detect_caller_cli_and_model,
    extract_model_from_argv,
    load_config,
    normalize_cli_name,
    resolve_prompt_text,
)
from .commands import (
    _emit_wait_result,
    _extract_wait_state,
    _is_transient_auth_blocked,
    _resolve_spawn_review_run_dir,
    _resolve_wait_target,
    cmd_cleanup,
    cmd_init,
    cmd_list,
    cmd_prune,
    cmd_spawn,
    cmd_status,
    cmd_wait,
)
from .common import (
    ANSI_ESCAPE_RE,
    CASE_VERSION_KEY,
    DEFAULT_AUTH_GRACE,
    DEFAULT_CONFIG_PATH,
    DEFAULT_INDEX_PATH,
    DEFAULT_MIN_BYTES,
    DEFAULT_READ_LINES,
    DEFAULT_WAIT_TIMEOUT,
    KNOWN_AGY_EFFORTS,
    KNOWN_AGY_MODES,
    KNOWN_CLAUDE_EFFORTS,
    KNOWN_CLAUDE_MODES,
    KNOWN_CLI_OVERRIDE_KEYS,
    KNOWN_CONFIG_KEYS,
    KNOWN_PI_THINKINGS,
    LABEL_PARENT,
    LABEL_ROLE,
    LABEL_ROUND,
    LABEL_TASK,
    LABEL_WORKER,
    LIST_SCOPES,
    META_FILENAME,
    PROJECT_RUNS_DIRNAME,
    PROMPT_ECHO_LINE_RE,
    READ_ONLY_ROLES,
    REVIEW_PROMPT_FILENAME_RE,
    REVIEW_REPORT_HEADING_RE,
    REVIEW_ROUND_RE,
    REVIEW_VERDICT_LINE_RE,
    ROLE_CLEANUP_ORDER,
    ROUND_ARTIFACT_RE,
    SKILL_REPO_ROOT,
    SUPPORTED_CLIS,
    SUPPORTED_ROLES,
    TASK_ID_RE,
    TEMPLATE_CANDIDATES,
    TERMINAL_NAME_RE,
    TMP_RUNS_DIRNAME,
    TUI_CHROME_LINE_RE,
    WAIT_PROFILES,
    LauncherError,
    _atomic_write_text,
    _utc_now_iso,
    _validate_str_list,
    default_terminal_name,
    eprint,
    format_age,
    get_env,
    get_label_str,
    is_feature_enabled,
    parse_env_bool,
    parse_iso_timestamp,
    validate_task_id,
    validate_terminal_name,
)
from .hooks import (
    LifecycleHook,
    clear_hooks,
    emit_task_cleanup,
    emit_task_init,
    emit_worker_spawn,
    get_hooks,
    register_hook,
)
from .parser import build_parser, main
from .ports import (
    TerminalBackend,
    TranscriptProvider,
    get_terminal_backend,
    get_transcript_provider,
    set_terminal_backend,
    set_transcript_provider,
)
from .workspace import (
    TMP_RUNS_ROOT,
    _index_entry_matches,
    _is_internal_pointer_file,
    _load_index_runs,
    _norm_index_path,
    _save_index_runs,
    assert_safe_rmtree_target,
    build_task_md,
    check_artifact_warnings,
    clear_review_target_pointer,
    collect_hitchmesh_version,
    detect_git_main_root,
    get_index_path,
    get_tmp_runs_root,
    list_task_artifacts,
    mark_run_index_status,
    read_task_meta,
    resolve_existing_task_dir,
    resolve_task_dir,
    scan_run_entries,
    update_task_meta_spawn,
    upsert_run_index,
    validate_review_target_name,
    write_review_target_pointer,
)

_UNSET = object()


def configure(
    *,
    backend: Any = _UNSET,
    transcript_provider: Any = _UNSET,
    lifecycle_hooks: Optional[Sequence[LifecycleHook]] = None,
) -> None:
    """Wire external implementations into the self-contained orchestrator."""
    if backend is not _UNSET:
        set_terminal_backend(backend)
    if transcript_provider is not _UNSET:
        set_transcript_provider(transcript_provider)
    if lifecycle_hooks is not None:
        clear_hooks()
        for hook in lifecycle_hooks:
            register_hook(hook)


__all__ = [
    # Submodules
    "artifacts",
    "cli_builder",
    "common",
    "hooks",
    "parser",
    "ports",
    "workspace",
    "time",
    # Wiring & Ports
    "configure",
    "TerminalBackend",
    "TranscriptProvider",
    "set_terminal_backend",
    "get_terminal_backend",
    "set_transcript_provider",
    "get_transcript_provider",
    # Entrypoints
    "build_parser",
    "main",
    "LauncherError",
    # Commands
    "cmd_init",
    "cmd_spawn",
    "cmd_wait",
    "cmd_status",
    "cmd_cleanup",
    "cmd_list",
    "cmd_prune",
    # Lifecycle hooks & feature flags
    "LifecycleHook",
    "register_hook",
    "get_hooks",
    "clear_hooks",
    "emit_task_init",
    "emit_worker_spawn",
    "emit_task_cleanup",
    "is_feature_enabled",
    "is_transcript_extract_enabled",
    # Public helpers & constants
    "SUPPORTED_CLIS",
    "SUPPORTED_ROLES",
    "READ_ONLY_ROLES",
    "DEFAULT_READ_LINES",
    "TMP_RUNS_ROOT",
    "LABEL_TASK",
    "LABEL_ROLE",
    "LABEL_PARENT",
    "LABEL_WORKER",
    "LABEL_ROUND",
    "validate_task_id",
    "validate_terminal_name",
    "default_terminal_name",
    "resolve_task_dir",
    "resolve_existing_task_dir",
    "assert_safe_rmtree_target",
    "read_task_meta",
    "update_task_meta_spawn",
    "list_task_artifacts",
    "check_artifact_warnings",
    "upsert_run_index",
    "mark_run_index_status",
    "collect_hitchmesh_version",
    "scan_run_entries",
    "load_config",
    "build_cli_command",
    "validate_artifact_content",
]
