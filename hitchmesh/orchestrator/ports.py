"""Dependency-inversion ports (Protocols) for the self-contained orchestrator.

The orchestrator core depends only on these stdlib Protocols. Concrete
implementations (e.g., Herdr or Rex terminal backend, adapter transcript
extractor) are injected from the outer composition root (`hitchmesh/wiring.py`
via `hitchmesh/cli.py`).
"""

from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List, Optional, Protocol, Tuple

from . import common


class TerminalBackend(Protocol):
    """Port for executing and querying managed agent terminals (e.g., Herdr / Rex)."""

    def run_cmd(
        self, cmd: List[str], check: bool = True
    ) -> subprocess.CompletedProcess[str]: ...

    def run_json_cmd(self, cmd: List[str]) -> Any: ...

    def get_caller_info(self, caller_id: Optional[str]) -> Dict[str, Any]: ...

    def detect_herdr_space(
        self,
        caller_info: Dict[str, Any],
        explicit_space: Optional[str],
        no_space: bool,
    ) -> Tuple[Optional[str], Optional[str]]: ...

    def supports_env_injection(self) -> bool: ...

    def current_terminal_id(self) -> Optional[str]: ...

    def wait_terminal(
        self, addr: str, timeout_seconds: int
    ) -> subprocess.CompletedProcess[str]: ...

    def read_terminal(
        self, addr: str, lines: int
    ) -> subprocess.CompletedProcess[str]: ...

    def kill_terminal(self, addr: str) -> None: ...

    def remove_terminal(self, addr: str) -> Tuple[bool, str]: ...

    def list_hc_template_specs(self) -> Tuple[Dict[str, str], Optional[str]]: ...

    def list_hc_templates(self) -> Tuple[List[str], Optional[str]]: ...

    def match_template(
        self,
        role: str,
        explicit_template: Optional[str],
        no_template: bool,
        has_overrides: bool,
        template_candidates: Optional[Dict[str, List[str]]] = None,
    ) -> Tuple[Optional[str], Optional[str]]: ...

    def list_task_terminals(
        self, task_id: str, include_finished: bool
    ) -> List[Dict[str, Any]]: ...

    def list_all_hc_terminals(
        self,
    ) -> Tuple[Optional[Dict[str, Dict[str, int]]], Optional[str]]: ...


class TranscriptProvider(Protocol):
    """Optional port for Priority-2 session transcript extraction."""

    def extract(
        self, addr: str, *, min_mtime: Optional[float] = None
    ) -> Tuple[Optional[str], Dict[str, Any]]: ...


_TERMINAL_BACKEND: Optional[TerminalBackend] = None
_TRANSCRIPT_PROVIDER: Optional[TranscriptProvider] = None


def set_terminal_backend(backend: Optional[TerminalBackend]) -> None:
    """Register (or clear) the active TerminalBackend implementation."""
    global _TERMINAL_BACKEND
    _TERMINAL_BACKEND = backend


def get_terminal_backend() -> TerminalBackend:
    """Return the configured TerminalBackend, or raise LauncherError if unset."""
    if _TERMINAL_BACKEND is None:
        raise common.LauncherError(
            "No TerminalBackend configured; wire one via orchestrator.configure(backend=...)",
            exit_code=2,
        )
    return _TERMINAL_BACKEND


def get_current_terminal_id() -> Optional[str]:
    """Return current terminal ID via the active backend, falling back to HC_TERMINAL_ID."""
    backend = _TERMINAL_BACKEND
    if backend is not None and hasattr(backend, "current_terminal_id"):
        return backend.current_terminal_id()
    val = os.environ.get("HC_TERMINAL_ID")
    return val if val else None


def set_transcript_provider(provider: Optional[TranscriptProvider]) -> None:
    """Register (or clear) the optional Priority-2 TranscriptProvider."""
    global _TRANSCRIPT_PROVIDER
    _TRANSCRIPT_PROVIDER = provider


def get_transcript_provider() -> Optional[TranscriptProvider]:
    """Return the configured TranscriptProvider, or None if not wired."""
    return _TRANSCRIPT_PROVIDER
