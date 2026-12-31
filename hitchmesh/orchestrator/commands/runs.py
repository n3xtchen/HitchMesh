"""Implementation of the `hm list` and `hm prune` subcommands."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

from .. import common, workspace

LauncherError = common.LauncherError


def cmd_list(args: argparse.Namespace) -> int:
    entries, _, hc_warn = workspace.scan_run_entries(
        workdir=args.workdir,
        scope=args.scope,
        runs_root=args.runs_root,
    )
    if hc_warn and not args.json:
        common.eprint(
            f"warning: could not query hc terminals ({hc_warn}); terminal counts unknown"
        )

    if args.json:
        print(
            json.dumps(
                {
                    "scope": args.scope,
                    "hc_warning": hc_warn,
                    "runs": entries,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not entries:
        print("No managed HitchMesh run directories found.")
        return 0

    headers = ("TASK", "SCOPE", "STATE", "LIVE/TOT", "FILES", "AGE", "PROJECT", "PATH")
    rows = [
        (
            e["task_id"],
            e["scope"],
            e["state"],
            f"{e['live_terminals']}/{e['total_terminals']}"
            if e["live_terminals"] is not None
            else "?/?",
            str(e["artifact_count"]),
            e["age_human"],
            e["project"],
            e["path"],
        )
        for e in entries
    ]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*row))
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    if args.older_than < 0:
        raise LauncherError("--older-than must be >= 0", exit_code=2)

    entries, hc_counts, hc_warn = workspace.scan_run_entries(
        workdir=args.workdir,
        scope=args.scope,
        runs_root=args.runs_root,
    )
    if hc_counts is None and not args.force:
        raise LauncherError(
            f"Cannot verify live hc terminals ({hc_warn}); pass --force to prune without hc check",
            exit_code=1,
        )

    candidates: List[Dict[str, Any]] = []
    skipped_active: List[Dict[str, Any]] = []
    skipped_recent: List[Dict[str, Any]] = []
    for e in entries:
        if e["state"] == "active":
            skipped_active.append(e)
            continue
        if e["age_days"] < args.older_than:
            skipped_recent.append(e)
            continue
        workspace.assert_safe_rmtree_target(Path(e["path"]))
        candidates.append(e)

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "older_than_days": args.older_than,
                        "hc_warning": hc_warn,
                        "would_remove": candidates,
                        "skipped_active": skipped_active,
                        "skipped_recent": skipped_recent,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if not candidates:
                print("Nothing to prune.")
            for e in candidates:
                print(
                    f"[dry-run] remove {e['path']} (task={e['task_id']}, scope={e['scope']}, age={e['age_human']})"
                )
            if skipped_active:
                print(
                    f"Skipped active tasks ({len(skipped_active)}): {', '.join(e['task_id'] for e in skipped_active)}"
                )
            if skipped_recent:
                print(
                    f"Skipped recent tasks (< {args.older_than}d): {len(skipped_recent)}"
                )
        return 0

    removed: List[str] = []
    errors: List[str] = []
    for e in candidates:
        target = Path(e["path"])
        try:
            shutil.rmtree(target)
            removed.append(str(target))
            workspace.mark_run_index_status(
                task_id=e["task_id"],
                run_dir=str(target),
                status="cleaned",
            )
        except OSError as exc:
            errors.append(f"{target}: {exc}")

    if args.json:
        print(
            json.dumps(
                {
                    "older_than_days": args.older_than,
                    "hc_warning": hc_warn,
                    "removed": removed,
                    "skipped_active": [e["task_id"] for e in skipped_active],
                    "skipped_recent": [e["task_id"] for e in skipped_recent],
                    "errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if removed:
            for p in removed:
                print(f"Removed: {p}")
        else:
            print("Nothing pruned.")
        if skipped_active:
            print(
                f"Skipped active tasks ({len(skipped_active)}): {', '.join(e['task_id'] for e in skipped_active)}"
            )
        for err in errors:
            common.eprint(f"warning: {err}")
    return 1 if errors else 0
