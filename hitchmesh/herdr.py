"""Centralized wrapper for the external `herdr-core` (`hc`) CLI."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Sequence

TERM_SUBCOMMANDS = (
    "send",
    "read",
    "keys",
    "attach",
    "wait",
    "get",
    "kill",
    "rm",
    "templates",
    "ls",
)


def find_hc_bin() -> str | None:
    """Return the `hc` binary path honoring `HC_BIN`, or None if not found."""
    override = os.environ.get("HC_BIN", "").strip()
    if override:
        return override
    return shutil.which("hc")


def resolve_hc_bin() -> str:
    """Resolve the `hc` binary path honoring `HC_BIN`, defaulting to `'hc'`."""
    return find_hc_bin() or "hc"


def run_hc(
    args: Sequence[str],
    *,
    capture_output: bool = True,
    text: bool = True,
    timeout: float | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Execute `hc` with the given argument sequence."""
    cmd = [resolve_hc_bin(), *args]
    return subprocess.run(
        cmd,
        capture_output=capture_output,
        text=text,
        timeout=timeout,
        check=check,
    )


def default_hc_socket_path() -> Path:
    """Compute the default herdr-core socket path."""
    session = os.environ.get("HC_SESSION", "default") or "default"
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime:
        base = Path(runtime)
    else:
        state = os.environ.get("XDG_STATE_HOME", "").strip()
        base = Path(state) if state else (Path.home() / ".local" / "state")
    return base / "herdr-core" / session / "default.sock"


def term_cli(argv: list[str]) -> int:
    """Pass through `hm term <subcommand> [args...]` to `hc`."""
    if not argv or argv[0] in ("-h", "--help"):
        print(
            "Usage: hm term <subcommand> [args...]\n"
            f"Subcommands: {', '.join(TERM_SUBCOMMANDS)}",
            file=sys.stdout,
        )
        return 0
    sub = argv[0]
    if sub not in TERM_SUBCOMMANDS:
        print(f"hm term: unknown subcommand '{sub}'", file=sys.stderr)
        return 2
    try:
        proc = run_hc(argv, capture_output=False)
    except OSError as exc:
        print(f"hm term: failed to execute hc: {exc}", file=sys.stderr)
        return 1
    return proc.returncode
