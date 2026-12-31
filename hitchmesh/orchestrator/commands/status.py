"""Implementation of the `hm status` subcommand."""

from __future__ import annotations

import argparse
import json

from .. import ports, workspace


def cmd_status(args: argparse.Namespace) -> int:
    run_dir, scope, _ = workspace.resolve_existing_task_dir(
        args.task,
        workdir=args.workdir,
        explicit_run_dir=args.run_dir,
    )
    terminals = ports.get_terminal_backend().list_task_terminals(
        args.task, include_finished=args.all
    )
    artifacts = workspace.list_task_artifacts(run_dir)
    artifact_warnings = workspace.check_artifact_warnings(artifacts)
    meta = workspace.read_task_meta(run_dir)

    if args.json:
        print(
            json.dumps(
                {
                    "task_id": args.task,
                    "scope": scope,
                    "runtime_dir": str(run_dir) if run_dir.is_dir() else None,
                    "meta": meta or None,
                    "artifacts": artifacts,
                    "artifact_warnings": artifact_warnings,
                    "terminals": terminals,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"Task: {args.task}")
    if run_dir.is_dir():
        print(
            f"Runtime dir ({scope}): {run_dir} ({', '.join(artifacts) if artifacts else 'empty'})"
        )
    else:
        print(f"Runtime dir ({scope}): {run_dir} (not created)")
    for warn in artifact_warnings:
        print(f"Warning: {warn}")

    if not terminals:
        print("Terminals: none")
        return 0

    headers = ("ADDR", "NAME", "ROLE", "STATE", "STATUS", "TURN", "PARENT", "CWD")
    rows = [
        (
            str(t.get("address") or "-"),
            str(t.get("name") or "-"),
            str(t.get("role") or "-"),
            str(t.get("state") or "-"),
            str(t.get("status") or "-"),
            str(t.get("turn") if t.get("turn") is not None else "-"),
            str(t.get("parent") or "-"),
            str(t.get("cwd") or "-"),
        )
        for t in terminals
    ]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*row))
    return 0
