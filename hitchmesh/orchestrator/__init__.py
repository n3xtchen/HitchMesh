"""Orchestrator package for HitchMesh workflows (zero third-party dependencies).

Layered architecture (reuses shared `compat`/`config`/`paths`; decoupled from backends & optional modules):
  - common.py:      Shared constants, config/path wrappers, LauncherError, and atomic I/O
  - ports.py:       Dependency-inversion Protocols (TerminalBackend, TranscriptProvider)
  - hooks.py:       LifecycleHook Protocol and non-blocking event dispatcher
  - workspace.py:   Task runtime dir resolution, meta.json, global index.json, scan_run_entries, task.md
  - cli_builder.py: Config loading, caller CLI/model inference, and multi-CLI argv builders
  - artifacts.py:   Freshness/profile validation and injected TranscriptProvider extraction
  - commands/:      Individual subcommand handlers (init, spawn, wait, status, cleanup, list, prune)
  - parser.py:      CLI argparse definition and `main()` entrypoint
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

from . import artifacts, cli_builder, common, hooks, parser, ports, workspace
from .artifacts import is_transcript_extract_enabled, validate_artifact_content
from .cli_builder import (
    build_cli_command,
    detect_caller_cli_and_model,
    extract_model_from_argv,
    load_config,
    normalize_cli_name,
    resolve_prompt_text,
)
from .commands import (
    cmd_cleanup,
    cmd_init,
    cmd_list,
    cmd_prune,
    cmd_spawn,
    cmd_status,
    cmd_wait,
)
from .common import (
    DEFAULT_READ_LINES,
    LABEL_PARENT,
    LABEL_ROLE,
    LABEL_ROUND,
    LABEL_TASK,
    LABEL_WORKER,
    READ_ONLY_ROLES,
    SUPPORTED_CLIS,
    SUPPORTED_ROLES,
    LauncherError,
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
    get_current_terminal_id,
    get_terminal_backend,
    get_transcript_provider,
    set_terminal_backend,
    set_transcript_provider,
)
from .workspace import (
    TMP_RUNS_ROOT,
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
    # Wiring & Ports
    "configure",
    "TerminalBackend",
    "TranscriptProvider",
    "set_terminal_backend",
    "get_terminal_backend",
    "get_current_terminal_id",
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
    "eprint",
    "format_age",
    "get_env",
    "get_label_str",
    "parse_env_bool",
    "parse_iso_timestamp",
    "resolve_task_dir",
    "resolve_existing_task_dir",
    "assert_safe_rmtree_target",
    "build_task_md",
    "clear_review_target_pointer",
    "detect_git_main_root",
    "get_index_path",
    "get_tmp_runs_root",
    "read_task_meta",
    "update_task_meta_spawn",
    "list_task_artifacts",
    "check_artifact_warnings",
    "upsert_run_index",
    "mark_run_index_status",
    "collect_hitchmesh_version",
    "scan_run_entries",
    "validate_review_target_name",
    "write_review_target_pointer",
    "load_config",
    "build_cli_command",
    "detect_caller_cli_and_model",
    "extract_model_from_argv",
    "normalize_cli_name",
    "resolve_prompt_text",
    "validate_artifact_content",
]
