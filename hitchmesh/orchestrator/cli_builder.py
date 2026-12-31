"""Config loading, caller CLI/model inference, prompt resolution, and CLI argv builders."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import common

LauncherError = common.LauncherError

_SHELL_CONTROL_TOKENS = {";", "&&", "||", "|", ">", ">>", "<", "&"}


def load_config(explicit_config: Optional[str] = None) -> Dict[str, Any]:
    """Load and validate orchestrator section from unified HitchMesh config."""
    return common.load_orchestrator_config(explicit_config)


def normalize_cli_name(raw_name: Optional[str]) -> Optional[str]:
    if not raw_name:
        return None
    base = Path(raw_name).name.lower()
    aliases = {
        "antigravity": "agy",
        "agy": "agy",
        "pi": "pi",
        "claude": "claude",
        "claude-code": "claude",
        "codex": "codex",
    }
    return aliases.get(base)


def extract_model_from_argv(argv: Any) -> Optional[str]:
    if not isinstance(argv, list):
        return None
    for idx, token in enumerate(argv):
        if token in ("--model", "-m") and idx + 1 < len(argv):
            return str(argv[idx + 1])
        if isinstance(token, str) and token.startswith("--model="):
            return token.split("=", 1)[1]
    return None


def detect_caller_cli_and_model(
    caller_info: Dict[str, Any],
    fallback: bool = True,
    config_default_cli: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Infer calling CLI and model from caller terminal metadata.

    When fallback=True (default), falls back to HM_DEFAULT_CLI > config.default_cli > 'agy'
    with a stderr warning if the caller CLI cannot be detected.
    When fallback=False, returns (None, model) without warning or fallback.
    """
    fg = (
        caller_info.get("foreground")
        if isinstance(caller_info.get("foreground"), dict)
        else {}
    )
    fg_argv = fg.get("argv") or caller_info.get("argv")
    cli = normalize_cli_name(fg.get("name"))
    if not cli and isinstance(fg_argv, list) and fg_argv:
        cli = normalize_cli_name(str(fg_argv[0]))
    if not cli:
        cli = normalize_cli_name(common.get_env("HM_CALLER_CLI"))
    if not cli and fallback:
        fallback_sources = (
            ("HM_DEFAULT_CLI", common.get_env("HM_DEFAULT_CLI")),
            ("config.default_cli", config_default_cli),
        )
        had_invalid = False
        for source_name, raw_val in fallback_sources:
            if not raw_val or not raw_val.strip():
                continue
            normalized = normalize_cli_name(raw_val.strip())
            if normalized:
                cli = normalized
                common.eprint(
                    f"warning: could not detect caller CLI from terminal metadata or HM_CALLER_CLI; "
                    f"falling back to {source_name}='{cli}'"
                )
                break
            had_invalid = True
            common.eprint(
                f"warning: invalid {source_name}='{raw_val}'; trying next fallback"
            )
        if not cli:
            cli = "agy"
            prefix = (
                "warning: could not detect caller CLI, falling back to default 'agy'"
                if had_invalid
                else "warning: could not detect caller CLI from terminal metadata or HM_CALLER_CLI; "
                "falling back to default 'agy'"
            )
            common.eprint(prefix)
    model = extract_model_from_argv(fg_argv)
    return cli, model


def _expand_template_command_for_review(
    command_str: str,
    prompt_text: str,
    prompt_file: Optional[str],
) -> Optional[List[str]]:
    """Expand a simple hc template command string into direct CLI argv with prompt args.

    Returns None when the command is empty, contains shell control constructs, or
    does not invoke a supported CLI.
    """
    raw = (command_str or "").strip()
    if not raw or "\n" in raw or "`" in raw or "$(" in raw:
        return None
    try:
        tokens = shlex.split(raw)
    except ValueError:
        return None
    if not tokens:
        return None
    if any(tok in _SHELL_CONTROL_TOKENS for tok in tokens):
        return None
    cli = normalize_cli_name(tokens[0])
    if cli not in common.SUPPORTED_CLIS:
        return None

    expanded = list(tokens)
    if cli == "agy":
        expanded.extend(["-i", prompt_text])
        return expanded
    if cli == "pi":
        expanded.append("--")
        if prompt_file:
            expanded.append(f"@{prompt_file}")
            expanded.append(
                prompt_text
                if prompt_text != f"Read and execute all instructions in {prompt_file}"
                else "Follow the instructions in the attached file."
            )
        else:
            expanded.append(prompt_text)
        return expanded
    # claude / codex
    expanded.append(prompt_text)
    return expanded


