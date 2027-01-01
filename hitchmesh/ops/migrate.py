"""Automated migration and rollback from legacy `hc-*` environments."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable

from .. import paths
from . import doctor, install


def _legacy_orchestrator_config_path(cfg_home: Path) -> Path:
    return cfg_home / "hc-subagent" / "config.json"


def _legacy_case_store_config_path(cfg_home: Path) -> Path:
    return cfg_home / "hc-case-store" / "config.json"


def _legacy_index_path(state_home: Path) -> Path:
    return state_home / "hc-subagent" / "index.json"

LEGACY_CLI_NAME = "hc-session"
LEGACY_AGY_HOOK_NAME = "hc-session-agy.sh"
LEGACY_HOOKS_GROUP = "hc-session"
LEGACY_PI_EXT_NAME = "hc-session.ts"
LEGACY_MOD_NAME = "subagent-handoff"
LEGACY_SKILL_NAME = "hc-subagent"
MANIFEST_NAME = "manifest.json"
GITIGNORE_MARKER = ".hm-runs/"

_SAFE_BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class MigrateError(RuntimeError):
    """Raised when migration or rollback cannot proceed safely."""


@dataclass(frozen=True)
class AssetItem:
    category: str
    path: Path
    exists: bool
    is_symlink: bool
    link_target: str | None
    action: str
    blocked: str | None = None


def backups_root() -> Path:
    return paths.xdg_state_home() / "hitchmesh" / "backups"


def _legacy_cases_dir() -> Path:
    return paths.xdg_data_home() / "hc-cases"


def _validate_backup_dir(backup_id: str) -> Path:
    """Validate *backup_id* strictly stays directly under `backups_root()`."""
    if (
        not backup_id
        or backup_id in (".", "..")
        or not _SAFE_BACKUP_ID_RE.match(backup_id)
        or "/" in backup_id
        or "\\" in backup_id
    ):
        raise MigrateError(f"invalid backup-id: '{backup_id}'")
    root_resolved = backups_root().resolve()
    bdir = (root_resolved / backup_id).resolve()
    if bdir.parent != root_resolved:
        raise MigrateError(f"backup-id escapes backup root: '{backup_id}'")
    return bdir


def _safe_backup_file(bdir: Path, rel_path: str) -> Path:
    """Resolve a manifest-recorded relative backup path safely inside *bdir*."""
    if not isinstance(rel_path, str) or not rel_path or Path(rel_path).is_absolute():
        raise MigrateError(f"invalid backup entry path: '{rel_path}'")
    bdir_resolved = bdir.resolve()
    target = (bdir_resolved / rel_path).resolve()
    try:
        target.relative_to(bdir_resolved)
    except ValueError as exc:
        raise MigrateError(f"backup entry escapes backup dir: '{rel_path}'") from exc
    return target


def _load_json_object_strict(path: Path, label: str) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MigrateError(f"failed to read {label} ({path}): {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MigrateError(f"invalid JSON in {label} ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise MigrateError(f"invalid {label} ({path}): top-level value must be a JSON object")
    return data


def _read_global_gitignore() -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "config", "--global", "core.excludesfile"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def _link_target(path: Path) -> str | None:
    if not path.is_symlink():
        return None
    try:
        return os.readlink(path)
    except OSError:
        return None


def _inspect_legacy_symlink(category: str, path: Path, action: str) -> AssetItem:
    is_sym = path.is_symlink()
    exists = path.exists() or is_sym
    blocked = None
    if exists and not is_sym:
        blocked = f"not a symlink; refusing to remove automatically: {path}"
    return AssetItem(
        category=category,
        path=path,
        exists=exists,
        is_symlink=is_sym,
        link_target=_link_target(path),
        action=action if exists else "skip (not present)",
        blocked=blocked,
    )


def _inspect_legacy_file(category: str, path: Path, action: str) -> AssetItem:
    is_sym = path.is_symlink()
    exists = path.exists() or is_sym
    blocked = None
    if exists and not is_sym and path.is_dir():
        blocked = f"expected file or symlink, found directory: {path}"
    elif exists:
        try:
            install.check_parent_creatable(path)
        except install.OpsError as exc:
            blocked = str(exc)
    return AssetItem(
        category=category,
        path=path,
        exists=exists,
        is_symlink=is_sym,
        link_target=_link_target(path),
        action=action if exists else "skip (not present)",
        blocked=blocked,
    )


def plan_migration() -> list[AssetItem]:
    """Read-only inventory of all legacy assets and preflight conflict checks."""
    items: list[AssetItem] = []
    cfg_home = paths.xdg_config_home()
    state_home = paths.xdg_state_home()

    items.append(
        _inspect_legacy_symlink(
            "cli",
            install.bin_dir() / LEGACY_CLI_NAME,
            "remove legacy symlink; install hm/hitchmesh",
        )
    )

    items.append(
        _inspect_legacy_file(
            "agy-hook",
            install.hooks_dir() / LEGACY_AGY_HOOK_NAME,
            "backup and remove (after hooks.json group removal)",
        )
    )

    hooks_cfg = install.hooks_config_path()
    has_legacy_group = False
    hooks_blocked = None
    if hooks_cfg.exists() or hooks_cfg.is_symlink():
        try:
            _wp, _ex, data = install.load_hooks_json(hooks_cfg)
            has_legacy_group = LEGACY_HOOKS_GROUP in data
        except install.OpsError as exc:
            hooks_blocked = str(exc)
    items.append(
        AssetItem(
            category="hooks.json",
            path=hooks_cfg,
            exists=hooks_cfg.exists() or hooks_cfg.is_symlink(),
            is_symlink=hooks_cfg.is_symlink(),
            link_target=_link_target(hooks_cfg),
            action=f"backup and remove '{LEGACY_HOOKS_GROUP}' group"
            if has_legacy_group
            else "skip (no legacy group)",
            blocked=hooks_blocked,
        )
    )

    items.append(
        _inspect_legacy_file(
            "pi-extension",
            install.pi_ext_dir() / LEGACY_PI_EXT_NAME,
            "backup and remove; install hm-session.ts",
        )
    )

    items.append(
        _inspect_legacy_symlink(
            "mod",
            install.mods_dir() / LEGACY_MOD_NAME,
            "remove legacy symlink; install hitchmesh-handoff",
        )
    )

    items.append(
        _inspect_legacy_symlink(
            "skill:hc-subagent",
            install.skills_dir() / LEGACY_SKILL_NAME,
            "remove legacy symlink; install hitchmesh",
        )
    )

    task_retro_dst = install.skills_dir() / "task-retro"
    task_retro_src = install.skill_source_path("task-retro").resolve()
    tr_is_sym = task_retro_dst.is_symlink()
    tr_exists = task_retro_dst.exists() or tr_is_sym
    tr_blocked = None
    tr_action = "skip (not present); install task-retro"
    if tr_exists:
        if not tr_is_sym:
            tr_blocked = f"not a symlink; refusing to replace: {task_retro_dst}"
            tr_action = "blocked"
        else:
            try:
                cur_res = task_retro_dst.resolve(strict=False)
            except (OSError, RuntimeError):
                cur_res = None
            if cur_res == task_retro_src:
                tr_action = "already linked to this repo"
            else:
                tr_action = f"relink to {task_retro_src}"
    items.append(
        AssetItem(
            category="skill:task-retro",
            path=task_retro_dst,
            exists=tr_exists,
            is_symlink=tr_is_sym,
            link_target=_link_target(task_retro_dst),
            action=tr_action,
            blocked=tr_blocked,
        )
    )

    new_cfg_path = paths.default_config_path()
    existing_cfg_data: dict[str, Any] = {}
    if new_cfg_path.exists() or new_cfg_path.is_symlink():
        try:
            target = install.resolve_target_follow_symlink(new_cfg_path)
            if target.exists():
                existing_cfg_data = _load_json_object_strict(target, "unified config.json")
        except (install.OpsError, MigrateError) as exc:
            items.append(
                AssetItem(
                    category="config:unified",
                    path=new_cfg_path,
                    exists=True,
                    is_symlink=new_cfg_path.is_symlink(),
                    link_target=_link_target(new_cfg_path),
                    action="blocked",
                    blocked=str(exc),
                )
            )

    old_orch = _legacy_orchestrator_config_path(cfg_home)
    orch_blocked = None
    orch_action = "skip (not present)"
    if old_orch.is_file():
        try:
            _load_json_object_strict(old_orch, "legacy orchestrator config")
            orch_action = (
                "already merged into unified config.json"
                if "orchestrator" in existing_cfg_data
                else "merge into unified config.json (orchestrator section), keep source"
            )
        except MigrateError as exc:
            orch_blocked = str(exc)
            orch_action = "blocked"
    items.append(
        AssetItem(
            category="config:orchestrator",
            path=old_orch,
            exists=old_orch.is_file(),
            is_symlink=old_orch.is_symlink(),
            link_target=_link_target(old_orch),
            action=orch_action,
            blocked=orch_blocked,
        )
    )

    old_cs = _legacy_case_store_config_path(cfg_home)
    cs_blocked = None
    cs_action = "skip (not present)"
    if old_cs.is_file():
        try:
            _load_json_object_strict(old_cs, "legacy case_store config")
            cs_action = (
                "already merged into unified config.json"
                if "case_store" in existing_cfg_data
                else "merge into unified config.json (case_store section), keep source"
            )
        except MigrateError as exc:
            cs_blocked = str(exc)
            cs_action = "blocked"
    items.append(
        AssetItem(
            category="config:case_store",
            path=old_cs,
            exists=old_cs.is_file(),
            is_symlink=old_cs.is_symlink(),
            link_target=_link_target(old_cs),
            action=cs_action,
            blocked=cs_blocked,
        )
    )

    old_idx = _legacy_index_path(state_home)
    new_idx = paths.default_index_path()
    idx_action = "skip (not present)"
    if old_idx.is_file():
        idx_action = (
            "already migrated (new index exists)"
            if new_idx.exists()
            else "copy to new index path (if absent), keep source"
        )
    items.append(
        AssetItem(
            category="index",
            path=old_idx,
            exists=old_idx.is_file(),
            is_symlink=old_idx.is_symlink(),
            link_target=_link_target(old_idx),
            action=idx_action,
        )
    )

    old_cases = _legacy_cases_dir()
    items.append(
        AssetItem(
            category="cases",
            path=old_cases,
            exists=old_cases.is_dir(),
            is_symlink=old_cases.is_symlink(),
            link_target=_link_target(old_cases),
            action="copy missing files to new cases dir, keep source"
            if old_cases.is_dir()
            else "skip (not present)",
        )
    )

    gitignore = _read_global_gitignore()
    if gitignore is not None and (gitignore.is_file() or gitignore.is_symlink()):
        gi_blocked = None
        gi_action = "skip (not configured)"
        try:
            gi_target = install.resolve_target_follow_symlink(gitignore)
            if gi_target.is_file():
                content = gi_target.read_text(encoding="utf-8")
                has_marker = any(line.strip() == GITIGNORE_MARKER for line in content.splitlines())
                if has_marker:
                    gi_action = "already contains .hm-runs/"
                else:
                    install.check_parent_creatable(gi_target)
                    gi_action = "backup and append .hm-runs/"
        except (OSError, UnicodeDecodeError, install.OpsError) as exc:
            gi_blocked = f"global gitignore unusable ({gitignore}): {exc}"
            gi_action = "blocked"
        items.append(
            AssetItem(
                category="gitignore",
                path=gitignore,
                exists=True,
                is_symlink=gitignore.is_symlink(),
                link_target=_link_target(gitignore),
                action=gi_action,
                blocked=gi_blocked,
            )
        )
    else:
        items.append(
            AssetItem(
                category="gitignore",
                path=gitignore or Path("(unset core.excludesfile)"),
                exists=False,
                is_symlink=False,
                link_target=None,
                action="skip (not configured)",
            )
        )

    # Preflight new install targets so conflicts abort before touching legacy setup.
    try:
        install.preflight_install(None)
    except install.OpsError as exc:
        items.append(
            AssetItem(
                category="install:preflight",
                path=paths.REPO_ROOT,
                exists=True,
                is_symlink=False,
                link_target=None,
                action="blocked",
                blocked=str(exc),
            )
        )

    return items


def _create_backup_dir() -> tuple[str, Path]:
    root = backups_root()
    root.mkdir(parents=True, exist_ok=True)
    base_id = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    backup_id = base_id
    bdir = root / backup_id
    idx = 1
    while bdir.exists():
        backup_id = f"{base_id}-{idx}"
        bdir = root / backup_id
        idx += 1
    bdir.mkdir(parents=True, exist_ok=False)
    return backup_id, bdir


def _backup_file(src: Path, bdir: Path, name: str) -> str:
    dst = bdir / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return name


def _persist_manifest(bdir: Path, manifest: dict[str, Any]) -> None:
    install.write_json_atomic(bdir / MANIFEST_NAME, manifest, default_mode=0o644, follow_symlink=False)


def _list_missing_case_files(src: Path, dst: Path) -> list[Path]:
    missing: list[Path] = []
    for item in src.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(src)
        if not (dst / rel).exists():
            missing.append(rel)
    return missing


def _has_pending_changes(plan: list[AssetItem]) -> bool:
    for item in plan:
        if item.blocked:
            continue
        if item.category in ("cli", "agy-hook", "hooks.json", "pi-extension", "mod", "skill:hc-subagent"):
            if not item.action.startswith("skip"):
                return True
        elif item.category == "skill:task-retro":
            if item.action.startswith("relink"):
                return True
        elif item.category in ("config:orchestrator", "config:case_store"):
            if item.action.startswith("merge"):
                return True
        elif item.category == "index":
            if item.action.startswith("copy"):
                return True
        elif item.category == "cases" and item.exists:
            if _list_missing_case_files(item.path, paths.default_cases_state_dir()):
                return True
        elif item.category == "gitignore":
            if item.action.startswith("backup"):
                return True
    return False


def _emit_doctor(out: Callable[[str], None]) -> int:
    buf = io.StringIO()
    rc = doctor.run_doctor(stream=buf)
    for line in buf.getvalue().splitlines():
        out(line)
    return rc


def run_migrate(
    *,
    from_hc: bool = False,
    dry_run: bool = False,
    rollback_id: str | None = None,
    out: Callable[[str], None] = print,
) -> int:
    if rollback_id is not None:
        return run_rollback(rollback_id, dry_run=dry_run, out=out)

    if not from_hc:
        raise MigrateError("specify --from-hc or --rollback <backup-id>")

    plan = plan_migration()
    out("[migrate:inventory]")
    for item in plan:
        state = "present" if item.exists else "absent"
        extra = f" -> {item.link_target}" if item.link_target else ""
        out(f"  - {item.category}: {item.path}{extra} [{state}] => {item.action}")
        if item.blocked:
            out(f"    BLOCKED: {item.blocked}")

    blocked = [i for i in plan if i.blocked]
    if dry_run:
        out("[dry-run] Complete. No files were modified.")
        return 1 if blocked else 0

    if blocked:
        raise MigrateError(
            "migration aborted due to conflict(s): " + "; ".join(i.blocked or "" for i in blocked)
        )

    if not _has_pending_changes(plan):
        out("[migrate:backup] No pending legacy changes; skipping backup creation.")
        out("[migrate:install]")
        install.run_install(components=None, dry_run=False, out=out)
        out("[migrate:doctor]")
        return _emit_doctor(out)

    backup_id, bdir = _create_backup_dir()
    out(f"[migrate:backup] backup-id={backup_id} dir={bdir}")
    manifest: dict[str, Any] = {
        "backup_id": backup_id,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files_backed_up": [],
        "symlinks_removed": [],
        "config_backup": None,
        "config_created_new": False,
        "config_path": str(paths.default_config_path()),
        "index_created_new": False,
        "index_path": str(paths.default_index_path()),
        "cases_files_copied": [],
        "cases_dir": str(paths.default_cases_state_dir()),
        "gitignore_backup": None,
    }
    # Persist initial manifest BEFORE any mutating step so partial failures remain recoverable.
    _persist_manifest(bdir, manifest)

    try:
        # 1. Merge configs without deleting source files.
        cfg_home = paths.xdg_config_home()
        old_orch = _legacy_orchestrator_config_path(cfg_home)
        old_cs = _legacy_case_store_config_path(cfg_home)
        new_cfg_path = paths.default_config_path()

        if old_orch.is_file() or old_cs.is_file():
            cfg_target = install.resolve_target_follow_symlink(new_cfg_path)
            existed = cfg_target.is_file()
            existing_data: dict[str, Any] = {}
            if existed:
                existing_data = _load_json_object_strict(cfg_target, "unified config.json")
                rel_name = _backup_file(cfg_target, bdir, "files/config.json")
                manifest["config_backup"] = rel_name
                manifest["config_path"] = str(cfg_target)
                _persist_manifest(bdir, manifest)

            merged = dict(existing_data)
            changed = False
            if old_orch.is_file() and "orchestrator" not in merged:
                merged["orchestrator"] = _load_json_object_strict(
                    old_orch, "legacy orchestrator config"
                )
                changed = True
                _backup_file(old_orch, bdir, "sources/hc-subagent-config.json")

            if old_cs.is_file() and "case_store" not in merged:
                cs_data = _load_json_object_strict(old_cs, "legacy case_store config")
                merged["case_store"] = cs_data
                changed = True
                _backup_file(old_cs, bdir, "sources/hc-case-store-config.json")
                old_state_dir = cs_data.get("state_dir")
                if isinstance(old_state_dir, str) and "hc-cases" in old_state_dir:
                    out(
                        f"note: case_store.state_dir still references '{old_state_dir}'; "
                        f"consider updating it to '{paths.default_cases_state_dir()}'"
                    )

            if changed:
                if not existed:
                    manifest["config_created_new"] = True
                    manifest["config_path"] = str(cfg_target)
                    _persist_manifest(bdir, manifest)
                install.write_json_atomic(cfg_target, merged, default_mode=0o644, follow_symlink=False)
                out(f"Migrated config -> {cfg_target}")

        # 2. Copy legacy index & cases without deleting source.
        state_home = paths.xdg_state_home()
        old_idx = _legacy_index_path(state_home)
        new_idx = paths.default_index_path()
        if old_idx.is_file() and not new_idx.exists():
            new_idx.parent.mkdir(parents=True, exist_ok=True)
            manifest["index_created_new"] = True
            manifest["index_path"] = str(new_idx)
            _persist_manifest(bdir, manifest)
            shutil.copy2(old_idx, new_idx)
            _backup_file(old_idx, bdir, "sources/index.json")
            out(f"Copied index -> {new_idx} (source preserved)")

        old_cases = _legacy_cases_dir()
        new_cases = paths.default_cases_state_dir()
        if old_cases.is_dir():
            missing_rel = _list_missing_case_files(old_cases, new_cases)
            if missing_rel:
                new_cases.mkdir(parents=True, exist_ok=True)
                for rel in missing_rel:
                    src_f = old_cases / rel
                    dst_f = new_cases / rel
                    dst_f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_f, dst_f)
                    manifest["cases_files_copied"].append(str(rel))
                _persist_manifest(bdir, manifest)
                out(f"Copied {len(missing_rel)} case file(s) -> {new_cases} (source preserved)")

        # 3. Clean legacy install points in safe order: hooks.json group BEFORE agy hook script.
        hooks_cfg = install.hooks_config_path()
        if hooks_cfg.exists() or hooks_cfg.is_symlink():
            write_path, exists, data = install.load_hooks_json(hooks_cfg)
            if exists and LEGACY_HOOKS_GROUP in data:
                rel_name = _backup_file(write_path, bdir, "files/hooks.json")
                manifest["files_backed_up"].append(
                    {
                        "original": str(write_path),
                        "backup": rel_name,
                        "mode": write_path.stat().st_mode & 0o777,
                    }
                )
                _persist_manifest(bdir, manifest)
                del data[LEGACY_HOOKS_GROUP]
                install.write_hooks_json_atomic(write_path, exists, data, backup=False, out=out)
                out(f"Removed legacy '{LEGACY_HOOKS_GROUP}' group from {hooks_cfg}")

        for src_file, backup_name in (
            (install.hooks_dir() / LEGACY_AGY_HOOK_NAME, f"files/{LEGACY_AGY_HOOK_NAME}"),
            (install.pi_ext_dir() / LEGACY_PI_EXT_NAME, f"files/{LEGACY_PI_EXT_NAME}"),
        ):
            if src_file.exists() or src_file.is_symlink():
                if src_file.is_file() and not src_file.is_symlink():
                    rel_name = _backup_file(src_file, bdir, backup_name)
                    manifest["files_backed_up"].append(
                        {
                            "original": str(src_file),
                            "backup": rel_name,
                            "mode": src_file.stat().st_mode & 0o777,
                        }
                    )
                    _persist_manifest(bdir, manifest)
                elif src_file.is_symlink():
                    manifest["symlinks_removed"].append(
                        {"path": str(src_file), "target": _link_target(src_file)}
                    )
                    _persist_manifest(bdir, manifest)
                src_file.unlink()
                out(f"Removed legacy file {src_file}")

        for sym_path in (
            install.bin_dir() / LEGACY_CLI_NAME,
            install.mods_dir() / LEGACY_MOD_NAME,
            install.skills_dir() / LEGACY_SKILL_NAME,
        ):
            if sym_path.is_symlink():
                manifest["symlinks_removed"].append(
                    {"path": str(sym_path), "target": _link_target(sym_path)}
                )
                _persist_manifest(bdir, manifest)
                sym_path.unlink()
                out(f"Removed legacy symlink {sym_path}")

        # Record task-retro symlink target if it currently points elsewhere.
        task_retro_dst = install.skills_dir() / "task-retro"
        task_retro_src = install.skill_source_path("task-retro").resolve()
        if task_retro_dst.is_symlink():
            try:
                cur_res = task_retro_dst.resolve(strict=False)
            except (OSError, RuntimeError):
                cur_res = None
            if cur_res != task_retro_src:
                manifest["symlinks_removed"].append(
                    {"path": str(task_retro_dst), "target": _link_target(task_retro_dst)}
                )
                _persist_manifest(bdir, manifest)

        # 4. Global gitignore update (atomic, following symlink).
        gitignore = _read_global_gitignore()
        if gitignore is not None and (gitignore.is_file() or gitignore.is_symlink()):
            gi_target = install.resolve_target_follow_symlink(gitignore)
            if gi_target.is_file():
                content = gi_target.read_text(encoding="utf-8")
                if not any(line.strip() == GITIGNORE_MARKER for line in content.splitlines()):
                    rel_name = _backup_file(gi_target, bdir, "files/global.gitignore")
                    manifest["gitignore_backup"] = {
                        "original": str(gi_target),
                        "backup": rel_name,
                        "mode": gi_target.stat().st_mode & 0o777,
                    }
                    _persist_manifest(bdir, manifest)
                    suffix = "" if content.endswith("\n") or not content else "\n"
                    install.write_bytes_atomic(
                        gi_target,
                        f"{content}{suffix}{GITIGNORE_MARKER}\n".encode("utf-8"),
                        follow_symlink=False,
                    )
                    out(f"Appended {GITIGNORE_MARKER} to {gi_target}")

        out("[migrate:install]")
        install.run_install(components=None, dry_run=False, out=out)

        out("[migrate:doctor]")
        doc_rc = _emit_doctor(out)
        out(f"\nMigration finished. backup-id={backup_id}")
        return doc_rc
    except Exception as exc:
        raise MigrateError(
            f"migration failed after creating backup-id={backup_id}: {exc} "
            f"(run `hm migrate --rollback {backup_id}` to restore)"
        ) from exc


def run_rollback(
    backup_id: str,
    *,
    dry_run: bool = False,
    out: Callable[[str], None] = print,
) -> int:
    bdir = _validate_backup_dir(backup_id)
    manifest_path = bdir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise MigrateError(f"backup not found: {backup_id} ({manifest_path})")

    manifest = _load_json_object_strict(manifest_path, "backup manifest")

    out(f"[rollback:uninstall] backup-id={backup_id}")
    for comp in install.COMPONENTS:
        try:
            install.run_uninstall([comp], dry_run=dry_run, out=out)
        except install.OpsError as exc:
            out(f"warning: uninstall step '{comp}' reported: {exc}")

    out("[rollback:restore]")
    for entry in manifest.get("files_backed_up", []):
        if not isinstance(entry, dict) or "original" not in entry or "backup" not in entry:
            continue
        orig = Path(entry["original"])
        bak = _safe_backup_file(bdir, entry["backup"])
        if bak.is_file():
            if dry_run:
                out(f"[dry-run] restore {orig} from {bak}")
            else:
                mode = entry.get("mode") if isinstance(entry.get("mode"), int) else None
                install.write_bytes_atomic(orig, bak.read_bytes(), mode=mode, follow_symlink=False)
                out(f"Restored {orig}")

    for sym in manifest.get("symlinks_removed", []):
        if not isinstance(sym, dict):
            continue
        path = Path(sym["path"])
        target = sym.get("target")
        if not target:
            continue
        if dry_run:
            out(f"[dry-run] restore symlink {path} -> {target}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            path.unlink()
        if not path.exists():
            path.symlink_to(target)
            out(f"Restored symlink {path} -> {target}")

    cfg_path = Path(manifest.get("config_path", str(paths.default_config_path())))
    cfg_bak = manifest.get("config_backup")
    if cfg_bak:
        bak_file = _safe_backup_file(bdir, cfg_bak)
        if bak_file.is_file():
            if dry_run:
                out(f"[dry-run] restore config {cfg_path}")
            else:
                install.write_bytes_atomic(cfg_path, bak_file.read_bytes(), follow_symlink=False)
                out(f"Restored config {cfg_path}")
    elif manifest.get("config_created_new") and cfg_path.is_file():
        if dry_run:
            out(f"[dry-run] remove migrated config {cfg_path}")
        else:
            cfg_path.unlink()
            out(f"Removed migrated config {cfg_path}")

    idx_path = Path(manifest.get("index_path", str(paths.default_index_path())))
    if manifest.get("index_created_new") and idx_path.is_file():
        if dry_run:
            out(f"[dry-run] remove migrated index {idx_path}")
        else:
            idx_path.unlink()
            out(f"Removed migrated index {idx_path}")

    cases_dir = Path(manifest.get("cases_dir", str(paths.default_cases_state_dir())))
    for rel_str in manifest.get("cases_files_copied", []):
        if not isinstance(rel_str, str) or not rel_str or Path(rel_str).is_absolute():
            continue
        try:
            cases_root = cases_dir.resolve()
            target = (cases_root / rel_str).resolve()
            target.relative_to(cases_root)
        except (OSError, ValueError):
            continue
        if target.is_file():
            if dry_run:
                out(f"[dry-run] remove migrated case file {target}")
            else:
                target.unlink()
                out(f"Removed migrated case file {target}")

    gi = manifest.get("gitignore_backup")
    if isinstance(gi, dict) and "original" in gi and "backup" in gi:
        orig = Path(gi["original"])
        bak = _safe_backup_file(bdir, gi["backup"])
        if bak.is_file():
            if dry_run:
                out(f"[dry-run] restore gitignore {orig}")
            else:
                mode = gi.get("mode") if isinstance(gi.get("mode"), int) else None
                install.write_bytes_atomic(orig, bak.read_bytes(), mode=mode, follow_symlink=False)
                out(f"Restored gitignore {orig}")

    if dry_run:
        out(f"[dry-run] Rollback preview complete for backup-id={backup_id}. No files were modified.")
    else:
        out(f"Rollback complete for backup-id={backup_id}")
    return 0


def migrate_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hm migrate",
        description="Migrate or roll back legacy hc-* installations and data.",
    )
    parser.add_argument(
        "--from-hc",
        action="store_true",
        help="Inventory and migrate legacy hc-* assets to HitchMesh",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read-only preview without modifying files",
    )
    parser.add_argument(
        "--rollback",
        dest="rollback_id",
        default=None,
        metavar="BACKUP_ID",
        help="Roll back a previous migration using its backup-id",
    )
    args = parser.parse_args(argv)
    try:
        return run_migrate(
            from_hc=args.from_hc,
            dry_run=args.dry_run,
            rollback_id=args.rollback_id,
        )
    except (MigrateError, install.OpsError, OSError) as exc:
        print(f"hm migrate: {exc}", file=sys.stderr)
        return 1
