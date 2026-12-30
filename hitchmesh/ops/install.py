"""Unified installer and uninstaller for HitchMesh external integration points."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import sys
import tempfile
import time
from typing import Any, Callable, Iterable

from .. import compat, paths
from ..adapters import list_adapters

COMPONENTS: tuple[str, ...] = ("cli", "hooks", "mods", "skills")
HOOKS_GROUP_NAME = "hitchmesh-session"
MOD_DIRNAME = "hitchmesh-handoff"
SKILL_NAMES: tuple[str, ...] = ("hitchmesh", "task-retro")
CLI_BIN_NAMES: tuple[str, ...] = ("hm", "hitchmesh")


class OpsError(RuntimeError):
    """Raised when an install, uninstall, or validation step fails safely."""

    exit_code: int = 1


class OpsUsageError(OpsError):
    """Raised when CLI arguments or component names are invalid."""

    exit_code: int = 2


def bin_dir() -> Path:
    raw = compat.get_env("HM_BIN_DIR")
    if raw and raw.strip():
        return Path(raw.strip()).expanduser()
    return Path.home() / ".local" / "bin"


def hooks_config_path() -> Path:
    raw = compat.get_env("HM_HOOKS_CONFIG")
    if raw and raw.strip():
        return Path(raw.strip()).expanduser()
    return Path.home() / ".gemini" / "config" / "hooks.json"


def hooks_dir() -> Path:
    raw = compat.get_env("HM_HOOKS_DIR")
    if raw and raw.strip():
        return Path(raw.strip()).expanduser()
    return Path.home() / ".gemini" / "config" / "hooks"


def pi_ext_dir() -> Path:
    raw = compat.get_env("HM_PI_EXT_DIR")
    if raw and raw.strip():
        return Path(raw.strip()).expanduser()
    return Path.home() / ".pi" / "agent" / "extensions"


def mods_dir() -> Path:
    return paths.xdg_config_home() / "herdr-app" / "mods"


def skills_dir() -> Path:
    return Path.home() / ".agents" / "skills"


def cli_source_path() -> Path:
    return paths.REPO_ROOT / "bin" / "hm"


def mod_source_path() -> Path:
    return paths.REPO_ROOT / "mods" / MOD_DIRNAME


def skill_source_path(name: str) -> Path:
    return paths.REPO_ROOT / "skills" / name


def resolve_target_follow_symlink(path: Path) -> Path:
    """Resolve *path* if it is a symlink, converting loop/OS errors to OpsError."""
    if not path.is_symlink():
        return path
    try:
        return path.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise OpsError(f"failed to resolve symlink {path}: {exc}") from exc


def resolve_hooks_target(config_path: Path) -> Path:
    return resolve_target_follow_symlink(config_path)


def check_parent_creatable(target: Path) -> None:
    cur = target.parent
    while not cur.exists() and not cur.is_symlink():
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    if cur.is_symlink() and not cur.exists():
        raise OpsError(f"parent path is a broken symlink: {cur}")
    if cur.exists() and not cur.is_dir():
        raise OpsError(f"parent path is not a directory: {cur}")
    if cur.exists() and not os.access(cur, os.W_OK | os.X_OK):
        raise OpsError(f"parent directory is not writable: {cur}")


def write_bytes_atomic(
    path: Path,
    payload: bytes,
    *,
    mode: int | None = None,
    default_mode: int = 0o644,
    follow_symlink: bool = True,
) -> Path:
    """Atomically write *payload* to *path* (following symlinks when enabled)."""
    write_path = resolve_target_follow_symlink(path) if follow_symlink else path
    exists = write_path.exists()
    existing_mode: int | None = None
    if exists and write_path.is_file():
        try:
            existing_mode = stat.S_IMODE(write_path.stat().st_mode)
        except OSError:
            existing_mode = None

    write_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(write_path.parent), prefix=".hitchmesh.tmp.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        target_mode = mode if mode is not None else (existing_mode if existing_mode is not None else default_mode)
        os.chmod(tmp_name, target_mode)
        os.replace(tmp_name, write_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return write_path


def write_json_atomic(
    path: Path,
    data: dict[str, Any],
    *,
    mode: int | None = None,
    default_mode: int = 0o644,
    follow_symlink: bool = True,
) -> Path:
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return write_bytes_atomic(
        path,
        payload,
        mode=mode,
        default_mode=default_mode,
        follow_symlink=follow_symlink,
    )


def load_hooks_json(config_path: Path) -> tuple[Path, bool, dict[str, Any]]:
    write_path = resolve_hooks_target(config_path)
    exists = write_path.exists()
    if not exists:
        return write_path, False, {}
    try:
        raw = write_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise OpsError(f"failed to read {config_path}: {exc}") from exc
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise OpsError(f"failed to parse {config_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise OpsError(f"{config_path} root must be a JSON object")
    return write_path, True, data


def write_hooks_json_atomic(
    write_path: Path,
    exists: bool,
    data: dict[str, Any],
    *,
    backup: bool = True,
    out: Callable[[str], None] = print,
) -> Path | None:
    backup_path: Path | None = None
    if exists and backup:
        ts = time.strftime("%Y%m%d%H%M%S", time.gmtime())
        backup_path = write_path.with_name(f"{write_path.name}.bak.{ts}")
        idx = 1
        while backup_path.exists():
            backup_path = write_path.with_name(f"{write_path.name}.bak.{ts}.{idx}")
            idx += 1
        shutil.copy2(write_path, backup_path)
        out(f"Backed up {write_path} -> {backup_path}")

    write_json_atomic(write_path, data, default_mode=0o644, follow_symlink=False)
    return backup_path


def _check_symlink_install_target(src: Path, dst: Path) -> None:
    if not src.exists():
        raise OpsError(f"missing source path: {src}")
    check_parent_creatable(dst)
    if (dst.exists() or dst.is_symlink()) and not dst.is_symlink():
        raise OpsError(f"refusing to overwrite non-symlink: {dst}")


def _check_symlink_remove_target(dst: Path, expected_src: Path | None = None) -> None:
    if not dst.exists() and not dst.is_symlink():
        return
    check_parent_creatable(dst)
    if not dst.is_symlink():
        raise OpsError(f"refusing to remove non-symlink: {dst}")
    if expected_src is not None:
        try:
            cur_resolved = dst.resolve(strict=False)
            exp_resolved = expected_src.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise OpsError(f"failed to resolve symlink {dst}: {exc}") from exc
        if cur_resolved != exp_resolved and dst.exists():
            raise OpsError(
                f"refusing to remove symlink pointing outside this repo: {dst} -> {cur_resolved}"
            )


def _install_file_atomic(
    src: Path,
    dst: Path,
    mode: int,
    *,
    dry_run: bool,
    out: Callable[[str], None],
) -> None:
    if not src.is_file():
        raise OpsError(f"missing source file: {src}")
    if dst.is_dir() and not dst.is_symlink():
        raise OpsError(f"refusing to overwrite directory: {dst}")
    if dst.is_file() and not dst.is_symlink():
        try:
            same_content = dst.read_bytes() == src.read_bytes()
            same_mode = (dst.stat().st_mode & 0o777) == mode
        except OSError:
            same_content = False
            same_mode = False
        if same_content and same_mode:
            out(f"Already up to date: {dst}")
            return

    if dry_run:
        out(f"[dry-run] mkdir -p {dst.parent}")
        out(f"[dry-run] install -m {oct(mode)[2:].zfill(4)} {src} {dst}")
        return

    write_bytes_atomic(dst, src.read_bytes(), mode=mode, follow_symlink=False)
    out(f"Installed {dst}")


def _install_symlink(
    src: Path,
    dst: Path,
    *,
    dry_run: bool,
    out: Callable[[str], None],
) -> None:
    if not src.exists():
        raise OpsError(f"missing source path: {src}")
    src_resolved = src.resolve()

    if dst.is_symlink():
        try:
            cur_resolved = dst.resolve(strict=False)
        except (OSError, RuntimeError):
            cur_resolved = None
        if cur_resolved == src_resolved:
            out(f"Already linked: {dst} -> {src_resolved}")
            return
        if dry_run:
            out(f"[dry-run] relink {dst} -> {src_resolved}")
            return
        dst.unlink()
        dst.symlink_to(src_resolved)
        out(f"Relinked {dst} -> {src_resolved}")
        return

    if dst.exists():
        raise OpsError(f"refusing to overwrite non-symlink: {dst}")

    if dry_run:
        out(f"[dry-run] mkdir -p {dst.parent}")
        out(f"[dry-run] ln -s {src_resolved} {dst}")
        return

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.symlink_to(src_resolved)
    out(f"Linked {dst} -> {src_resolved}")


def _remove_symlink(
    dst: Path,
    *,
    expected_src: Path | None = None,
    dry_run: bool,
    out: Callable[[str], None],
) -> None:
    if not dst.exists() and not dst.is_symlink():
        out(f"Not present: {dst}")
        return
    _check_symlink_remove_target(dst, expected_src=expected_src)
    if dry_run:
        out(f"[dry-run] rm symlink {dst}")
        return
    dst.unlink()
    out(f"Removed symlink {dst}")


def _remove_file(
    dst: Path,
    *,
    dry_run: bool,
    out: Callable[[str], None],
) -> None:
    if not dst.exists() and not dst.is_symlink():
        out(f"Not present: {dst}")
        return
    if dst.is_dir() and not dst.is_symlink():
        raise OpsError(f"refusing to remove directory: {dst}")
    if dry_run:
        out(f"[dry-run] rm -f {dst}")
        return
    dst.unlink()
    out(f"Removed {dst}")


def _asset_target(kind: str, name: str) -> tuple[Path, int]:
    if kind == "agy-hook":
        return hooks_dir() / name, 0o755
    if kind == "pi-extension":
        return pi_ext_dir() / name, 0o644
    raise OpsError(f"unsupported runtime asset target_kind: {kind}")


def collect_runtime_assets() -> list[tuple[Path, Path, int, str]]:
    """Return list of `(src, dst, mode, target_kind)` from registered adapters."""
    items: list[tuple[Path, Path, int, str]] = []
    for adapter in list_adapters():
        for asset in adapter.runtime_assets():
            dst, mode = _asset_target(asset.target_kind, asset.target_name)
            items.append((asset.source, dst, mode, asset.target_kind))
    return items


def desired_hooks_group(hook_script: Path) -> dict[str, list[dict[str, Any]]]:
    hook_cmd = f'HM_SESSION_AGENT_PID="$PPID" /bin/sh {shlex.quote(str(hook_script))}'
    return {
        "SessionStart": [{"type": "command", "command": hook_cmd, "timeout": 10}],
        "PreInvocation": [{"type": "command", "command": hook_cmd, "timeout": 10}],
        "Stop": [{"type": "command", "command": hook_cmd, "timeout": 10}],
    }


def preflight_install(components: Iterable[str] | None = None) -> list[str]:
    """Validate all selected components before mutating the filesystem."""
    selected = _normalize_components(components)
    for name in selected:
        if name == "cli":
            src = cli_source_path()
            target_dir = bin_dir()
            for bin_name in CLI_BIN_NAMES:
                _check_symlink_install_target(src, target_dir / bin_name)
        elif name == "hooks":
            assets = collect_runtime_assets()
            for src, dst, _mode, _kind in assets:
                if not src.is_file():
                    raise OpsError(f"missing source file: {src}")
                if dst.is_dir() and not dst.is_symlink():
                    raise OpsError(f"refusing to overwrite directory: {dst}")
                check_parent_creatable(dst)
            cfg_path = hooks_config_path()
            check_parent_creatable(resolve_hooks_target(cfg_path))
            load_hooks_json(cfg_path)
        elif name == "mods":
            _check_symlink_install_target(mod_source_path(), mods_dir() / MOD_DIRNAME)
        elif name == "skills":
            target_root = skills_dir()
            for skill_name in SKILL_NAMES:
                _check_symlink_install_target(skill_source_path(skill_name), target_root / skill_name)
    return selected


def preflight_uninstall(components: Iterable[str] | None = None) -> list[str]:
    """Validate all selected components before removing symlinks or hook entries."""
    selected = _normalize_components(components)
    for name in selected:
        if name == "cli":
            src = cli_source_path()
            target_dir = bin_dir()
            for bin_name in CLI_BIN_NAMES:
                _check_symlink_remove_target(target_dir / bin_name, expected_src=src)
        elif name == "hooks":
            cfg_path = hooks_config_path()
            if cfg_path.exists() or cfg_path.is_symlink():
                check_parent_creatable(resolve_hooks_target(cfg_path))
                load_hooks_json(cfg_path)
            for _src, dst, _mode, _kind in collect_runtime_assets():
                if (dst.exists() or dst.is_symlink()) and dst.is_dir() and not dst.is_symlink():
                    raise OpsError(f"refusing to remove directory: {dst}")
                if dst.exists() or dst.is_symlink():
                    check_parent_creatable(dst)
        elif name == "mods":
            _check_symlink_remove_target(mods_dir() / MOD_DIRNAME, expected_src=mod_source_path())
        elif name == "skills":
            target_root = skills_dir()
            for skill_name in SKILL_NAMES:
                _check_symlink_remove_target(
                    target_root / skill_name,
                    expected_src=skill_source_path(skill_name),
                )
    return selected


def _install_cli(*, dry_run: bool, out: Callable[[str], None]) -> None:
    src = cli_source_path()
    target_dir = bin_dir()
    for name in CLI_BIN_NAMES:
        _install_symlink(src, target_dir / name, dry_run=dry_run, out=out)


def _uninstall_cli(*, dry_run: bool, out: Callable[[str], None]) -> None:
    src = cli_source_path()
    target_dir = bin_dir()
    for name in CLI_BIN_NAMES:
        _remove_symlink(target_dir / name, expected_src=src, dry_run=dry_run, out=out)


def _install_hooks(*, dry_run: bool, out: Callable[[str], None]) -> None:
    assets = collect_runtime_assets()
    cfg_path = hooks_config_path()
    write_path, exists, data = load_hooks_json(cfg_path)

    agy_hook_targets: list[Path] = []
    for src, dst, mode, kind in assets:
        _install_file_atomic(src, dst, mode, dry_run=dry_run, out=out)
        if kind == "agy-hook":
            agy_hook_targets.append(dst)

    if agy_hook_targets:
        desired = desired_hooks_group(agy_hook_targets[0])
        if data.get(HOOKS_GROUP_NAME) == desired:
            out(f"hooks.json already up to date: {cfg_path}")
        elif dry_run:
            verb = "update" if exists else "create"
            out(
                f"[dry-run] {verb} {cfg_path} "
                f"(group: {HOOKS_GROUP_NAME}, backup before change)"
            )
        else:
            data[HOOKS_GROUP_NAME] = desired
            write_hooks_json_atomic(write_path, exists, data, backup=True, out=out)
            out(f"Updated {cfg_path} with {HOOKS_GROUP_NAME} group")


def _uninstall_hooks(*, dry_run: bool, out: Callable[[str], None]) -> None:
    assets = collect_runtime_assets()
    cfg_path = hooks_config_path()

    # Remove hooks.json group BEFORE deleting scripts to avoid dangling hooks.
    if cfg_path.exists() or cfg_path.is_symlink():
        write_path, exists, data = load_hooks_json(cfg_path)
        if exists and HOOKS_GROUP_NAME in data:
            if dry_run:
                out(
                    f"[dry-run] remove {HOOKS_GROUP_NAME} group from "
                    f"{cfg_path} (backup before change)"
                )
            else:
                del data[HOOKS_GROUP_NAME]
                write_hooks_json_atomic(write_path, exists, data, backup=True, out=out)
                out(f"Removed {HOOKS_GROUP_NAME} group from {cfg_path}")
        else:
            out(f"{HOOKS_GROUP_NAME} group not present in {cfg_path}")

    for _src, dst, _mode, _kind in assets:
        _remove_file(dst, dry_run=dry_run, out=out)


def _install_mods(*, dry_run: bool, out: Callable[[str], None]) -> None:
    _install_symlink(mod_source_path(), mods_dir() / MOD_DIRNAME, dry_run=dry_run, out=out)


def _uninstall_mods(*, dry_run: bool, out: Callable[[str], None]) -> None:
    _remove_symlink(
        mods_dir() / MOD_DIRNAME,
        expected_src=mod_source_path(),
        dry_run=dry_run,
        out=out,
    )


def _install_skills(*, dry_run: bool, out: Callable[[str], None]) -> None:
    target_root = skills_dir()
    for name in SKILL_NAMES:
        _install_symlink(skill_source_path(name), target_root / name, dry_run=dry_run, out=out)


def _uninstall_skills(*, dry_run: bool, out: Callable[[str], None]) -> None:
    target_root = skills_dir()
    for name in SKILL_NAMES:
        _remove_symlink(
            target_root / name,
            expected_src=skill_source_path(name),
            dry_run=dry_run,
            out=out,
        )


def _normalize_components(components: Iterable[str] | None) -> list[str]:
    if not components:
        return list(COMPONENTS)
    result: list[str] = []
    for name in components:
        if name not in COMPONENTS:
            raise OpsUsageError(
                f"unknown component '{name}' (expected one of: {', '.join(COMPONENTS)})"
            )
        if name not in result:
            result.append(name)
    return result


def run_install(
    components: Iterable[str] | None = None,
    *,
    dry_run: bool = False,
    out: Callable[[str], None] = print,
) -> int:
    selected = preflight_install(components)
    handlers = {
        "cli": _install_cli,
        "hooks": _install_hooks,
        "mods": _install_mods,
        "skills": _install_skills,
    }
    for name in selected:
        out(f"[install:{name}]")
        handlers[name](dry_run=dry_run, out=out)
    if dry_run:
        out("[dry-run] Complete. No files were modified.")
    return 0


def run_uninstall(
    components: Iterable[str] | None = None,
    *,
    dry_run: bool = False,
    out: Callable[[str], None] = print,
) -> int:
    selected = preflight_uninstall(components)
    handlers = {
        "cli": _uninstall_cli,
        "hooks": _uninstall_hooks,
        "mods": _uninstall_mods,
        "skills": _uninstall_skills,
    }
    for name in selected:
        out(f"[uninstall:{name}]")
        handlers[name](dry_run=dry_run, out=out)
    if dry_run:
        out("[dry-run] Complete. No files were modified.")
    return 0


def _build_parser(prog: str, desc: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description=desc)
    parser.add_argument(
        "components",
        nargs="*",
        metavar="component",
        help=f"Optional components: {', '.join(COMPONENTS)} (default: all)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned actions without modifying files",
    )
    return parser


def install_main(argv: list[str] | None = None) -> int:
    parser = _build_parser(
        "hm install",
        "Install HitchMesh CLI symlinks, agent hooks/extensions, Herdr mod, and skills.",
    )
    args = parser.parse_args(argv)
    try:
        return run_install(args.components, dry_run=args.dry_run)
    except OpsError as exc:
        print(f"hm install: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"hm install: {exc}", file=sys.stderr)
        return 1


def uninstall_main(argv: list[str] | None = None) -> int:
    parser = _build_parser(
        "hm uninstall",
        "Uninstall HitchMesh symlinks and hooks while preserving user config, ledger, and cache.",
    )
    args = parser.parse_args(argv)
    try:
        return run_uninstall(args.components, dry_run=args.dry_run)
    except OpsError as exc:
        print(f"hm uninstall: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"hm uninstall: {exc}", file=sys.stderr)
        return 1