def resolve_prompt_text(
    prompt: Optional[str], prompt_file: Optional[str]
) -> Tuple[str, Optional[str]]:
    """Validate prompt inputs and return (inline_prompt_text, prompt_file_path)."""
    resolved_file: Optional[str] = None
    if prompt_file:
        p = Path(prompt_file).expanduser().resolve()
        if not p.is_file():
            raise LauncherError(f"Prompt file not found: {p}", exit_code=2)
        resolved_file = str(p)

    if prompt and resolved_file:
        if resolved_file in prompt:
            return prompt, resolved_file
        return f"Read and follow {resolved_file}. {prompt}", resolved_file
    if resolved_file:
        return f"Read and execute all instructions in {resolved_file}", resolved_file
    if prompt:
        return prompt, None
    raise LauncherError("Either --prompt or --prompt-file is required", exit_code=2)


def _build_agy_command(
    base_args: List[str],
    model: Optional[str],
    effort: Optional[str],
    thinking: Optional[str],
    provider: Optional[str],
    mode: Optional[str],
    is_readonly: bool,
    has_readonly_override: bool,
    readonly_override: List[str],
    extras: List[str],
    prompt_text: str,
) -> List[str]:
    cmd = ["agy", *base_args]
    if model:
        cmd.extend(["--model", model])
    if effort:
        if effort not in common.KNOWN_AGY_EFFORTS:
            common.eprint(
                f"warning: unknown agy --effort '{effort}' "
                f"(known: {', '.join(common.KNOWN_AGY_EFFORTS)}); passing through"
            )
        cmd.extend(["--effort", effort])
    if mode:
        if mode not in common.KNOWN_AGY_MODES:
            common.eprint(
                f"warning: unknown agy --mode '{mode}' "
                f"(known: {', '.join(common.KNOWN_AGY_MODES)}); passing through"
            )
        cmd.extend(["--mode", mode])
    elif is_readonly:
        cmd.extend(readonly_override if has_readonly_override else ["--mode", "plan"])
    if thinking or provider:
        common.eprint("warning: --thinking/--provider are ignored for agy CLI")
    cmd.extend(extras)
    cmd.extend(["-i", prompt_text])
    return cmd


def _build_pi_command(
    base_args: List[str],
    model: Optional[str],
    effort: Optional[str],
    thinking: Optional[str],
    provider: Optional[str],
    mode: Optional[str],
    no_session: bool,
    is_readonly: bool,
    has_readonly_override: bool,
    readonly_override: List[str],
    extras: List[str],
    prompt_text: str,
    prompt_file: Optional[str],
) -> List[str]:
    cmd = ["pi", *base_args]
    if provider:
        cmd.extend(["--provider", provider])
    if model:
        cmd.extend(["--model", model])
    if thinking:
        if thinking not in common.KNOWN_PI_THINKINGS:
            common.eprint(
                f"warning: unknown pi --thinking '{thinking}' "
                f"(known: {', '.join(common.KNOWN_PI_THINKINGS)}); passing through"
            )
        cmd.extend(["--thinking", thinking])
    if effort:
        common.eprint("warning: --effort is ignored for pi CLI (use --thinking)")
    if mode:
        common.eprint("warning: --mode is ignored for pi CLI")
    if no_session:
        cmd.append("--no-session")
    if is_readonly:
        if has_readonly_override and not mode:
            cmd.extend(readonly_override)
        else:
            cmd.extend(["--exclude-tools", "edit,write"])
    cmd.extend(extras)
    cmd.append("--")
    if prompt_file:
        cmd.append(f"@{prompt_file}")
        cmd.append(
            prompt_text
            if prompt_text != f"Read and execute all instructions in {prompt_file}"
            else "Follow the instructions in the attached file."
        )
    else:
        cmd.append(prompt_text)
    return cmd


