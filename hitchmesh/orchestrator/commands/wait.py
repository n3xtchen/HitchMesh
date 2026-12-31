"""Implementation of the `hm wait` subcommand (ADR-004 single-channel wait)."""

from __future__ import annotations

import argparse
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import artifacts, common, ports, workspace

LauncherError = common.LauncherError


def _extract_wait_state(payload: Dict[str, Any]) -> Tuple[str, str, str, str]:
    """Extract (state, status_state, wait_reason, detail_text) from hc wait or hc get JSON."""
    terminal_obj = (
        payload.get("terminal") if isinstance(payload.get("terminal"), dict) else {}
    )
    state = str(payload.get("state") or terminal_obj.get("state") or "").strip().lower()

    status_obj = payload.get("status")
    if not isinstance(status_obj, dict):
        status_obj = (
            terminal_obj.get("status")
            if isinstance(terminal_obj.get("status"), dict)
            else {}
        )
    raw_status_str = ""
    if isinstance(payload.get("status"), str):
        raw_status_str = payload["status"]
    elif isinstance(terminal_obj.get("status"), str):
        raw_status_str = terminal_obj["status"]
    status_state = str(status_obj.get("state") or raw_status_str or "").strip().lower()

    wait_reason = str(payload.get("reason") or "").strip().lower()

    detail_parts: List[str] = []
    for src in (status_obj, payload, terminal_obj):
        for key in (
            "reason",
            "msg",
            "title",
            "detail",
            "message",
            "error",
            "blocked_reason",
        ):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                part = val.strip()
                if part in ("status", "blocked", "exit") and key == "reason":
                    continue
                if part not in detail_parts:
                    detail_parts.append(part)
    detail_text = "; ".join(detail_parts)
    return state, status_state, wait_reason, detail_text


def _is_transient_auth_blocked(
    payload: Dict[str, Any], detail_override: Optional[str] = None
) -> bool:
    """Return True only when blocked reason looks like transient auth/OAuth handshake."""
    state, status_state, wait_reason, detail_text = _extract_wait_state(payload)
    if status_state != "blocked" and wait_reason != "blocked" and state != "blocked":
        return False

    combined = detail_override if detail_override is not None else detail_text
    lowered = combined.lower().strip()
    if not lowered:
        return False
    # Never swallow real permission/question/trust prompts
    if re.search(
        r"\b(permission|question|confirm|approve|approval|trust|tool|sandbox)\b",
        lowered,
    ):
        return False
    return bool(
        re.search(r"\b(auth|oauth|login|signin|sign-in|authenticat\w*)\b", lowered)
    )


def _resolve_wait_target(
    args: argparse.Namespace,
) -> Tuple[str, Dict[str, Any], Optional[Path], Optional[str]]:
    """Locate target terminal address and optional task runtime dir for wait."""
    run_dir: Optional[Path] = None
    if args.task:
        run_dir, _, _ = workspace.resolve_existing_task_dir(
            args.task,
            workdir=args.workdir,
            explicit_run_dir=args.run_dir,
        )
    elif args.run_dir:
        run_dir = Path(args.run_dir).expanduser().resolve()

    backend = ports.get_terminal_backend()
    if args.terminal:
        addr = args.terminal.strip()
        if not addr:
            raise LauncherError("--terminal must not be empty", exit_code=2)
        info = backend.get_caller_info(addr)
        labels = info.get("labels") if isinstance(info.get("labels"), dict) else {}
        role_from_label = common.get_label_str(labels, common.LABEL_ROLE)
        resolved_role = args.role or (role_from_label if role_from_label else None)
        return addr, info, run_dir, resolved_role

    if not args.task:
        raise LauncherError(
            "Either --terminal or --task is required for wait", exit_code=2
        )

    terminals = backend.list_task_terminals(args.task, include_finished=True)
    if args.role:
        terminals = [t for t in terminals if t.get("role") == args.role]

    live = [t for t in terminals if t.get("state") == "live"]
    if len(live) == 1:
        chosen = live[0]
    elif len(live) > 1:
        addrs = ", ".join(str(t.get("address") or "-") for t in live)
        role_hint = f" role='{args.role}'" if args.role else ""
        raise LauncherError(
            f"Multiple live terminals match task='{args.task}'{role_hint}: {addrs}; "
            "specify --role or --terminal",
            exit_code=2,
        )
    elif len(terminals) == 1:
        chosen = terminals[0]
    elif len(terminals) > 1:
        addrs = ", ".join(str(t.get("address") or "-") for t in terminals)
        role_hint = f" role='{args.role}'" if args.role else ""
        raise LauncherError(
            f"Multiple terminals match task='{args.task}'{role_hint}: {addrs}; "
            "specify --role or --terminal",
            exit_code=2,
        )
    else:
        role_hint = f" role='{args.role}'" if args.role else ""
        raise LauncherError(
            f"No terminal found for task='{args.task}'{role_hint}", exit_code=1
        )

    addr = str(chosen.get("address") or "")
    info = backend.get_caller_info(addr) or chosen
    resolved_role = args.role or (
        str(chosen["role"]) if chosen.get("role") and chosen["role"] != "-" else None
    )
    return addr, info, run_dir, resolved_role


