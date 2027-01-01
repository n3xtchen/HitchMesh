#!/usr/bin/env python3
"""Query the active agent session id for a herdr-core (hc) terminal."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

if __package__:
    from . import config, paths
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from hitchmesh import config, paths


def cache_dir() -> Path:
    env = config.get_env("HM_SESSION_CACHE_DIR")
    if env:
        return Path(env)
    return paths.default_session_cache_dir()


def resolve_socket(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    for key in ("HC_TERMINAL_SOCKET", "HC_SOCKET"):
        val = os.environ.get(key)
        if val:
            return val
    base_str = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("XDG_STATE_HOME")
    base = Path(base_str) if base_str else Path.home() / ".local" / "state"
    session = os.environ.get("HC_SESSION") or "default"
    return str(base / "herdr-core" / session / "default.sock")


def record_path(terminal_id: str, socket_val: str) -> Path:
    sock_hash = hashlib.sha256(socket_val.encode("utf-8")).hexdigest()[:16]
    safe_tid = re.sub(r"[^A-Za-z0-9._-]", "_", terminal_id)
    return cache_dir() / f"{sock_hash}__{safe_tid}.json"


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def get_ppid(pid: int) -> int | None:
    try:
        proc = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw.isdigit():
        return None
    ppid = int(raw)
    return ppid if ppid > 0 else None


def is_descendant(pid: int, ancestor_pid: int, max_depth: int = 32) -> bool:
    cur = pid
    for _ in range(max_depth):
        ppid = get_ppid(cur)
        if ppid is None or ppid <= 1:
            return False
        if ppid == ancestor_pid:
            return True
        cur = ppid
    return False


def query_hc_terminal(terminal_id: str) -> tuple[str, dict[str, Any] | None]:
    """Return (status, payload).

    status is one of:
      - "ok": payload is the parsed JSON from `hc get --json -- <id>`
      - "unavailable": hc binary is not installed
      - "error": hc returned non-zero or invalid output
    """
    hc_bin = os.environ.get("HC_BIN") or shutil.which("hc")
    if not hc_bin:
        return "unavailable", None

    try:
        proc = subprocess.run(
            [hc_bin, "get", "--json", "--", terminal_id],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "error", None

    if proc.returncode != 0:
        return "error", None

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return "error", None

    if not isinstance(data, dict):
        return "error", None
    return "ok", data


def validate_record(
    terminal_id: str, socket_val: str
) -> tuple[dict[str, Any] | None, str]:
    path = record_path(terminal_id, socket_val)
    if not path.is_file():
        return None, f"no session record for terminal {terminal_id}"

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"invalid session record: {exc}"

    if not isinstance(data, dict):
        return None, "invalid session record: not a JSON object"

    session_id = data.get("session_id")
    rec_tid = data.get("terminal_id")
    rec_pid = data.get("pid")

    if not isinstance(session_id, str) or not session_id:
        return None, "invalid session record: missing session_id"
    if rec_tid != terminal_id:
        return None, "session record terminal_id mismatch"
    if not isinstance(rec_pid, int) or isinstance(rec_pid, bool) or rec_pid <= 0:
        return None, "invalid session record: invalid pid"

    if not is_pid_alive(rec_pid):
        return None, f"session process {rec_pid} has exited"

    hc_status, hc_info = query_hc_terminal(terminal_id)
    if hc_status == "error":
        return None, f"hc get failed for terminal {terminal_id}"

    if hc_status == "ok" and hc_info is not None:
        state = hc_info.get("state")
        if state != "live":
            return None, f"terminal {terminal_id} is not live (state={state})"

        fg = hc_info.get("foreground")
        fg_pid = fg.get("pid") if isinstance(fg, dict) else None
        if isinstance(fg_pid, int) and not isinstance(fg_pid, bool) and fg_pid > 0:
            if rec_pid != fg_pid and not is_descendant(fg_pid, rec_pid):
                return (
                    None,
                    f"stale session record: record pid {rec_pid} does not match "
                    f"foreground pid {fg_pid}",
                )
        else:
            root_pid = hc_info.get("pid")
            if isinstance(root_pid, int) and not isinstance(root_pid, bool) and root_pid > 0:
                if rec_pid != root_pid and not is_descendant(rec_pid, root_pid):
                    return (
                        None,
                        f"stale session record: record pid {rec_pid} is not under "
                        f"terminal shell pid {root_pid}",
                    )

    return data, ""


def cmd_get(args: argparse.Namespace) -> int:
    terminal_id = args.terminal_id
    wait_s = args.wait
    if not math.isfinite(wait_s) or wait_s < 0:
        sys.stderr.write("hm session: --wait must be a finite number >= 0\n")
        return 2

    socket_val = resolve_socket(args.socket)
    deadline = time.monotonic() + wait_s
    last_reason = ""

    while True:
        record, reason = validate_record(terminal_id, socket_val)
        if record is not None:
            sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
            return 0
        last_reason = reason
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.2, remaining))

    sys.stderr.write(f"hm session: {last_reason}\n")
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hm session",
        description="Look up active agy/pi session IDs for herdr-core (hc) terminals.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="{get}")
    p_get = sub.add_parser("get", help="Get session record for a terminal ID")
    p_get.add_argument("terminal_id", help="hc terminal ID (e.g. t14c)")
    p_get.add_argument(
        "--wait",
        type=float,
        default=0.0,
        help="Seconds to wait for a valid session record (default: 0)",
    )
    p_get.add_argument(
        "--socket",
        default=None,
        help="Override hc socket path used to locate the session record",
    )
    p_get.set_defaults(func=cmd_get)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
