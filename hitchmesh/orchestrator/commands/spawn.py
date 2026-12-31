"""Implementation of the `hm spawn` subcommand."""

from __future__ import annotations

import argparse
import json
import os
import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import cli_builder, common, hooks, ports, workspace

LauncherError = common.LauncherError


def _resolve_spawn_review_run_dir(
    args: argparse.Namespace,
    cwd: str,
) -> Optional[Path]:
    """Resolve existing runtime dir for `--role review` env injection."""
    if args.role != "review":
        return None
    explicit_run_dir = getattr(args, "run_dir", None)
    if args.task:
        cand, _, _ = workspace.resolve_existing_task_dir(
            args.task,
            workdir=cwd,
            explicit_run_dir=explicit_run_dir,
        )
        return cand if cand.is_dir() else None
    raw_dir = explicit_run_dir or common.get_env("HM_RUN_DIR")
    if raw_dir and str(raw_dir).strip():
        cand = Path(str(raw_dir).strip()).expanduser().resolve()
        return cand if cand.is_dir() else None
    return None


def _resolve_no_space(args: argparse.Namespace, cfg: Dict[str, Any]) -> bool:
    if args.no_space:
        return True
    if args.space:
        return False
    env_no_space = common.parse_env_bool("HM_NO_SPACE")
    if env_no_space is not None:
        return env_no_space
    return bool(cfg.get("no_space", True))


def _build_worker_command(
    args: argparse.Namespace,
    cfg: Dict[str, Any],
    caller_info: Dict[str, Any],
    prompt_text: str,
    prompt_file: Optional[str],
    extra_args: List[str],
) -> Tuple[Optional[str], List[str], Optional[str], Optional[str]]:
    """Resolve template or direct CLI command.

    Returns (template_name, worker_argv, resolved_cli, resolved_model).
    """
    has_overrides = any(
        [
            args.cli,
            args.model,
            args.effort,
            args.thinking,
            args.provider,
            args.mode,
            args.no_session,
            extra_args,
        ]
    )
    backend = ports.get_terminal_backend()
    template_name, tmpl_warn = backend.match_template(
        role=args.role,
        explicit_template=args.template,
        no_template=args.no_template,
        has_overrides=has_overrides,
        template_candidates=cfg.get("template_candidates"),
    )
    if tmpl_warn:
        common.eprint(f"warning: {tmpl_warn}")

    if template_name:
        ignored_flags = [
            flag
            for flag, active in (
                ("--cli", args.cli),
                ("--model", args.model),
                ("--effort", args.effort),
                ("--thinking", args.thinking),
                ("--provider", args.provider),
                ("--mode", args.mode),
                ("--no-session", args.no_session),
            )
            if active
        ]
        if ignored_flags:
            common.eprint(
                f"warning: {', '.join(ignored_flags)} ignored when --template is specified"
            )
        if extra_args:
            common.eprint("warning: --extra-arg is ignored when --template is specified")
        return template_name, [template_name, prompt_text], f"template:{template_name}", None

    caller_cli, caller_model = cli_builder.detect_caller_cli_and_model(
        caller_info,
        fallback=not bool(args.cli),
        config_default_cli=cfg.get("default_cli"),
    )
    resolved_cli = args.cli or caller_cli or "agy"
    if args.model:
        resolved_model = args.model
    elif (
        not args.no_inherit_model
        and caller_cli
        and resolved_cli == caller_cli
        and caller_model
    ):
        resolved_model = caller_model
    else:
        resolved_model = None

    cli_overrides = cfg.get("cli_overrides") or {}
    worker_argv = cli_builder.build_cli_command(
        cli=resolved_cli,
        role=args.role,
        model=resolved_model,
        effort=args.effort,
        thinking=args.thinking,
        provider=args.provider,
        mode=args.mode,
        prompt_text=prompt_text,
        prompt_file=prompt_file,
        no_session=args.no_session,
        cli_override=cli_overrides.get(resolved_cli),
        extra_args=extra_args,
    )
    return None, worker_argv, resolved_cli, resolved_model