def _emit_wait_result(result: Dict[str, Any], as_json: bool) -> int:
    """Print wait result in JSON or concise human-readable text and return exit code."""
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status_label = "OK" if result["ok"] else "FAILED"
        line = (
            f"WAIT {status_label}: terminal={result.get('terminal') or '-'} "
            f"state={result.get('state') or '-'} "
            f"status={result.get('status') or '-'} "
            f"reason={result.get('reason') or '-'}"
        )
        if result.get("artifact_path"):
            line += f" artifact={result['artifact_path']}"
        if result.get("captured"):
            line += " (captured)"
        print(line)
        if result.get("diagnostic"):
            common.eprint(f"diagnostic: {result['diagnostic']}")
    return 0 if result["ok"] else 1


def _resolve_artifact_path(
    expect: Optional[str], run_dir: Optional[Path], workdir: str
) -> Optional[Path]:
    if not expect:
        return None
    expect_path = Path(expect).expanduser()
    if expect_path.is_absolute():
        return expect_path.resolve()
    if run_dir is not None:
        return (run_dir / expect_path).resolve()
    return (Path(workdir).expanduser().resolve() / expect_path).resolve()


def _wait_until_settled(
    addr: str,
    timeout: float,
    auth_grace: float,
    result: Dict[str, Any],
) -> bool:
    """Block on `hc wait` until terminal reaches live + idle/done.

    Mutates `result` with state/status/reason/diagnostic on failure.
    Returns True if settled (live + idle/done), False if wait terminated with an error.
    """
    backend = ports.get_terminal_backend()
    start_mono = time.monotonic()
    deadline = start_mono + timeout
    auth_grace_deadline = start_mono + auth_grace

    while True:
        rem_float = deadline - time.monotonic()
        if rem_float <= 0:
            result["reason"] = "timeout"
            result["diagnostic"] = (
                f"Timed out waiting for terminal {addr} after {timeout:g}s. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return False

        remaining = max(1, int(math.ceil(rem_float)))
        proc = backend.wait_terminal(addr, remaining)
        raw_out = proc.stdout.strip()
        payload: Dict[str, Any] = {}
        if raw_out:
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, dict):
                    payload = parsed
            except json.JSONDecodeError:
                payload = {}

        state, status_state, wait_reason, detail_text = _extract_wait_state(payload)

        # Real `hc wait --json` returns flat payload without `state`, and `status: "blocked"` without msg/title.
        # Handle timeout and exit first before optional `hc get` enrichment.
        if wait_reason == "timeout" or proc.returncode == 124:
            result["state"] = state or None
            result["status"] = status_state or None
            result["reason"] = "timeout"
            result["diagnostic"] = (
                f"Timed out waiting for terminal {addr} after {timeout:g}s. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return False

        has_exit_signal = (
            wait_reason == "exit"
            or payload.get("exit_code") is not None
            or payload.get("signal") is not None
        )
        if has_exit_signal:
            exit_bits: List[str] = []
            if payload.get("exit_code") is not None:
                exit_bits.append(f"exit_code={payload['exit_code']}")
            if payload.get("signal") is not None:
                exit_bits.append(f"signal={payload['signal']}")
            if detail_text:
                exit_bits.append(detail_text)
            result["state"] = state or "exited"
            result["status"] = status_state or None
            result["reason"] = "exited"
            result["diagnostic"] = (
                f"Terminal {addr} exited before becoming idle/done"
                + (f": {'; '.join(exit_bits)}" if exit_bits else "")
                + f". Inspect with `hc read {addr} --lines 100`."
            )
            return False

        # Enrich from `hc get <addr> --json` when `state` is missing or blocked lacks detail
        if not state or (status_state == "blocked" and not detail_text):
            live_info = backend.get_caller_info(addr)
            if live_info:
                l_state, l_status, _, l_detail = _extract_wait_state(live_info)
                if not state and l_state:
                    state = l_state
                if not status_state and l_status:
                    status_state = l_status
                if l_detail:
                    if not detail_text:
                        detail_text = l_detail
                    elif l_detail not in detail_text:
                        detail_text = f"{detail_text}; {l_detail}"

        result["state"] = state or None
        result["status"] = status_state or None

        if state == "live" and status_state in ("idle", "done"):
            return True

        if status_state == "blocked" or state == "blocked" or wait_reason == "blocked":
            now_mono = time.monotonic()
            is_auth = _is_transient_auth_blocked(payload, detail_override=detail_text)
            if (
                auth_grace > 0
                and is_auth
                and now_mono < auth_grace_deadline
                and now_mono < deadline
            ):
                result["auth_retries"] += 1
                debounce = min(
                    1.0, max(0.0, min(auth_grace_deadline, deadline) - now_mono)
                )
                if debounce > 0:
                    time.sleep(debounce)
                continue
            if is_auth:
                result["reason"] = "blocked_auth_timeout"
                result["diagnostic"] = (
                    f"Terminal {addr} remained blocked (auth) beyond auth-grace ({auth_grace:g}s)"
                    + (f": {detail_text}" if detail_text else "")
                    + f". Inspect with `hc read {addr} --lines 100`."
                )
            else:
                result["reason"] = "blocked"
                result["diagnostic"] = (
                    f"Terminal {addr} entered blocked state"
                    + (f": {detail_text}" if detail_text else "")
                    + f". Inspect with `hc read {addr} --lines 100`."
                )
            return False

        if state in ("exited", "finished", "dead") or status_state in (
            "exited",
            "finished",
        ):
            result["reason"] = "exited"
            result["diagnostic"] = (
                f"Terminal {addr} exited before becoming idle/done"
                + (f": {detail_text}" if detail_text else "")
                + f". Inspect with `hc read {addr} --lines 100`."
            )
            return False

        if state == "error" or status_state == "error" or wait_reason == "error":
            result["reason"] = "error"
            result["diagnostic"] = (
                f"Terminal {addr} entered error state"
                + (f": {detail_text}" if detail_text else "")
                + f". Inspect with `hc read {addr} --lines 100`."
            )
            return False

        if status_state == "working" or wait_reason == "working":
            result["reason"] = "working"
            result["diagnostic"] = (
                f"Terminal {addr} is still working; refusing to accept artifact before idle/done. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return False

        if proc.returncode != 0:
            err_detail = proc.stderr.strip() or raw_out or f"exit code {proc.returncode}"
            result["reason"] = "wait_failed"
            result["diagnostic"] = (
                f"hc wait failed for {addr}: {err_detail}. "
                f"Inspect with `hc read {addr} --lines 100`."
            )
            return False

        result["reason"] = "unexpected_state"
        result["diagnostic"] = (
            f"Terminal {addr} returned unexpected state='{state}' status='{status_state}' "
            f"reason='{wait_reason}'. Inspect with `hc read {addr} --lines 100`."
        )
        return False


def _capture_review(
    addr: str,
    canonical_tid: str,
    expected_round: Optional[int],
    profile: str,
    since_ts: float,
    min_bytes: int,
    read_lines: int,
    result: Dict[str, Any],
    *,
    artifact_path: Optional[Path] = None,
    disk_checks: Optional[Dict[str, Any]] = None,
) -> None:
    """Capture read-only review output via Tier-2 (Session Transcript) -> Tier-3 (terminal read).

    When `artifact_path` is provided, atomically writes the validated output to disk.
    """
    base_checks = dict(disk_checks) if disk_checks is not None else {}

    # Priority 2: structured Session Transcript extraction (agy/pi)
    st_text, st_meta = artifacts._capture_review_from_session_transcript(
        addr=canonical_tid,
        expected_round=expected_round,
        min_bytes=min_bytes,
        profile=profile,
        since_ts=since_ts,
    )
    if st_text is not None:
        checks: Dict[str, Any] = {
            **base_checks,
            **st_meta,
            "capture_attempted": True,
            "capture_source": "session_transcript",
            "min_bytes": min_bytes,
            "profile": profile,
        }
        if artifact_path is not None:
            common._atomic_write_text(artifact_path, st_text)
            st = artifact_path.stat()
            checks["exists"] = True
            checks["mtime"] = st.st_mtime
            checks["fresh_ok"] = True
        result["checks"] = checks
        result["ok"] = True
        result["captured"] = True
        result["reason"] = "ok_captured"
        return

    # Priority 3: terminal screen capture fallback via terminal read
    read_proc = ports.get_terminal_backend().read_terminal(addr, read_lines)
    if read_proc.returncode != 0:
        detail = read_proc.stderr.strip() or read_proc.stdout.strip()
        result["reason"] = "capture_read_failed"
        result["checks"] = {
            **base_checks,
            **st_meta,
            "capture_attempted": True,
            "capture_source": "terminal_read",
            "read_lines": read_lines,
        }
        result["diagnostic"] = f"hc read {addr} --lines {read_lines} failed: {detail}"
        return

    extracted, round_err = artifacts._extract_review_report(
        read_proc.stdout, expected_round=expected_round
    )
    size_bytes = len(extracted.encode("utf-8"))
    size_ok = size_bytes >= min_bytes
    profile_ok, profile_issues = (
        (False, [round_err])
        if round_err
        else artifacts.validate_artifact_content(extracted, profile)
    )
    capture_checks: Dict[str, Any] = {
        **base_checks,
        **st_meta,
        "capture_attempted": True,
        "capture_source": "terminal_read",
        "read_lines": read_lines,
        "size_bytes": size_bytes,
        "min_bytes": min_bytes,
        "size_ok": size_ok,
        "profile": profile,
        "profile_ok": profile_ok,
        "profile_issues": profile_issues,
    }
    result["checks"] = capture_checks
    if not size_ok or not profile_ok:
        problems = []
        if not size_ok:
            problems.append(
                f"captured output too small: {size_bytes} bytes < min_bytes {min_bytes}"
            )
        problems.extend(profile_issues)
        result["reason"] = "capture_validation_failed"
        overwrite_note = (
            f" Refused to overwrite {artifact_path}."
            if artifact_path is not None
            else ""
        )
        result["diagnostic"] = (
            "; ".join(problems)
            + "."
            + overwrite_note
            + f" Inspect with `hc read {addr} --lines {read_lines}`."
        )
        return

    if artifact_path is not None:
        common._atomic_write_text(artifact_path, extracted)
        st = artifact_path.stat()
        capture_checks["exists"] = True
        capture_checks["mtime"] = st.st_mtime
        capture_checks["fresh_ok"] = True
    result["ok"] = True
    result["captured"] = True
    result["reason"] = "ok_captured"


def cmd_wait(args: argparse.Namespace) -> int:
    """ADR-004 single-channel wait: wait for idle/done, then verify artifact or capture read-only review."""
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise LauncherError("--timeout must be finite and > 0", exit_code=2)
    if not math.isfinite(args.auth_grace) or args.auth_grace < 0:
        raise LauncherError("--auth-grace must be finite and >= 0", exit_code=2)
    if args.min_bytes < 0:
        raise LauncherError("--min-bytes must be >= 0", exit_code=2)
    if args.read_lines < 1:
        raise LauncherError("--read-lines must be >= 1", exit_code=2)

    wait_started_wall = time.time()
    addr, terminal_info, run_dir, resolved_role = _resolve_wait_target(args)
    canonical_tid = (
        str(terminal_info.get("address") or terminal_info.get("id") or addr).strip()
        or addr
    )

    artifact_path = _resolve_artifact_path(args.expect, run_dir, args.workdir)
    expected_round = artifacts._extract_expected_round(artifact_path)
    profile = artifacts._infer_wait_profile(args.profile, artifact_path, resolved_role)
    since_ts, since_source = artifacts._resolve_since_baseline(
        explicit_since=args.since,
        artifact_path=artifact_path,
        wait_started_ts=wait_started_wall,
        terminal_detail=terminal_info,
    )

    is_review_wait = bool(
        args.capture_review or profile == "review" or resolved_role == "review"
    )
    pointer_dir: Optional[Path] = None
    if run_dir is not None and run_dir.is_dir():
        pointer_dir = run_dir
    elif artifact_path is not None and artifact_path.parent.is_dir():
        pointer_dir = artifact_path.parent

    wrote_pointer = False
    if (
        is_review_wait
        and pointer_dir is not None
        and artifact_path is not None
        and artifact_path.parent.resolve() == pointer_dir.resolve()
        and workspace.validate_review_target_name(artifact_path.name)
    ):
        wrote_pointer = (
            workspace.write_review_target_pointer(
                pointer_dir, canonical_tid, artifact_path.name
            )
            is not None
        )

    result: Dict[str, Any] = {
        "ok": False,
        "reason": "",
        "terminal": addr,
        "role": resolved_role,
        "task": args.task,
        "state": None,
        "status": None,
        "profile": profile,
        "since_source": since_source,
        "checks": {},
        "artifact_path": str(artifact_path) if artifact_path else None,
        "captured": False,
        "auth_retries": 0,
        "diagnostic": "",
    }

    try:
        if not _wait_until_settled(addr, args.timeout, args.auth_grace, result):
            return _emit_wait_result(result, args.json)

        # Terminal is live and idle/done. Now validate artifact or capture read-only review output.
        if artifact_path is None:
            if args.capture_review:
                _capture_review(
                    addr=addr,
                    canonical_tid=canonical_tid,
                    expected_round=expected_round,
                    profile=profile,
                    since_ts=since_ts,
                    min_bytes=args.min_bytes,
                    read_lines=args.read_lines,
                    result=result,
                )
                return _emit_wait_result(result, args.json)

            result["ok"] = True
            result["reason"] = "ok"
            return _emit_wait_result(result, args.json)

        # Priority 1: check if target artifact already exists on disk and is fresh & valid (never overwrite valid file)
        disk_ok, disk_checks, disk_errors = artifacts._evaluate_existing_artifact(
            artifact_path=artifact_path,
            min_bytes=args.min_bytes,
            since_ts=since_ts,
            profile=profile,
        )
        if disk_ok:
            if args.capture_review or profile == "review":
                disk_checks["capture_source"] = "disk"
            if profile == "final":
                task_for_index = args.task
                if not task_for_index and artifact_path is not None:
                    meta_for_index = workspace.read_task_meta(artifact_path.parent)
                    task_for_index = str(meta_for_index.get("task_id") or "") or None
                if task_for_index:
                    workspace.mark_run_index_status(
                        task_id=task_for_index,
                        run_dir=str(artifact_path.parent) if artifact_path else None,
                        status="done",
                    )
            result["ok"] = True
            result["reason"] = "ok"
            result["checks"] = disk_checks
            return _emit_wait_result(result, args.json)

        should_capture = bool(
            args.capture_review or (profile == "review" and not disk_checks["exists"])
        )
        if should_capture:
            _capture_review(
                addr=addr,
                canonical_tid=canonical_tid,
                expected_round=expected_round,
                profile=profile,
                since_ts=since_ts,
                min_bytes=args.min_bytes,
                read_lines=args.read_lines,
                result=result,
                artifact_path=artifact_path,
                disk_checks=disk_checks,
            )
            return _emit_wait_result(result, args.json)

        result["reason"] = "artifact_validation_failed"
        result["checks"] = disk_checks
        result["diagnostic"] = (
            "; ".join(disk_errors) + f". Inspect with `hc read {addr} --lines 100`."
        )
        return _emit_wait_result(result, args.json)
    finally:
        if wrote_pointer and pointer_dir is not None and artifact_path is not None:
            workspace.clear_review_target_pointer(
                pointer_dir, canonical_tid, artifact_path.name
            )
