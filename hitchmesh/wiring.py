"""Composition root wiring outer HitchMesh implementations into `orchestrator/`.

Keeps `hitchmesh/orchestrator/` decoupled from terminal backends:
  - `HerdrTerminalBackend`: adapts `hitchmesh.herdr` to `orchestrator.TerminalBackend`
"""

from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from . import herdr, orchestrator
from .orchestrator import LauncherError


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

    def current_terminal_id(self) -> Optional[str]:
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


_DEFAULT_BACKEND = HerdrTerminalBackend()


def configure_default_orchestrator() -> None:
    """Wire default Herdr backend into the orchestrator."""
    orchestrator.configure(backend=_DEFAULT_BACKEND)
