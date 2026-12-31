"""Implementation of the `hm cleanup` subcommand."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
from typing import Any, Dict, List, Optional

from .. import common, hooks, ports, workspace

LauncherError = common.LauncherError


def cmd_cleanup(args: argparse.Namespace) -> int:
    if args.clean_dir and args.role:
        raise LauncherError(
            "--clean-dir cannot be combined with --role (shared artifacts may still be in use)",
            exit_code=2,
        )

    backend = ports.get_terminal_backend()
    self_id = (
        backend.current_terminal_id()
        if hasattr(backend, "current_terminal_id")
        else os.environ.get("HC_TERMINAL_ID")
    )
    terminals = backend.list_task_terminals(args.task, include_finished=True)
    if args.role:
        terminals = [t for t in terminals if t.get("role") == args.role]

    targets: List[Dict[str, Any]] = []
    skipped_self = False
    for t in terminals:
        if self_id and t.get("address") == self_id:
            skipped_self = True
            continue
        targets.append(t)

    # Kill L2 workers before L1 coordinator to avoid cascading race errors
    targets.sort(key=lambda t: common.ROLE_CLEANUP_ORDER.get(str(t.get("role")), 99))

    run_dir, _scope, _ = workspace.resolve_existing_task_dir(
        args.task,
        workdir=args.workdir,
        explicit_run_dir=args.run_dir,
    )
    will_clean_dir = bool(args.clean_dir and run_dir.is_dir())
    artifact_warnings = (
        workspace.check_artifact_warnings(workspace.list_task_artifacts(run_dir))
        if will_clean_dir
        else []
    )
    if will_clean_dir:
        workspace.assert_safe_rmtree_target(run_dir)

    actions: List[Dict[str, Any]] = []
    for t in targets:
        addr = str(t["address"])
        is_live = t.get("state") == "live"
        cmds = (
            ([["hc", "kill", addr], ["hc", "rm", addr]])
            if is_live
            else ([["hc", "rm", addr]])
        )
        actions.append(
            {
                "address": addr,
                "name": t.get("name"),
                "role": t.get("role"),
                "state": t.get("state"),
                "commands": [shlex.join(c) for c in cmds],
            }
        )

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "task_id": args.task,
                        "skipped_self": skipped_self,
                        "targets": actions,
                        "clean_dir": str(run_dir) if will_clean_dir else None,
                        "artifact_warnings": artifact_warnings,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if not actions and not will_clean_dir:
                print(f"Nothing to clean up for task '{args.task}'.")
            for act in actions:
                print(
                    f"[dry-run] {act['address']} ({act['name'] or '-'}, role={act['role']}, state={act['state']}): "
                    + " && ".join(act["commands"])
                )
            if will_clean_dir:
                print(f"[dry-run] remove directory {run_dir}")
            for warn in artifact_warnings:
                print(f"[dry-run] warning: {warn}")
        return 0

    archived_case_id: Optional[str] = None
    if not args.role and not args.no_archive and run_dir.is_dir():
        archived_case_id = hooks.emit_task_cleanup(
            task_id=args.task,
            cwd=args.workdir,
            run_dir=run_dir,
        )

    errors: List[str] = []
    cleaned: List[str] = []
    for act in actions:
        addr = act["address"]
        try:
            if act["state"] == "live":
                backend.kill_terminal(addr)
            rm_ok, rm_err = backend.remove_terminal(addr)
            if not rm_ok:
                errors.append(rm_err)
            else:
                cleaned.append(addr)
        except LauncherError as exc:
            errors.append(exc.message)

    removed_dir: Optional[str] = None
    if will_clean_dir:
        shutil.rmtree(run_dir)
        removed_dir = str(run_dir)

    if not args.role:
        has_final = (
            not will_clean_dir
            and run_dir.is_dir()
            and (run_dir / "final.md").is_file()
            and (run_dir / "final.md").stat().st_size > 0
        )
        next_index_status = "done" if has_final else "cleaned"
        workspace.mark_run_index_status(
            task_id=args.task,
            run_dir=str(run_dir),
            status=next_index_status,
        )

    if args.json:
        print(
            json.dumps(
                {
                    "task_id": args.task,
                    "cleaned": cleaned,
                    "skipped_self": skipped_self,
                    "archived_case_id": archived_case_id,
                    "removed_dir": removed_dir,
                    "artifact_warnings": artifact_warnings,
                    "errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(
            f"Cleaned terminals for task '{args.task}': {', '.join(cleaned) if cleaned else 'none'}"
        )
        if removed_dir:
            print(f"Removed directory: {removed_dir}")
        for warn in artifact_warnings:
            common.eprint(f"warning: {warn}")
        if skipped_self:
            print(f"Skipped caller terminal: {self_id}")
        for err in errors:
            common.eprint(f"warning: {err}")

    return 1 if errors else 0
