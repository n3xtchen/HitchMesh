"""Composition root wiring outer HitchMesh implementations into `orchestrator/`.

Keeps `hitchmesh/orchestrator/` 100% self-contained (zero external imports):
  - `HerdrTerminalBackend`: adapts `hitchmesh.herdr` to `orchestrator.TerminalBackend`
  - `AdapterTranscriptProvider`: adapts `session` + `adapters` to `orchestrator.TranscriptProvider`
  - `ArchiveLifecycleHook`: lazy-loads optional `bundle` + `case_store` for lifecycle archiving
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import adapters, config, herdr, orchestrator, session
from .orchestrator import LauncherError, common


class HerdrTerminalBackend:
    """`TerminalBackend` implementation backed by `hitchmesh.herdr` (`hc`)."""

    @staticmethod
    def _wrap(fn, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except herdr.HerdrError as exc:
            raise LauncherError(exc.message, exit_code=exc.exit_code) from exc

    def run_cmd(
        self, cmd: List[str], check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return self._wrap(herdr.run_cmd, cmd, check=check)

    def run_json_cmd(self, cmd: List[str]) -> Any:
        return self._wrap(herdr.run_json_cmd, cmd)

    def get_caller_info(self, caller_id: Optional[str]) -> Dict[str, Any]:
        return self._wrap(herdr.get_caller_info, caller_id)

    def detect_herdr_space(
        self,
        caller_info: Dict[str, Any],
        explicit_space: Optional[str],
        no_space: bool,
    ) -> Tuple[Optional[str], Optional[str]]:
        return self._wrap(
            herdr.detect_herdr_space, caller_info, explicit_space, no_space
        )

    def supports_env_injection(self) -> bool:
        return bool(herdr._hc_run_supports_env())

    def _hc_run_supports_env(self) -> bool:
        """Backward-compatible alias for supports_env_injection()."""
        return self.supports_env_injection()

    def current_terminal_id(self) -> Optional[str]:
        import os

        val = os.environ.get("HC_TERMINAL_ID")
        return val if val else None

    def wait_terminal(
        self, addr: str, timeout_seconds: int
    ) -> subprocess.CompletedProcess[str]:
        return self.run_cmd(
            ["hc", "wait", addr, "--json", "--timeout", str(timeout_seconds)],
            check=False,
        )

    def read_terminal(
        self, addr: str, lines: int
    ) -> subprocess.CompletedProcess[str]:
        return self.run_cmd(
            ["hc", "read", addr, "--lines", str(lines)],
            check=False,
        )

    def kill_terminal(self, addr: str) -> None:
        self.run_cmd(["hc", "kill", addr], check=True)

    def remove_terminal(self, addr: str) -> Tuple[bool, str]:
        rm_proc = self.run_cmd(["hc", "rm", addr], check=False)
        # Herdr exit code 3 = not_found (terminal may already auto-rm with parent)
        if rm_proc.returncode in (0, 3):
            return True, ""
        detail = rm_proc.stderr.strip() or rm_proc.stdout.strip()
        return False, f"hc rm {addr}: {detail}"

    def list_hc_template_specs(self) -> Tuple[Dict[str, str], Optional[str]]:
        return self._wrap(herdr.list_hc_template_specs)

    def list_hc_templates(self) -> Tuple[List[str], Optional[str]]:
        return self._wrap(herdr.list_hc_templates)

    def match_template(
        self,
        role: str,
        explicit_template: Optional[str],
        no_template: bool,
        has_overrides: bool,
        template_candidates: Optional[Dict[str, List[str]]] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        return self._wrap(
            herdr.match_template,
            role,
            explicit_template,
            no_template,
            has_overrides,
            template_candidates=template_candidates,
        )

    def list_task_terminals(
        self, task_id: str, include_finished: bool
    ) -> List[Dict[str, Any]]:
        return self._wrap(
            herdr.list_task_terminals, task_id, include_finished=include_finished
        )

    def list_all_hc_terminals(
        self,
    ) -> Tuple[Optional[Dict[str, Dict[str, int]]], Optional[str]]:
        return self._wrap(herdr.list_all_hc_terminals)


class AdapterTranscriptProvider:
    """`TranscriptProvider` backed by `hitchmesh.session` + `hitchmesh.adapters`."""

    def extract(
        self, addr: str, *, min_mtime: Optional[float] = None
    ) -> Tuple[Optional[str], Dict[str, Any]]:
        meta: Dict[str, Any] = {}
        try:
            record, rec_err = session.validate_record(addr, session.resolve_socket())
        except Exception as exc:
            meta["session_transcript_error"] = f"session lookup failed: {exc}"
            return None, meta

        if record is None:
            meta["session_transcript_error"] = (
                rec_err or f"no session record for terminal {addr}"
            )
            return None, meta

        agent = str(record.get("agent") or "").strip().lower()
        session_id = str(record.get("session_id") or "").strip()
        meta["session_agent"] = agent
        meta["session_id"] = session_id

        if not session_id:
            meta["session_transcript_error"] = "session record missing session_id"
            return None, meta

        adapter = adapters.get_adapter(agent)
        if adapter is None:
            meta["session_transcript_error"] = (
                f"unsupported or disabled session agent: {agent or 'unknown'}"
            )
            return None, meta

        extractor = getattr(adapter, "extract_last_assistant_text", None)
        if not callable(extractor):
            meta["session_transcript_error"] = (
                f"adapter '{agent}' does not support transcript extraction"
            )
            return None, meta

        try:
            text = extractor(session_id, min_mtime=min_mtime)
        except Exception as exc:
            meta["session_transcript_error"] = f"transcript extract error: {exc}"
            return None, meta

        if not text or not text.strip():
            meta["session_transcript_error"] = (
                "no assistant text found in session transcript"
            )
            return None, meta

        return text, meta


# ---------------------------------------------------------------------------
# Optional archive integration (lazy-loaded bundle + case_store)
# ---------------------------------------------------------------------------


def is_archive_enabled() -> bool:
    """Return True when optional bundle/case_store archive hooks are enabled."""
    return config.is_feature_enabled(
        "archive",
        env_var="HM_ARCHIVE",
        disable_env_var="HM_NO_ARCHIVE",
        default=False,
        fallback_if_section_present="case_store",
    )


def _load_optional_module(module_name: str) -> Any:
    """Best-effort lazy import of an optional sibling module."""
    try:
        return importlib.import_module(module_name)
    except Exception as exc:
        common.eprint(f"warning: optional module '{module_name}' unavailable: {exc}")
        return None


def _call_in_process(
    fn: Callable[[List[str]], int], argv: List[str]
) -> Tuple[int, str, str]:
    """Invoke a HitchMesh CLI entrypoint in-process with isolated stdout/stderr."""
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    rc = 0
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            result = fn(argv)
            rc = 0 if result is None else int(result)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            rc = 0
        elif isinstance(code, int):
            rc = code
        else:
            rc = 1
            err_buf.write(f"{code}\n")
    except Exception as exc:
        rc = 1
        err_buf.write(f"{exc}\n")
    return rc, out_buf.getvalue(), err_buf.getvalue()


def soft_register_task(
    task_id: str,
    run_dir: Path,
    repo_root: Optional[Path] = None,
    project: Optional[str] = None,
    scope: str = "project",
    mode: str = "",
) -> None:
    """Best-effort register an active task in local case store registry."""
    if not is_archive_enabled():
        return
    case_store_mod = _load_optional_module("hitchmesh.case_store")
    if case_store_mod is None:
        return
    argv = [
        "register",
        "--task",
        task_id,
        "--run-dir",
        str(run_dir),
        "--scope",
        scope,
    ]
    if repo_root:
        argv.extend(["--repo-root", str(repo_root)])
    if project:
        argv.extend(["--project", project])
    if mode:
        argv.extend(["--mode", mode])
    rc, stdout, stderr = _call_in_process(case_store_mod.main, argv)
    if rc != 0:
        detail = stderr.strip() or stdout.strip() or f"exit code {rc}"
        common.eprint(f"warning: hm case register skipped: {detail}")


def soft_bind_task(task_id: str, cwd: str, run_dir: Optional[Path] = None) -> None:
    """Best-effort refresh session bindings via `hitchmesh.bundle`."""
    if not is_archive_enabled():
        return
    bundle_mod = _load_optional_module("hitchmesh.bundle")
    if bundle_mod is None:
        return
    argv = ["bind", "--task", task_id, "--cwd", cwd]
    if run_dir is not None and run_dir.is_dir():
        argv.extend(["--run-dir", str(run_dir)])
    rc, stdout, stderr = _call_in_process(bundle_mod.main, argv)
    if rc != 0:
        detail = stderr.strip() or stdout.strip() or f"exit code {rc}"
        common.eprint(f"warning: hm bundle bind skipped: {detail}")


def soft_archive_task(task_id: str, cwd: str, run_dir: Path) -> Optional[str]:
    """Best-effort pack into local spool and trigger async upload via `hitchmesh.case_store`."""
    if not is_archive_enabled():
        return None
    case_store_mod = _load_optional_module("hitchmesh.case_store")
    if case_store_mod is None:
        return None
    argv = [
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
    rc, stdout, stderr = _call_in_process(case_store_mod.main, argv)
    if rc != 0:
        detail = stderr.strip() or stdout.strip() or f"exit code {rc}"
        common.eprint(f"warning: hm case archive skipped: {detail}")
        return None
    try:
        data = json.loads(stdout)
        if isinstance(data, dict):
            return str(data.get("case_id") or "") or None
    except json.JSONDecodeError as exc:
        common.eprint(f"warning: hm case archive skipped: {exc}")
    return None


class ArchiveLifecycleHook:
    """Default optional hook bridging orchestrator lifecycle to bundle/case_store."""

    def on_task_init(
        self,
        *,
        task_id: str,
        run_dir: Path,
        repo_root: Optional[Path] = None,
        project: Optional[str] = None,
        scope: str = "project",
    ) -> None:
        soft_register_task(
            task_id=task_id,
            run_dir=run_dir,
            repo_root=repo_root,
            project=project,
            scope=scope,
        )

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
    ) -> None:
        soft_bind_task(task_id=task_id, cwd=cwd, run_dir=run_dir)
        soft_register_task(
            task_id=task_id,
            run_dir=run_dir,
            repo_root=repo_root,
            project=project,
            scope=scope,
        )

    def on_task_cleanup(
        self,
        *,
        task_id: str,
        cwd: str,
        run_dir: Path,
    ) -> Optional[str]:
        return soft_archive_task(task_id=task_id, cwd=cwd, run_dir=run_dir)


_DEFAULT_BACKEND = HerdrTerminalBackend()
_DEFAULT_TRANSCRIPT_PROVIDER = AdapterTranscriptProvider()
_DEFAULT_ARCHIVE_HOOK = ArchiveLifecycleHook()


def configure_default_orchestrator() -> None:
    """Wire default Herdr backend, adapter transcript provider, and archive hook."""
    orchestrator.configure(
        backend=_DEFAULT_BACKEND,
        transcript_provider=_DEFAULT_TRANSCRIPT_PROVIDER,
        lifecycle_hooks=[_DEFAULT_ARCHIVE_HOOK],
    )
