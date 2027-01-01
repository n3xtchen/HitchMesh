"""Read-only environment diagnostics for HitchMesh (`hm doctor`)."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from .. import config, herdr, paths
from . import install

LEGACY_HOOKS_GROUP = "hc-session"
LEGACY_PI_EXT_NAME = "hc-session.ts"
LEGACY_CLI_NAME = "hc-session"
LEGACY_MOD_NAME = "subagent-handoff"
LEGACY_SKILL_NAME = "hc-subagent"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # "ok" | "warn" | "fail" | "skip"
    detail: str


def _safe_resolve(path: Path) -> Path | None:
    try:
        return path.resolve(strict=False)
    except (OSError, RuntimeError):
        return None


def _is_link_to(path: Path, expected: Path) -> bool:
    if not path.is_symlink():
        return False
    cur = _safe_resolve(path)
    exp = _safe_resolve(expected)
    return cur is not None and exp is not None and cur == exp


def _check_cli() -> list[CheckResult]:
    results: list[CheckResult] = []
    expected = _safe_resolve(install.cli_source_path()) or install.cli_source_path()
    target_dir = install.bin_dir()

    for cmd in install.CLI_BIN_NAMES:
        cand = target_dir / cmd
        resolved = shutil.which(cmd)
        resolved_path = _safe_resolve(Path(resolved)) if resolved else None

        if cand.exists() or cand.is_symlink():
            if not _is_link_to(cand, expected):
                results.append(
                    CheckResult(
                        f"cli:{cmd}",
                        "fail",
                        f"{cand} does not symlink to {expected}",
                    )
                )
            elif resolved_path is None:
                results.append(
                    CheckResult(
                        f"cli:{cmd}",
                        "fail",
                        f"{cand} is linked correctly, but '{cmd}' is not resolvable in PATH",
                    )
                )
            elif resolved_path != expected:
                results.append(
                    CheckResult(
                        f"cli:{cmd}",
                        "fail",
                        f"PATH resolves '{cmd}' to {resolved} instead of {expected}",
                    )
                )
            else:
                results.append(CheckResult(f"cli:{cmd}", "ok", f"{cand} -> {expected}"))
        elif resolved_path == expected:
            results.append(CheckResult(f"cli:{cmd}", "ok", f"PATH resolves {cmd} -> {expected}"))
        else:
            results.append(
                CheckResult(
                    f"cli:{cmd}",
                    "fail",
                    f"{cmd} not installed at {cand} or not pointing to {expected}",
                )
            )

    legacy_cli = target_dir / LEGACY_CLI_NAME
    if legacy_cli.exists() or legacy_cli.is_symlink():
        results.append(
            CheckResult(
                "legacy:cli",
                "fail",
                f"legacy CLI leftover found: {legacy_cli}",
            )
        )
    return results


def _check_herdr() -> list[CheckResult]:
    results: list[CheckResult] = []
    hc_bin = herdr.find_hc_bin()
    hc_resolved = shutil.which(hc_bin) if hc_bin else None
    if not hc_bin:
        results.append(CheckResult("herdr-core", "fail", "hc binary not found in PATH or HC_BIN"))
    elif not hc_resolved:
        results.append(
            CheckResult("herdr-core", "fail", f"hc binary is not executable: {hc_bin}")
        )
    else:
        results.append(CheckResult("herdr-core", "ok", f"found {hc_resolved}"))
        try:
            proc = herdr.run_hc(["ls", "--json"], capture_output=True, text=True, timeout=5, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                items: Any = None
                if isinstance(data, list):
                    items = data
                elif isinstance(data, dict):
                    items = data.get("terminals", [])
                legacy_terms: list[str] = []
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        state = item.get("state")
                        labels = item.get("labels")
                        if state == "live" and isinstance(labels, dict) and any(
                            k in labels for k in ("hc.task", "hc.role", "hc.parent", "hc.worker", "hc.round")
                        ):
                            tid = str(item.get("id") or "?")
                            legacy_terms.append(tid)
                if legacy_terms:
                    results.append(
                        CheckResult(
                            "legacy:terminals",
                            "warn",
                            f"live terminals using legacy hc.* labels: {', '.join(legacy_terms)}",
                        )
                    )
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass

    herdr_app = shutil.which("herdr-app")
    if not herdr_app:
        results.append(CheckResult("herdr-app", "skip", "herdr-app not found in PATH"))
    else:
        mod_path = str(install.mod_source_path())
        try:
            proc = subprocess.run(
                [herdr_app, "check", mod_path],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                results.append(CheckResult("herdr-app", "ok", f"mod check passed: {mod_path}"))
            else:
                msg = (proc.stderr or proc.stdout).strip().splitlines()
                detail = msg[0] if msg else f"exit code {proc.returncode}"
                results.append(CheckResult("herdr-app", "fail", f"mod check failed: {detail}"))
        except (OSError, subprocess.SubprocessError) as exc:
            results.append(CheckResult("herdr-app", "warn", f"mod check error: {exc}"))
    return results


def _check_hooks_and_extensions() -> list[CheckResult]:
    results: list[CheckResult] = []
    cfg_path = install.hooks_config_path()
    assets = install.collect_runtime_assets()
    agy_targets = [dst for _src, dst, _mode, kind in assets if kind == "agy-hook"]

    try:
        _write_path, exists, data = install.load_hooks_json(cfg_path)
    except install.OpsError as exc:
        results.append(CheckResult("hooks.json", "fail", str(exc)))
    else:
        if not exists:
            results.append(CheckResult("hooks.json", "fail", f"missing {cfg_path}"))
        else:
            if install.HOOKS_GROUP_NAME not in data:
                results.append(
                    CheckResult(
                        "hooks.json:group",
                        "fail",
                        f"{install.HOOKS_GROUP_NAME} missing from {cfg_path}",
                    )
                )
            elif agy_targets:
                expected_group = install.desired_hooks_group(agy_targets[0])
                actual_group = data.get(install.HOOKS_GROUP_NAME)
                if actual_group != expected_group:
                    missing_events = (
                        [k for k in expected_group if k not in actual_group]
                        if isinstance(actual_group, dict)
                        else list(expected_group)
                    )
                    suffix = (
                        f" (missing events: {', '.join(missing_events)}; run `hm install hooks`)"
                        if missing_events
                        else ""
                    )
                    results.append(
                        CheckResult(
                            "hooks.json:group",
                            "fail",
                            f"{install.HOOKS_GROUP_NAME} in {cfg_path} does not match expected command for {agy_targets[0]}{suffix}",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            "hooks.json:group",
                            "ok",
                            f"{install.HOOKS_GROUP_NAME} present and valid in {cfg_path}",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        "hooks.json:group",
                        "ok",
                        f"{install.HOOKS_GROUP_NAME} present and valid in {cfg_path}",
                    )
                )
            if LEGACY_HOOKS_GROUP in data:
                results.append(
                    CheckResult(
                        "legacy:hooks.json",
                        "fail",
                        f"legacy '{LEGACY_HOOKS_GROUP}' group still present in {cfg_path}",
                    )
                )

    for _src, dst, _mode, kind in assets:
        label = f"asset:{kind}"
        if not dst.is_file():
            results.append(CheckResult(label, "fail", f"missing {dst}"))
        elif kind == "agy-hook" and not os.access(dst, os.X_OK):
            results.append(CheckResult(label, "fail", f"not executable: {dst}"))
        else:
            results.append(CheckResult(label, "ok", str(dst)))

    legacy_pi = install.pi_ext_dir() / LEGACY_PI_EXT_NAME
    if legacy_pi.exists() or legacy_pi.is_symlink():
        results.append(CheckResult("legacy:pi-ext", "fail", f"legacy extension leftover: {legacy_pi}"))

    legacy_agy = install.hooks_dir() / "hc-session-agy.sh"
    if legacy_agy.exists() or legacy_agy.is_symlink():
        results.append(CheckResult("legacy:agy-hook", "fail", f"legacy agy hook leftover: {legacy_agy}"))

    return results


def _check_mods_and_skills() -> list[CheckResult]:
    results: list[CheckResult] = []
    mod_dst = install.mods_dir() / install.MOD_DIRNAME
    mod_src = install.mod_source_path()
    if _is_link_to(mod_dst, mod_src):
        results.append(CheckResult("mod:hitchmesh-handoff", "ok", f"{mod_dst} -> {mod_src.resolve()}"))
    else:
        results.append(
            CheckResult(
                "mod:hitchmesh-handoff",
                "fail",
                f"{mod_dst} missing or not linked to {mod_src.resolve()}",
            )
        )

    legacy_mod = install.mods_dir() / LEGACY_MOD_NAME
    if legacy_mod.exists() or legacy_mod.is_symlink():
        results.append(CheckResult("legacy:mod", "fail", f"legacy mod leftover: {legacy_mod}"))

    skills_root = install.skills_dir()
    for name in install.SKILL_NAMES:
        dst = skills_root / name
        src = install.skill_source_path(name)
        if _is_link_to(dst, src):
            results.append(CheckResult(f"skill:{name}", "ok", f"{dst} -> {src.resolve()}"))
        else:
            results.append(
                CheckResult(
                    f"skill:{name}",
                    "fail",
                    f"{dst} missing or not linked to {src.resolve()}",
                )
            )

    legacy_skill = skills_root / LEGACY_SKILL_NAME
    if legacy_skill.exists() or legacy_skill.is_symlink():
        results.append(CheckResult("legacy:skill", "fail", f"legacy skill leftover: {legacy_skill}"))

    return results


def _check_config_and_env() -> list[CheckResult]:
    results: list[CheckResult] = []
    env_cfg = os.environ.get("HM_CONFIG", "").strip()
    cfg_path = Path(env_cfg).expanduser() if env_cfg else paths.default_config_path()

    if cfg_path.is_symlink() and not cfg_path.exists():
        results.append(CheckResult("config", "fail", f"broken config symlink: {cfg_path}"))
    elif not cfg_path.exists():
        if env_cfg:
            results.append(CheckResult("config", "fail", f"HM_CONFIG target not found: {cfg_path}"))
        else:
            results.append(CheckResult("config", "ok", f"{cfg_path} not present (using defaults)"))
    else:
        try:
            raw_text = cfg_path.read_text(encoding="utf-8")
            raw = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            results.append(CheckResult("config", "fail", f"invalid config file {cfg_path}: {exc}"))
        else:
            if not isinstance(raw, dict):
                results.append(
                    CheckResult(
                        "config",
                        "fail",
                        f"invalid config file {cfg_path}: top-level value must be a JSON object",
                    )
                )
            else:
                unknown = [k for k in raw if k not in config.UNIFIED_CONFIG_SECTIONS]
                if unknown:
                    results.append(
                        CheckResult(
                            "config",
                            "warn",
                            f"unknown top-level keys in {cfg_path}: {', '.join(unknown)}",
                        )
                    )
                else:
                    results.append(CheckResult("config", "ok", f"valid unified config: {cfg_path}"))

    # Note: legacy env var compatibility was retired; check only known obsolete names.
    legacy_env_names = (
        ("HC_SUBAGENT_CONFIG", "HM_CONFIG"),
        ("HC_CASE_STORE_CONFIG", "HM_CONFIG"),
        ("HC_SUBAGENT_INDEX_PATH", "HM_INDEX_PATH"),
        ("HC_SUBAGENT_RUN_DIR", "HM_RUN_DIR"),
        ("HC_SUBAGENT_RUNS_ROOT", "HM_RUNS_ROOT"),
        ("HC_SUBAGENT_TMP_ROOT", "HM_TMP_ROOT"),
        ("HC_SUBAGENT_NO_SPACE", "HM_NO_SPACE"),
        ("HC_SUBAGENT_NO_ARCHIVE", "HM_NO_ARCHIVE"),
        ("HC_CALLER_CLI", "HM_CALLER_CLI"),
        ("HC_DEFAULT_CLI", "HM_DEFAULT_CLI"),
        ("HC_SESSION_CACHE_DIR", "HM_SESSION_CACHE_DIR"),
        ("HC_SESSION_AGENT_PID", "HM_SESSION_AGENT_PID"),
        ("HC_SESSION_BIN_DIR", "HM_BIN_DIR"),
        ("HC_SESSION_HOOKS_CONFIG", "HM_HOOKS_CONFIG"),
        ("HC_SESSION_HOOKS_DIR", "HM_HOOKS_DIR"),
        ("HC_SESSION_PI_EXT_DIR", "HM_PI_EXT_DIR"),
        ("HC_CASES_RCLONE_BIN", "HM_CASES_RCLONE_BIN"),
        ("HC_CASES_RCLONE_REMOTE", "HM_CASES_RCLONE_REMOTE"),
        ("HC_CASES_LEDGER_DIR", "HM_CASES_LEDGER_DIR"),
        ("HC_CASES_STATE_DIR", "HM_CASES_STATE_DIR"),
        ("HC_CASES_MIRROR_LEDGER", "HM_CASES_MIRROR_LEDGER"),
    )
    legacy_vars: list[str] = []
    for old_name, new_name in legacy_env_names:
        val = os.environ.get(old_name)
        if val is not None and val.strip() != "":
            legacy_vars.append(f"{old_name} -> {new_name}")
    if legacy_vars:
        results.append(
            CheckResult(
                "legacy:env",
                "warn",
                f"deprecated env vars set: {', '.join(legacy_vars)}",
            )
        )
    return results


def collect_checks() -> list[CheckResult]:
    results: list[CheckResult] = []
    results.extend(_check_cli())
    results.extend(_check_herdr())
    results.extend(_check_hooks_and_extensions())
    results.extend(_check_mods_and_skills())
    results.extend(_check_config_and_env())
    return results


def run_doctor(*, as_json: bool = False, stream: Any = None) -> int:
    out_stream = stream or sys.stdout
    results = collect_checks()
    has_fail = any(r.status == "fail" for r in results)

    if as_json:
        payload = {
            "ok": not has_fail,
            "checks": [asdict(r) for r in results],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False), file=out_stream)
    else:
        for r in results:
            tag = r.status.upper().ljust(4)
            print(f"[{tag}] {r.name}: {r.detail}", file=out_stream)
        fails = sum(1 for r in results if r.status == "fail")
        warns = sum(1 for r in results if r.status == "warn")
        summary = "PASS" if not has_fail else "FAIL"
        print(f"\nDoctor {summary}: {fails} failed, {warns} warning(s)", file=out_stream)

    return 1 if has_fail else 0


def doctor_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hm doctor",
        description="Read-only diagnostics for HitchMesh installations, hooks, symlinks, and legacy leftovers.",
    )
    parser.add_argument("--json", action="store_true", help="Output check results as JSON")
    args = parser.parse_args(argv)
    return run_doctor(as_json=args.json)
