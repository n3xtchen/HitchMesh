"""Self-contained lifecycle hook protocol and non-blocking event dispatcher.

Zero external dependencies: concrete hooks (such as archive / bundle / case_store
integration) are registered from outside `orchestrator/` (e.g., `hitchmesh/wiring.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Protocol

from . import common


class LifecycleHook(Protocol):
    """Optional extension hook invoked on orchestrator task lifecycle transitions."""

    def on_task_init(
        self,
        *,
        task_id: str,
        run_dir: Path,
        repo_root: Optional[Path] = None,
        project: Optional[str] = None,
        scope: str = "project",
    ) -> None: ...

    def on_worker_spawn(
        self,
        *,
        task_id: str,
        cwd: str,
        run_dir: Path,
        repo_root: Optional[Path] = None,
        project: Optional[str] = None,
        scope: str = "project",
        role: str = "",
    ) -> None: ...

    def on_task_cleanup(
        self,
        *,
        task_id: str,
        cwd: str,
        run_dir: Path,
    ) -> Optional[str]: ...


_REGISTERED_HOOKS: List[LifecycleHook] = []


def register_hook(hook: LifecycleHook) -> None:
    """Register a lifecycle hook (deduplicated by object identity)."""
    if hook not in _REGISTERED_HOOKS:
        _REGISTERED_HOOKS.append(hook)


def get_hooks() -> List[LifecycleHook]:
    """Return a shallow copy of registered lifecycle hooks."""
    return list(_REGISTERED_HOOKS)


def clear_hooks() -> None:
    """Clear all registered lifecycle hooks."""
    _REGISTERED_HOOKS.clear()


def emit_task_init(
    *,
    task_id: str,
    run_dir: Path,
    repo_root: Optional[Path] = None,
    project: Optional[str] = None,
    scope: str = "project",
) -> None:
    for hook in list(_REGISTERED_HOOKS):
        try:
            hook.on_task_init(
                task_id=task_id,
                run_dir=run_dir,
                repo_root=repo_root,
                project=project,
                scope=scope,
            )
        except Exception as exc:
            common.eprint(f"warning: lifecycle hook on_task_init failed: {exc}")


def emit_worker_spawn(
    *,
    task_id: str,
    cwd: str,
    run_dir: Path,
    repo_root: Optional[Path] = None,
    project: Optional[str] = None,
    scope: str = "project",
    role: str = "",
) -> None:
    for hook in list(_REGISTERED_HOOKS):
        try:
            hook.on_worker_spawn(
                task_id=task_id,
                cwd=cwd,
                run_dir=run_dir,
                repo_root=repo_root,
                project=project,
                scope=scope,
                role=role,
            )
        except Exception as exc:
            common.eprint(f"warning: lifecycle hook on_worker_spawn failed: {exc}")


def emit_task_cleanup(
    *,
    task_id: str,
    cwd: str,
    run_dir: Path,
) -> Optional[str]:
    """Invoke on_task_cleanup on all hooks; returns the first non-empty case ID."""
    archived_case_id: Optional[str] = None
    for hook in list(_REGISTERED_HOOKS):
        try:
            result = hook.on_task_cleanup(
                task_id=task_id,
                cwd=cwd,
                run_dir=run_dir,
            )
            if result and archived_case_id is None:
                archived_case_id = result
        except Exception as exc:
            common.eprint(f"warning: lifecycle hook on_task_cleanup failed: {exc}")
    return archived_case_id
