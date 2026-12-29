"""Centralized wrapper for the external `herdr-core` (`hc`) CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Sequence

from . import compat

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

_VALUE_FLAGS = frozenset(
    {
        "--lines",
        "-n",
        "--timeout",
        "--label",
        "-l",
        "--cwd",
        "--name",
        "--parent",
        "--socket",
        "--session",
        "-s",
        "--file",
        "-f",
        "--tail",
        "--if",
        "--history",
        "--children",
        "--output",
    }
)


class SelectorError(Exception):
    """Raised when a `<task>/<role>[/<worker>]` terminal selector cannot be resolved."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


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


def _terminal_address(info: dict[str, Any]) -> str:
    for key in ("address", "id", "name"):
        val = info.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _list_terminals_for_selector() -> list[dict[str, Any]]:
    proc = run_hc(["ls", "--all", "--json"], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise SelectorError(f"failed to list terminals via hc ls: {detail}", exit_code=1)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SelectorError(f"invalid JSON from hc ls: {exc}", exit_code=1) from exc

    items = data.get("terminals") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [t for t in items if isinstance(t, dict)]


def resolve_selector(selector: str) -> str:
    """Resolve `<task>/<role>[/<worker>]` to a terminal ID using `hm.*` / legacy `hc.*` labels."""
    parts = selector.split("/")
    if len(parts) not in (2, 3) or any(not p.strip() for p in parts):
        raise SelectorError(
            f"invalid terminal selector '{selector}': expected <task>/<role>[/<worker>]",
            exit_code=2,
        )
    task_id = parts[0].strip()
    role = parts[1].strip()
    worker = parts[2].strip() if len(parts) == 3 else None

    terminals = _list_terminals_for_selector()
    matches: list[dict[str, Any]] = []
    for t in terminals:
        labels = t.get("labels") if isinstance(t.get("labels"), dict) else {}
        if not labels:
            addr = _terminal_address(t)
            if addr:
                get_proc = run_hc(["get", addr, "--json"], capture_output=True, text=True, check=False)
                if get_proc.returncode == 0 and get_proc.stdout.strip():
                    try:
                        detail = json.loads(get_proc.stdout)
                        if isinstance(detail, dict) and isinstance(detail.get("labels"), dict):
                            labels = detail["labels"]
                            t = {**t, **detail}
                    except json.JSONDecodeError:
                        pass
        if compat.get_label_str(labels, compat.LABEL_TASK) != task_id:
            continue
        if compat.get_label_str(labels, compat.LABEL_ROLE) != role:
            continue
        if worker is not None and compat.get_label_str(labels, compat.LABEL_WORKER) != worker:
            continue
        matches.append(t)

    live = [m for m in matches if str(m.get("state") or "").lower() == "live"]
    pool = live if live else matches

    if len(pool) == 1:
        addr = _terminal_address(pool[0])
        if addr:
            return addr
    if len(pool) > 1:
        addrs = ", ".join(_terminal_address(m) or "-" for m in pool)
        raise SelectorError(
            f"selector '{selector}' matched multiple terminals: {addrs}",
            exit_code=2,
        )
    raise SelectorError(f"no terminal matching selector '{selector}'", exit_code=1)


def _find_first_positional_index(args: Sequence[str]) -> int | None:
    """Return index of the first positional argument in *args* (after the subcommand)."""
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            return idx + 1 if idx + 1 < len(args) else None
        if tok.startswith("-") and tok != "-":
            if "=" in tok:
                idx += 1
                continue
            if tok in _VALUE_FLAGS:
                idx += 2
                continue
            idx += 1
            continue
        return idx
    return None


def term_cli(argv: list[str]) -> int:
    """Pass through `hm term <subcommand> [args...]` to `hc`.

    Only when the first positional argument after `<subcommand>` contains `'/'`
    is it resolved as `<task>/<role>[/<worker>]`; all other arguments pass through verbatim.
    """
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

    forwarded = list(argv)
    pos_idx = _find_first_positional_index(forwarded[1:])
    if pos_idx is not None:
        target_idx = 1 + pos_idx
        candidate = forwarded[target_idx]
        if "/" in candidate:
            try:
                forwarded[target_idx] = resolve_selector(candidate)
            except SelectorError as exc:
                print(f"hm term: {exc.message}", file=sys.stderr)
                return exc.exit_code
            except OSError as exc:
                print(f"hm term: failed to execute hc: {exc}", file=sys.stderr)
                return 1

    try:
        proc = run_hc(forwarded, capture_output=False)
    except OSError as exc:
        print(f"hm term: failed to execute hc: {exc}", file=sys.stderr)
        return 1
    return proc.returncode