def _apply_review_env_injection(
    args: argparse.Namespace,
    review_run_dir: Optional[Path],
    cfg: Dict[str, Any],
    caller_info: Dict[str, Any],
    template_name: Optional[str],
    worker_argv: List[str],
    resolved_cli: Optional[str],
    resolved_model: Optional[str],
    prompt_text: str,
    prompt_file: Optional[str],
    extra_args: List[str],
) -> Tuple[List[str], List[str], Dict[str, str], Optional[str], Optional[str]]:
    """Inject HM_ROLE/HM_RUN_DIR env vars for read-only review workers.

    Returns (hc_env_args, spawn_argv, review_env, resolved_cli, resolved_model).
    """
    spawn_argv = list(worker_argv)
    if args.role != "review" or review_run_dir is None:
        return [], spawn_argv, {}, resolved_cli, resolved_model

    review_env = {
        "HM_ROLE": "review",
        "HM_RUN_DIR": str(review_run_dir),
    }
    backend = ports.get_terminal_backend()
    supports_env = (
        backend.supports_env_injection()
        if hasattr(backend, "supports_env_injection")
        else backend._hc_run_supports_env()
    )
    if supports_env:
        hc_env_args = [
            "--env",
            f"HM_ROLE={review_env['HM_ROLE']}",
            "--env",
            f"HM_RUN_DIR={review_env['HM_RUN_DIR']}",
        ]
        return hc_env_args, spawn_argv, review_env, resolved_cli, resolved_model

    if not template_name:
        spawn_argv = [
            "env",
            f"HM_ROLE={review_env['HM_ROLE']}",
            f"HM_RUN_DIR={review_env['HM_RUN_DIR']}",
            *worker_argv,
        ]
        return [], spawn_argv, review_env, resolved_cli, resolved_model

    tmpl_specs, _ = backend.list_hc_template_specs()
    expanded_tmpl = cli_builder._expand_template_command_for_review(
        tmpl_specs.get(template_name, ""),
        prompt_text=prompt_text,
        prompt_file=prompt_file,
    )
    if expanded_tmpl is not None:
        spawn_argv = [
            "env",
            f"HM_ROLE={review_env['HM_ROLE']}",
            f"HM_RUN_DIR={review_env['HM_RUN_DIR']}",
            *expanded_tmpl,
        ]
        return [], spawn_argv, review_env, resolved_cli, resolved_model

    if not args.template:
        # Auto-matched template has an opaque command; fall back to direct CLI build so env injection succeeds.
        fb_cli, fb_model = cli_builder.detect_caller_cli_and_model(
            caller_info,
            fallback=True,
            config_default_cli=cfg.get("default_cli"),
        )
        effective_cli = fb_cli or "agy"
        fb_resolved_model = (
            fb_model if (not args.no_inherit_model and fb_model) else None
        )
        cli_overrides = cfg.get("cli_overrides") or {}
        fb_argv = cli_builder.build_cli_command(
            cli=effective_cli,
            role=args.role,
            model=fb_resolved_model,
            effort=args.effort,
            thinking=args.thinking,
            provider=args.provider,
            mode=args.mode,
            prompt_text=prompt_text,
            prompt_file=prompt_file,
            no_session=args.no_session,
            cli_override=cli_overrides.get(effective_cli),
            extra_args=extra_args,
        )
        spawn_argv = [
            "env",
            f"HM_ROLE={review_env['HM_ROLE']}",
            f"HM_RUN_DIR={review_env['HM_RUN_DIR']}",
            *fb_argv,
        ]
        return [], spawn_argv, review_env, effective_cli, fb_resolved_model

    common.eprint(
        f"warning: hc run does not support --env and template '{template_name}' "
        f"command cannot be expanded; cannot inject HM_ROLE/HM_RUN_DIR; "
        f"hm wait fallback will be used"
    )
    return [], spawn_argv, {}, resolved_cli, resolved_model


def _record_spawn_metadata(
    args: argparse.Namespace,
    cwd: str,
    address: str,
    name: str,
    resolved_cli: Optional[str],
    resolved_model: Optional[str],
    space_id: Optional[str],
    parent_id: Optional[str],
    review_run_dir: Optional[Path],
    prompt_file: Optional[str],
) -> None:
    if args.role == "review" and review_run_dir is not None and prompt_file:
        pm = common.REVIEW_PROMPT_FILENAME_RE.match(Path(prompt_file).name)
        if pm:
            workspace.write_review_target_pointer(
                review_run_dir,
                address,
                f"review-r{pm.group(1)}.md",
            )

    if not args.task:
        return

    run_dir_for_hook, scope_for_hook, repo_root_for_hook = (
        workspace.resolve_existing_task_dir(
            args.task,
            workdir=cwd,
            explicit_run_dir=getattr(args, "run_dir", None),
        )
    )
    spawned_at = common._utc_now_iso()
    if run_dir_for_hook.is_dir():
        workspace.update_task_meta_spawn(
            run_dir=run_dir_for_hook,
            terminal_id=address,
            name=name,
            role=args.role,
            cli=resolved_cli,
            model=resolved_model,
            read_only=args.role in common.READ_ONLY_ROLES,
            cwd=cwd,
            space_id=space_id,
            updated_at=spawned_at,
        )
    workspace.upsert_run_index(
        task_id=args.task,
        run_dir=str(run_dir_for_hook) if run_dir_for_hook.is_dir() else "",
        repo=str(repo_root_for_hook) if repo_root_for_hook else cwd,
        root_terminal=parent_id,
        status="running",
        updated_at=spawned_at,
        space_id=space_id,
    )
    hooks.emit_worker_spawn(
        task_id=args.task,
        cwd=cwd,
        run_dir=run_dir_for_hook,
        repo_root=repo_root_for_hook,
        project=repo_root_for_hook.name if repo_root_for_hook else Path(cwd).name,
        scope=scope_for_hook,
        role=args.role,
    )


