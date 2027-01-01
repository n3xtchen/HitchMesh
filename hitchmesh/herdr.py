"""Centralized wrapper for the external `herdr-core` (`hc`) CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import config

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


DEFAULT_TEMPLATE_CANDIDATES = config.DEFAULT_TEMPLATE_CANDIDATES


class HerdrError(Exception):
    """Raised when a Herdr (`hc` / `herdr-app`) command or validation fails."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


class SelectorError(HerdrError):
    """Raised when a `<task>/<role>[/<worker>]` terminal selector cannot be resolved."""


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


def run_cmd(cmd: List[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    """Execute a subprocess (honoring HC_BIN for `hc`) and wrap failures into HerdrError."""
    exec_cmd = list(cmd)
    if exec_cmd and exec_cmd[0] == "hc":
        exec_cmd[0] = resolve_hc_bin()
    try:
        proc = subprocess.run(exec_cmd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise HerdrError(f"Command not found: {exec_cmd[0]}", exit_code=127) from exc
    except OSError as exc:
        raise HerdrError(f"Failed to execute {exec_cmd[0]}: {exc}", exit_code=1) from exc

    if check and proc.returncode != 0:
        detail = (
            proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        )
        raise HerdrError(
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
        raise HerdrError(
            f"Invalid JSON from {' '.join(cmd)}: {exc}\nRaw output: {raw[:300]}",
            exit_code=1,
        ) from exc


def get_caller_info(caller_id: Optional[str]) -> Dict[str, Any]:
    """Fetch caller terminal JSON via `hc get`; returns empty dict if unavailable."""
    if not caller_id:
        return {}
    try:
        data = run_json_cmd(["hc", "get", caller_id, "--json"])
        return data if isinstance(data, dict) else {}
    except HerdrError:
        return {}


def detect_herdr_space(
    caller_info: Dict[str, Any],
    explicit_space: Optional[str],
    no_space: bool,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve herdr.space ID from explicit arg, caller terminal, or `herdr-app ls`."""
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
    except HerdrError as exc:
        return None, f"Could not detect herdr.space automatically ({exc.message})"

    return None, "No active herdr.space found; launching without herdr.space label"


def _hc_run_supports_env() -> bool:
    """Probe whether `hc run` accepts `--env` flags."""
    try:
        proc = run_cmd(["hc", "run", "--help"], check=False)
    except HerdrError:
        return False
    if proc.returncode != 0:
        return False
    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    return bool(re.search(r"(?:^|[\s\[,])--env(?:\s|=|,|\]|$)", combined, re.MULTILINE))


def supports_env_injection() -> bool:
    """Return True if the installed `hc run` supports `--env` flags."""
    return bool(_hc_run_supports_env())


def current_terminal_id() -> Optional[str]:
    """Return the current Herdr terminal ID from `HC_TERMINAL_ID`, if set."""
    val = os.environ.get("HC_TERMINAL_ID")
    return val if val else None


def wait_terminal(
    addr: str, timeout_seconds: int
) -> subprocess.CompletedProcess[str]:
    """Block on `hc wait <addr> --json --timeout <timeout_seconds>`."""
    return run_cmd(
        ["hc", "wait", addr, "--json", "--timeout", str(timeout_seconds)],
        check=False,
    )


def read_terminal(addr: str, lines: int) -> subprocess.CompletedProcess[str]:
    """Read terminal output via `hc read <addr> --lines <lines>`."""
    return run_cmd(
        ["hc", "read", addr, "--lines", str(lines)],
        check=False,
    )


def kill_terminal(addr: str) -> None:
    """Terminate a live Herdr terminal via `hc kill <addr>`."""
    run_cmd(["hc", "kill", addr], check=True)


def remove_terminal(addr: str) -> Tuple[bool, str]:
    """Remove a Herdr terminal via `hc rm <addr>`, treating exit code 3 (not_found) as ok."""
    rm_proc = run_cmd(["hc", "rm", addr], check=False)
    # Herdr exit code 3 = not_found (terminal may already auto-rm with parent)
    if rm_proc.returncode in (0, 3):
        return True, ""
    detail = rm_proc.stderr.strip() or rm_proc.stdout.strip()
    return False, f"hc rm {addr}: {detail}"


def list_hc_template_specs() -> Tuple[Dict[str, str], Optional[str]]:
    """Query `hc templates --json` and return `{name: command}` plus optional warning."""
    try:
        data = run_json_cmd(["hc", "templates", "--json"])
    except HerdrError as exc:
        return {}, exc.message

    items = data.get("templates") if isinstance(data, dict) else data
    specs: Dict[str, str] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str):
                specs[item] = ""
            elif isinstance(item, dict) and item.get("name"):
                cmd = item.get("command")
                specs[str(item["name"])] = str(cmd) if isinstance(cmd, str) else ""
    return specs, None


def list_hc_templates() -> Tuple[List[str], Optional[str]]:
    """Query `hc templates --json` and return template names plus optional warning."""
    specs, warn = list_hc_template_specs()
    return list(specs.keys()), warn


def match_template(
    role: str,
    explicit_template: Optional[str],
    no_template: bool,
    has_overrides: bool,
    template_candidates: Optional[Dict[str, List[str]]] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Select an hc template when eligible. Returns `(template_name, warning)`."""
    if no_template:
        return None, None
    if explicit_template:
        names, warn = list_hc_templates()
        if names and explicit_template not in names:
            raise HerdrError(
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
        candidates = DEFAULT_TEMPLATE_CANDIDATES.get(role, ())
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


def list_task_terminals(task_id: str, include_finished: bool) -> List[Dict[str, Any]]:
    """Query `hc ls --json` and return enriched terminal records for *task_id*."""
    if not config.TASK_ID_RE.match(task_id):
        raise HerdrError(
            f"Invalid --task '{task_id}': must match {config.TASK_ID_RE.pattern}",
            exit_code=2,
        )
    cmd = ["hc", "ls", "--json"]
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
        raw_labels = t.get("labels") if isinstance(t.get("labels"), dict) else None
        if (
            raw_labels is not None
            and config.get_label_str(raw_labels, config.LABEL_TASK) != task_id
        ):
            continue
        detail = get_caller_info(str(addr)) if addr else {}
        labels = (
            detail.get("labels")
            if isinstance(detail.get("labels"), dict)
            else (raw_labels or {})
        )
        if config.get_label_str(labels, config.LABEL_TASK) != task_id:
            continue
        status_obj = (
            detail.get("status") if isinstance(detail.get("status"), dict) else {}
        )
        enriched.append(
            {
                "address": addr,
                "name": t.get("name"),
                "role": config.get_label_str(labels, config.LABEL_ROLE, "-"),
                "parent": config.get_label_str(labels, config.LABEL_PARENT)
                or t.get("parent")
                or "-",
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


def list_all_hc_terminals() -> Tuple[
    Optional[Dict[str, Dict[str, int]]], Optional[str]
]:
    """Query `hc ls --all --json` and aggregate live/total terminal counts per task."""
    try:
        data = run_json_cmd(["hc", "ls", "--all", "--json"])
    except HerdrError as exc:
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
        task_id = config.get_label_str(labels, config.LABEL_TASK)
        if not task_id:
            continue
        bucket = counts.setdefault(str(task_id), {"live": 0, "total": 0})
        bucket["total"] += 1
        if t.get("state") == "live":
            bucket["live"] += 1
    return counts, None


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
    """Resolve `<task>/<role>[/<worker>]` to a terminal ID using `hm.*` labels."""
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
        if config.get_label_str(labels, config.LABEL_TASK) != task_id:
            continue
        if config.get_label_str(labels, config.LABEL_ROLE) != role:
            continue
        if worker is not None and config.get_label_str(labels, config.LABEL_WORKER) != worker:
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
