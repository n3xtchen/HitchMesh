"""Implementation of the `hm init` subcommand."""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .. import common, hooks, ports, workspace

LauncherError = common.LauncherError


def cmd_init(args: argparse.Namespace) -> int:
    if args.max_rounds < 1:
        raise LauncherError("--max-rounds must be >= 1", exit_code=2)
    workdir = str(Path(args.workdir).expanduser().resolve())
    run_dir, scope, repo_root = workspace.resolve_task_dir(
        args.task,
        workdir=workdir,
        explicit_run_dir=args.run_dir,
    )
    task_file = run_dir / "task.md"
    meta_file = run_dir / common.META_FILENAME
    if task_file.exists() and not args.force:
        raise LauncherError(
            f"{task_file} already exists (pass --force to overwrite)",
            exit_code=1,
        )

    run_dir.mkdir(parents=True, exist_ok=True)
    detected_parent = None
    if not args.parent:
        backend = ports._TERMINAL_BACKEND
        if backend is not None and hasattr(backend, "current_terminal_id"):
            detected_parent = backend.current_terminal_id()
        else:
            detected_parent = os.environ.get("HC_TERMINAL_ID")
    parent_id = args.parent or detected_parent or "<L0_TERMINAL_ID>"
    goal = args.goal or "<填写冻结后的任务目标与完成标准>"
    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    content = workspace.build_task_md(
        task_id=args.task,
        goal=goal,
        scopes=args.scope or [],
        verifies=args.verify or [],
        workdir=workdir,
        run_dir=str(run_dir),
        max_rounds=args.max_rounds,
        parent_id=parent_id,
        created_at=created_at,
    )
    common._atomic_write_text(task_file, content)

    project_name = repo_root.name if repo_root else Path(workdir).name
    meta_payload = {
        "task_id": args.task,
        "runtime_dir": str(run_dir),
        "scope": scope,
        "project": project_name,
        "repo_root": str(repo_root) if repo_root else None,
        "workdir": workdir,
        "parent_id": parent_id,
        "max_rounds": args.max_rounds,
        "created_at": created_at,
        "updated_at": created_at,
        "terminals": [],
        common.CASE_VERSION_KEY: workspace.collect_hitchmesh_version(),
    }
    common._atomic_write_text(
        meta_file, json.dumps(meta_payload, ensure_ascii=False, indent=2)
    )
    workspace.upsert_run_index(
        task_id=args.task,
        run_dir=str(run_dir),
        repo=str(repo_root) if repo_root else workdir,
        root_terminal=parent_id,
        status="running",
        created_at=created_at,
        updated_at=created_at,
    )
    hooks.emit_task_init(
        task_id=args.task,
        run_dir=run_dir,
        repo_root=repo_root,
        project=project_name,
        scope=scope,
    )

    payload = {
        **meta_payload,
        "task_file": str(task_file),
        "meta_file": str(meta_file),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Initialized task '{args.task}' ({scope}): {task_file}")
    return 0