def cmd_spawn(args: argparse.Namespace) -> int:
    if args.task:
        common.validate_task_id(args.task)
    if args.space is not None and args.no_space:
        raise LauncherError(
            "--space and --no-space cannot be combined", exit_code=2
        )

    name = common.validate_terminal_name(
        args.name or common.default_terminal_name(args.role, args.task or "job")
    )
    cwd = str(Path(args.cwd).expanduser().resolve())
    if not Path(cwd).is_dir():
        raise LauncherError(f"Working directory does not exist: {cwd}", exit_code=2)

    prompt_text, prompt_file = cli_builder.resolve_prompt_text(
        args.prompt, args.prompt_file
    )
    cfg = cli_builder.load_config(args.config)
    extra_args = list(args.extra_arg or [])
    backend = ports.get_terminal_backend()
    caller_env_id = (
        backend.current_terminal_id()
        if hasattr(backend, "current_terminal_id")
        else os.environ.get("HC_TERMINAL_ID")
    )
    parent_id = args.parent or caller_env_id
    caller_info = backend.get_caller_info(caller_env_id)

    effective_no_space = _resolve_no_space(args, cfg)
    space_id, space_warn = backend.detect_herdr_space(
        caller_info, args.space, effective_no_space
    )
    if space_warn:
        common.eprint(f"warning: {space_warn}")

    template_name, worker_argv, resolved_cli, resolved_model = _build_worker_command(
        args=args,
        cfg=cfg,
        caller_info=caller_info,
        prompt_text=prompt_text,
        prompt_file=prompt_file,
        extra_args=extra_args,
    )

    hc_cmd: List[str] = ["hc", "run", "--bg", "--json", "--name", name, "--cwd", cwd]
    labels: Dict[str, str] = {common.LABEL_ROLE: args.role}
    if args.task:
        labels[common.LABEL_TASK] = args.task
    if parent_id:
        labels[common.LABEL_PARENT] = parent_id
    if space_id:
        labels["herdr.space"] = space_id

    for k, v in labels.items():
        hc_cmd.extend(["--label", f"{k}={v}"])

    if args.parent:
        hc_cmd.extend(["--parent", args.parent])
    if args.outlive_parent:
        hc_cmd.append("--outlive-parent")
    if args.no_notify:
        hc_cmd.append("--no-notify")

    review_run_dir = _resolve_spawn_review_run_dir(args, cwd)
    hc_env_args, spawn_argv, review_env, resolved_cli, resolved_model = (
        _apply_review_env_injection(
            args=args,
            review_run_dir=review_run_dir,
            cfg=cfg,
            caller_info=caller_info,
            template_name=template_name,
            worker_argv=worker_argv,
            resolved_cli=resolved_cli,
            resolved_model=resolved_model,
            prompt_text=prompt_text,
            prompt_file=prompt_file,
            extra_args=extra_args,
        )
    )
    hc_cmd.extend(hc_env_args)

    hc_cmd.append("--")
    hc_cmd.extend(spawn_argv)

    if args.dry_run:
        if args.json:
            dry_payload: Dict[str, Any] = {
                "dry_run": True,
                "name": name,
                "role": args.role,
                "task": args.task,
                "cwd": cwd,
                "cli": resolved_cli,
                "model": resolved_model,
                "labels": labels,
                "command": hc_cmd,
                "shell_command": shlex.join(hc_cmd),
            }
            if review_env:
                dry_payload["env"] = review_env
            print(json.dumps(dry_payload, ensure_ascii=False, indent=2))
        else:
            print(shlex.join(hc_cmd))
        return 0

    run_data = backend.run_json_cmd(hc_cmd)
    address = str(run_data.get("address") or name)
    detail = backend.get_caller_info(address) or run_data
    first_msg = detail.get("first_message") or run_data.get("first_message")

    _record_spawn_metadata(
        args=args,
        cwd=cwd,
        address=address,
        name=name,
        resolved_cli=resolved_cli,
        resolved_model=resolved_model,
        space_id=space_id,
        parent_id=parent_id,
        review_run_dir=review_run_dir,
        prompt_file=prompt_file,
    )

    result: Dict[str, Any] = {
        "address": address,
        "name": name,
        "role": args.role,
        "task": args.task,
        "cwd": cwd,
        "cli": resolved_cli,
        "model": resolved_model,
        "labels": detail.get("labels") or labels,
        "state": detail.get("state") or run_data.get("state"),
        "first_message": first_msg,
    }
    if review_env:
        result["env"] = review_env

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        fm_state = "n/a"
        if isinstance(first_msg, dict):
            fm_state = f"sent={first_msg.get('sent')}"
            if first_msg.get("reason"):
                fm_state += f" ({first_msg['reason']})"
        print(
            f"Spawned {args.role}: address={address} name={name} cli={resolved_cli}"
            + (f" model={resolved_model}" if resolved_model else "")
            + (f" space={space_id}" if space_id else "")
            + f" first_message={fm_state}"
        )

    if isinstance(first_msg, dict) and first_msg.get("sent") is False:
        reason = first_msg.get("reason", "unknown")
        common.eprint(
            f"ERROR: first_message was NOT sent to {address} (reason: {reason}). "
            f"Inspect with `hc read {address}` before resending."
        )
        return 4
    return 0