def _build_claude_command(
    base_args: List[str],
    model: Optional[str],
    effort: Optional[str],
    thinking: Optional[str],
    provider: Optional[str],
    mode: Optional[str],
    is_readonly: bool,
    has_readonly_override: bool,
    readonly_override: List[str],
    extras: List[str],
    prompt_text: str,
) -> List[str]:
    cmd = ["claude", *base_args]
    if model:
        cmd.extend(["--model", model])
    if effort:
        if effort not in common.KNOWN_CLAUDE_EFFORTS:
            common.eprint(
                f"warning: unknown claude --effort '{effort}' "
                f"(known: {', '.join(common.KNOWN_CLAUDE_EFFORTS)}); passing through"
            )
        cmd.extend(["--effort", effort])
    if mode:
        if mode not in common.KNOWN_CLAUDE_MODES:
            common.eprint(
                f"warning: unknown claude --permission-mode '{mode}' "
                f"(known: {', '.join(common.KNOWN_CLAUDE_MODES)}); passing through"
            )
        cmd.extend(["--permission-mode", mode])
    elif is_readonly:
        cmd.extend(
            readonly_override
            if has_readonly_override
            else ["--permission-mode", "plan"]
        )
    if thinking or provider:
        common.eprint("warning: --thinking/--provider are ignored for claude CLI")
    cmd.extend(extras)
    cmd.append(prompt_text)
    return cmd


def _build_codex_command(
    base_args: List[str],
    model: Optional[str],
    effort: Optional[str],
    thinking: Optional[str],
    provider: Optional[str],
    mode: Optional[str],
    is_readonly: bool,
    has_readonly_override: bool,
    readonly_override: List[str],
    extras: List[str],
    prompt_text: str,
) -> List[str]:
    cmd = ["codex", *base_args]
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["-c", f"model_reasoning_effort={effort}"])
    if is_readonly:
        if has_readonly_override and not mode:
            cmd.extend(readonly_override)
        else:
            cmd.extend(["--sandbox", "read-only"])
    if thinking or provider or mode:
        common.eprint("warning: --thinking/--provider/--mode are ignored for codex CLI")
    cmd.extend(extras)
    cmd.append(prompt_text)
    return cmd


def build_cli_command(
    cli: str,
    role: str,
    model: Optional[str],
    effort: Optional[str],
    thinking: Optional[str],
    provider: Optional[str],
    mode: Optional[str],
    prompt_text: str,
    prompt_file: Optional[str],
    no_session: bool = False,
    cli_override: Optional[Dict[str, List[str]]] = None,
    extra_args: Optional[List[str]] = None,
) -> List[str]:
    """Assemble safe interactive CLI arguments for agy, pi, claude, or codex."""
    if cli not in common.SUPPORTED_CLIS:
        raise LauncherError(
            f"Unsupported --cli '{cli}': expected one of {', '.join(common.SUPPORTED_CLIS)}",
            exit_code=2,
        )

    is_readonly = role in common.READ_ONLY_ROLES
    override = cli_override or {}
    has_readonly_override = "readonly_args" in override
    readonly_override = override.get("readonly_args", [])
    extras = list(extra_args or [])

    if "base_args" in override:
        base_args = list(override["base_args"])
    elif cli == "codex":
        base_args = ["--no-daemon"]
    else:
        base_args = []

    if cli == "agy":
        return _build_agy_command(
            base_args,
            model,
            effort,
            thinking,
            provider,
            mode,
            is_readonly,
            has_readonly_override,
            readonly_override,
            extras,
            prompt_text,
        )
    if cli == "pi":
        return _build_pi_command(
            base_args,
            model,
            effort,
            thinking,
            provider,
            mode,
            no_session,
            is_readonly,
            has_readonly_override,
            readonly_override,
            extras,
            prompt_text,
            prompt_file,
        )
    if cli == "claude":
        return _build_claude_command(
            base_args,
            model,
            effort,
            thinking,
            provider,
            mode,
            is_readonly,
            has_readonly_override,
            readonly_override,
            extras,
            prompt_text,
        )
    return _build_codex_command(
        base_args,
        model,
        effort,
        thinking,
        provider,
        mode,
        is_readonly,
        has_readonly_override,
        readonly_override,
        extras,
        prompt_text,
    )
