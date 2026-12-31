"""Task runtime directory resolution, metadata, global run index, and artifact helpers."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from . import common, ports

LauncherError = common.LauncherError


@contextlib.contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
    """Acquire an advisory exclusive flock around read-modify-write state updates."""
    if fcntl is None:
        yield
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def get_tmp_runs_root() -> Path:
    """Resolve the non-Git temp runs container: HM_TMP_ROOT > ${XDG_RUNTIME_DIR}/hm-runs > /tmp/hm-runs."""
    return common.get_tmp_runs_root()


TMP_RUNS_ROOT = get_tmp_runs_root()


def _iter_tmp_runs_roots() -> List[Path]:
    """Return deduplicated candidate temp runs roots for lookup and protection."""
    candidates = [
        get_tmp_runs_root(),
        Path("/tmp") / common.TMP_RUNS_DIRNAME,
        common.system_tmp_dir() / common.TMP_RUNS_DIRNAME,
    ]
    roots: List[Path] = []
    seen: set[str] = set()
    for cand in candidates:
        key = str(cand.resolve())
        if key not in seen:
            seen.add(key)
            roots.append(cand)
    return roots


def detect_git_main_root(workdir: Path) -> Optional[Path]:
    """Return the main Git repository root (shared across all worktrees), or None."""
    if not workdir.exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(workdir), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None

    raw = proc.stdout.strip()
    if not raw:
        return None
    common_dir = Path(raw)
    if not common_dir.is_absolute():
        common_dir = (workdir / common_dir).resolve()
    else:
        common_dir = common_dir.resolve()

    if common_dir.name == ".git" and common_dir.parent.is_dir():
        return common_dir.parent

    # Fallback for non-standard git dir layouts (excluding bare repos)
    try:
        top = subprocess.run(
            ["git", "-C", str(workdir), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip()).resolve()
    return None


def resolve_task_dir(
    task_id: str,
    workdir: Optional[str] = None,
    explicit_run_dir: Optional[str] = None,
) -> Tuple[Path, str, Optional[Path]]:
    """Resolve the runtime directory for a task.

    Priority:
      1. --run-dir or $HM_RUN_DIR (exact directory)
      2. $HM_RUNS_ROOT/<task-id>
      3. <git-main-repo-root>/.hm-runs/<task-id> (shared across worktrees)
      4. $HM_TMP_ROOT/<task-id> or ${XDG_RUNTIME_DIR:-/tmp}/hm-runs/<task-id> (non-Git fallback)

    Returns (run_dir, scope, repo_root).
    """
    common.validate_task_id(task_id)
    wd = Path(workdir or ".").expanduser().resolve()
    repo_root = detect_git_main_root(wd)

    run_dir_override = explicit_run_dir or common.get_env("HM_RUN_DIR")
    if run_dir_override:
        return Path(run_dir_override).expanduser().resolve(), "custom", repo_root

    runs_root_override = common.get_env("HM_RUNS_ROOT")
    if runs_root_override:
        return (
            Path(runs_root_override).expanduser().resolve() / task_id,
            "custom",
            repo_root,
        )

    if repo_root is not None:
        return repo_root / common.PROJECT_RUNS_DIRNAME / task_id, "project", repo_root
    return get_tmp_runs_root() / task_id, "tmp", None


def resolve_existing_task_dir(
    task_id: str,
    workdir: Optional[str] = None,
    explicit_run_dir: Optional[str] = None,
) -> Tuple[Path, str, Optional[Path]]:
    """Resolve an existing task runtime dir across canonical project and temp roots."""
    run_dir, scope, repo_root = resolve_task_dir(
        task_id, workdir=workdir, explicit_run_dir=explicit_run_dir
    )
    if (
        explicit_run_dir
        or common.get_env("HM_RUN_DIR")
        or common.get_env("HM_RUNS_ROOT")
    ):
        return run_dir, scope, repo_root
    if run_dir.is_dir():
        return run_dir, scope, repo_root

    for tmp_root in _iter_tmp_runs_roots():
        tmp_cand = tmp_root / task_id
        if tmp_cand != run_dir and tmp_cand.is_dir():
            return tmp_cand, "tmp", repo_root

    return run_dir, scope, repo_root


def _is_under_managed_runs_container(resolved: Path) -> bool:
    """Return True if resolved is a direct child of a canonical `.hm-runs/` or `hm-runs/` container."""
    parent = resolved.parent
    if parent.name in (common.PROJECT_RUNS_DIRNAME, common.TMP_RUNS_DIRNAME):
        return True
    for root in _iter_tmp_runs_roots():
        if parent == root.resolve():
            return True
    return False


def assert_safe_rmtree_target(target: Path) -> None:
    """Prevent accidental deletion of root, home, temp dirs, git repos, or non-HitchMesh custom dirs."""
    resolved = target.resolve()
    forbidden = {
        Path("/").resolve(),
        Path.home().resolve(),
        Path("/tmp").resolve(),
        common.system_tmp_dir().resolve(),
    }
    for root in _iter_tmp_runs_roots():
        forbidden.add(root.resolve())
    protected_names = {common.PROJECT_RUNS_DIRNAME, common.TMP_RUNS_DIRNAME}
    if resolved in forbidden or resolved.name in protected_names:
        raise LauncherError(
            f"Refusing to remove protected directory: {resolved}", exit_code=2
        )
    if (resolved / ".git").exists():
        raise LauncherError(
            f"Refusing to remove directory containing .git: {resolved}", exit_code=2
        )
    if resolved.is_dir() and not _is_under_managed_runs_container(resolved):
        has_marker = (resolved / common.META_FILENAME).is_file() or (
            resolved / "task.md"
        ).is_file()
        if not has_marker:
            raise LauncherError(
                f"Refusing to remove custom directory without HitchMesh markers (meta.json / task.md): {resolved}",
                exit_code=2,
            )


def read_task_meta(run_dir: Path) -> Dict[str, Any]:
    meta_path = run_dir / common.META_FILENAME
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def update_task_meta_spawn(
    run_dir: Path,
    terminal_id: str,
    name: str,
    role: str,
    cli: Optional[str],
    model: Optional[str],
    read_only: bool,
    cwd: str,
    space_id: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> None:
    """Backfill spawned terminal metadata and updated_at into <run_dir>/meta.json."""
    meta_file = run_dir / common.META_FILENAME
    if not meta_file.is_file():
        return

    lock_file = run_dir / f".{common.META_FILENAME}.lock"
    try:
        with _file_lock(lock_file):
            meta = read_task_meta(run_dir)
            if not meta:
                return

            now_iso = updated_at or common._utc_now_iso()
            terminals = meta.get("terminals")
            if not isinstance(terminals, list):
                terminals = []

            record: Dict[str, Any] = {
                "terminal_id": terminal_id,
                "name": name,
                "role": role,
                "cli": cli,
                "model": model,
                "read_only": bool(read_only),
                "cwd": cwd,
                "spawned_at": now_iso,
            }
            if space_id:
                record["space_id"] = space_id

            replaced = False
            for idx, existing in enumerate(terminals):
                if (
                    isinstance(existing, dict)
                    and existing.get("terminal_id") == terminal_id
                ):
                    terminals[idx] = {**existing, **record}
                    replaced = True
                    break
            if not replaced:
                terminals.append(record)

            meta["terminals"] = terminals
            meta["updated_at"] = now_iso
            common._atomic_write_text(
                meta_file, json.dumps(meta, ensure_ascii=False, indent=2)
            )
    except OSError as exc:
        common.eprint(f"warning: failed to update {meta_file}: {exc}")


def build_task_md(
    task_id: str,
    goal: str,
    scopes: List[str],
    verifies: List[str],
    workdir: str,
    run_dir: str,
    max_rounds: int,
    parent_id: str,
    created_at: str,
) -> str:
    scope_lines = (
        "\n".join(f"- {s}" for s in scopes)
        if scopes
        else "- <填写允许修改的文件/目录范围及明确排除项>"
    )
    verify_lines = (
        "\n".join(f"- `{v}`" for v in verifies)
        if verifies
        else "- `<填写必须实际跑通的验证命令>`"
    )
    return (
        f"# Task: {task_id}\n\n"
        f"- task_id: `{task_id}`\n"
        f"- parent_id: `{parent_id}`\n"
        f"- workdir: `{workdir}`\n"
        f"- runtime_dir: `{run_dir}`\n"
        f"- max_rounds: `{max_rounds}`\n"
        f"- created_at: `{created_at}`\n\n"
        f"## 1. 任务目标\n\n"
        f"{goal}\n\n"
        f"## 2. 允许修改范围与排除项\n\n"
        f"{scope_lines}\n\n"
        f"## 3. 验收命令\n\n"
        f"{verify_lines}\n\n"
        f"## 4. 硬性约束与交接协议\n\n"
        f"- 严禁执行 `git commit`、`git push`、`git worktree add` 或任何分支写操作。\n"
        f"- 严禁 L2（`dev` / `review`）拉起嵌套子代理。\n"
        f"- 严禁 `coord` 使用 `hm term keys` 替 L2 批准写文件或越权命令弹窗。\n"
        f"- 严格串行：`dev` 停稳后才允许唤醒 `review` 共享同一工作区。\n"
        f"- 运行产物统一写入 `{run_dir}/`：`dev-r<N>.md`、`review-r<N>.md`、`final.md`（其中 `final.md` 需包含 `status` 与 `retro_recommended` 字段）。\n"
        f"- ADR-004 单通道等待：L2 完成并落盘报告（或只读 `review` 在终端输出完整报告）后直接结束本轮对话进入 `idle` 待命，不要调用 `hm term send` 回执；父侧统一使用 `hm wait` 完成停稳等待、元信息/原生字段校验与只读 `review` 终端采集（`--read-lines 700`）。\n"
    )


def _is_internal_pointer_file(name: str) -> bool:
    return (
        name == ".review-target"
        or name.startswith(".review-target.")
        or name == f".{common.META_FILENAME}.lock"
    )


def validate_review_target_name(name: str) -> bool:
    """Validate that a review target pointer is a safe direct filename inside run_dir."""
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or "\x00" in name:
        return False
    return os.path.basename(name) == name


def write_review_target_pointer(
    run_dir: Path,
    terminal_id: str,
    target_name: str,
) -> Optional[Path]:
    """Best-effort atomic write of `<run_dir>/.review-target.<safe_terminal_id>`."""
    tid = terminal_id.strip()
    if not tid or not run_dir.is_dir() or not validate_review_target_name(target_name):
        return None
    safe_tid = re.sub(r"[^A-Za-z0-9._-]", "_", tid)
    pointer_path = run_dir / f".review-target.{safe_tid}"
    try:
        common._atomic_write_text(pointer_path, target_name)
    except OSError:
        return None
    return pointer_path


def clear_review_target_pointer(
    run_dir: Path,
    terminal_id: str,
    expected_target: str,
) -> bool:
    """Best-effort removal of `<run_dir>/.review-target.<safe_tid>` if it still points to expected_target."""
    tid = terminal_id.strip()
    if not tid or not run_dir.is_dir():
        return False
    safe_tid = re.sub(r"[^A-Za-z0-9._-]", "_", tid)
    pointer_path = run_dir / f".review-target.{safe_tid}"
    try:
        if pointer_path.is_symlink() or not pointer_path.is_file():
            return False
        current = pointer_path.read_text(encoding="utf-8").strip()
        if current != expected_target:
            return False
        pointer_path.unlink()
        return True
    except OSError:
        return False


def list_task_artifacts(run_dir: Path) -> List[str]:
    if not run_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in run_dir.iterdir()
        if p.is_file() and not _is_internal_pointer_file(p.name)
    )


def check_artifact_warnings(artifacts: List[str]) -> List[str]:
    """Check deterministic handoff invariants (e.g. dev-rN/review-rN paired with prompt-rN)."""
    artifact_set = set(artifacts)
    warnings: List[str] = []
    for name in artifacts:
        m = common.ROUND_ARTIFACT_RE.match(name)
        if not m:
            continue
        role, round_num = m.group(1), m.group(2)
        expected_prompt = f"{role}-prompt-r{round_num}.md"
        if expected_prompt not in artifact_set:
            warnings.append(f"missing {expected_prompt} for {name}")
    return warnings


# ---------------------------------------------------------------------------
# Global run index persistence (~/.local/state/hitchmesh/index.json)
# ---------------------------------------------------------------------------


def get_index_path() -> Path:
    """Resolve global index.json path, honoring HM_INDEX_PATH override."""
    override = common.get_env("HM_INDEX_PATH")
    if override and override.strip():
        return Path(override.strip()).expanduser()
    return common.default_index_path()


def _load_index_runs(index_path: Path) -> Optional[List[Dict[str, Any]]]:
    """Read existing runs list from index.json. Returns None on parse/format error."""
    if not index_path.exists():
        return []
    try:
        raw = index_path.read_text(encoding="utf-8")
        if not raw.strip():
            return []
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        common.eprint(
            f"warning: failed to read {index_path}: {exc}; skipping index update"
        )
        return None
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        common.eprint(
            f"warning: invalid schema in {index_path} (expected object with 'runs' array); skipping index update"
        )
        return None
    return [r for r in data["runs"] if isinstance(r, dict)]


def _save_index_runs(index_path: Path, runs: List[Dict[str, Any]]) -> None:
    """Atomically write runs list to index.json."""
    payload = json.dumps({"runs": runs}, ensure_ascii=False, indent=2)
    try:
        common._atomic_write_text(index_path, payload)
    except OSError as exc:
        common.eprint(f"warning: failed to write {index_path}: {exc}")


def _norm_index_path(raw: Optional[str]) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    return os.path.realpath(os.path.expanduser(text)).rstrip("/")


def _index_entry_matches(
    entry: Dict[str, Any],
    task_id: str,
    run_dir: Optional[str],
) -> bool:
    norm_target = _norm_index_path(run_dir)
    norm_entry = _norm_index_path(entry.get("run_dir"))
    if norm_target and norm_entry:
        if norm_entry == norm_target:
            return True
    if entry.get("task_id") == task_id:
        if not norm_target or not norm_entry:
            return True
    return False


def upsert_run_index(
    task_id: str,
    run_dir: Optional[str],
    repo: Optional[str] = None,
    root_terminal: Optional[str] = None,
    status: Optional[str] = None,
    created_at: Optional[str] = None,
    updated_at: Optional[str] = None,
    space_id: Optional[str] = None,
) -> None:
    """Best-effort atomic upsert of a task entry in ~/.local/state/hitchmesh/index.json."""
    index_path = get_index_path()
    lock_path = index_path.parent / f".{index_path.name}.lock"
    try:
        with _file_lock(lock_path):
            runs = _load_index_runs(index_path)
            if runs is None:
                return

            now_iso = updated_at or common._utc_now_iso()
            norm_run_dir = str(run_dir).rstrip("/") if run_dir else ""
            norm_repo = str(repo).rstrip("/") if repo else ""
            clean_root = (
                root_terminal
                if root_terminal and root_terminal != "<L0_TERMINAL_ID>"
                else None
            )

            matched: Optional[Dict[str, Any]] = None
            for item in runs:
                if _index_entry_matches(item, task_id, norm_run_dir or None):
                    matched = item
                    break

            if matched is None:
                matched = {
                    "task_id": task_id,
                    "repo": norm_repo,
                    "run_dir": norm_run_dir,
                    "root_terminal": clean_root,
                    "status": status or "running",
                    "created_at": created_at or now_iso,
                    "updated_at": now_iso,
                }
                if space_id:
                    matched["space_id"] = space_id
                runs.append(matched)
            else:
                if norm_repo:
                    matched["repo"] = norm_repo
                if norm_run_dir:
                    matched["run_dir"] = norm_run_dir
                if clean_root:
                    matched["root_terminal"] = clean_root
                if status:
                    matched["status"] = status
                if created_at and not matched.get("created_at"):
                    matched["created_at"] = created_at
                if space_id:
                    matched["space_id"] = space_id
                matched["updated_at"] = now_iso

            _save_index_runs(index_path, runs)
    except OSError as exc:
        common.eprint(f"warning: failed to lock {index_path}: {exc}")


def mark_run_index_status(
    task_id: str,
    run_dir: Optional[str] = None,
    status: str = "cleaned",
    remove: bool = False,
) -> None:
    """Update status of matching task entries in index.json (or remove them)."""
    index_path = get_index_path()
    if not index_path.exists():
        return
    lock_path = index_path.parent / f".{index_path.name}.lock"
    try:
        with _file_lock(lock_path):
            runs = _load_index_runs(index_path)
            if runs is None:
                return

            now_iso = common._utc_now_iso()
            norm_run_dir = str(run_dir).rstrip("/") if run_dir else None
            changed = False
            next_runs: List[Dict[str, Any]] = []
            for item in runs:
                if _index_entry_matches(item, task_id, norm_run_dir):
                    changed = True
                    if remove:
                        continue
                    item["status"] = status
                    item["updated_at"] = now_iso
                next_runs.append(item)

            if changed:
                _save_index_runs(index_path, next_runs)
    except OSError as exc:
        common.eprint(f"warning: failed to lock {index_path}: {exc}")


def collect_hitchmesh_version() -> Dict[str, Any]:
    """Best-effort git version snapshot for HitchMesh."""
    info: Dict[str, Any] = {"commit": None, "branch": None, "dirty": None}
    if not common.SKILL_REPO_ROOT.is_dir():
        return info
    try:
        head = subprocess.run(
            ["git", "-C", str(common.SKILL_REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if head.returncode == 0 and head.stdout.strip():
            info["commit"] = head.stdout.strip()
        branch = subprocess.run(
            [
                "git",
                "-C",
                str(common.SKILL_REPO_ROOT),
                "rev-parse",
                "--abbrev-ref",
                "HEAD",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if branch.returncode == 0 and branch.stdout.strip():
            info["branch"] = branch.stdout.strip()
        status = subprocess.run(
            [
                "git",
                "-C",
                str(common.SKILL_REPO_ROOT),
                "status",
                "--porcelain",
                "--",
                "hitchmesh",
                "skills/hitchmesh",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if status.returncode == 0:
            info["dirty"] = bool(status.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return info
    return info


def scan_run_entries(
    workdir: str,
    scope: str,
    runs_root: Optional[str],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Dict[str, int]]], Optional[str]]:
    """Scan managed run directories and join with live/total terminal counts."""
    roots: List[Tuple[Path, str]] = []
    if runs_root:
        roots.append((Path(runs_root).expanduser().resolve(), "custom"))
    else:
        wd = Path(workdir or ".").expanduser().resolve()
        repo_root = detect_git_main_root(wd)
        if scope in ("all", "project") and repo_root is not None:
            roots.append((repo_root / common.PROJECT_RUNS_DIRNAME, "project"))
        if scope in ("all", "tmp"):
            for tmp_root in _iter_tmp_runs_roots():
                roots.append((tmp_root, "tmp"))

    try:
        hc_counts, hc_warn = ports.get_terminal_backend().list_all_hc_terminals()
    except LauncherError as exc:
        hc_counts, hc_warn = None, exc.message

    now = datetime.now(timezone.utc)
    entries: List[Dict[str, Any]] = []
    seen_paths: set[Path] = set()

    for root, root_scope in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            resolved = child.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)

            meta = read_task_meta(child)
            task_id = str(meta.get("task_id") or child.name)
            created_dt = common.parse_iso_timestamp(meta.get("created_at"))
            if created_dt is None:
                try:
                    created_dt = datetime.fromtimestamp(
                        child.stat().st_mtime, tz=timezone.utc
                    )
                except OSError:
                    created_dt = now
            age_days = max(0.0, (now - created_dt).total_seconds() / 86400.0)
            artifacts = list_task_artifacts(child)

            if hc_counts is None:
                live_count: Optional[int] = None
                total_count: Optional[int] = None
                state = "unknown"
            else:
                bucket = hc_counts.get(task_id, {"live": 0, "total": 0})
                live_count = bucket["live"]
                total_count = bucket["total"]
                state = "active" if live_count > 0 else "orphan"

            entries.append(
                {
                    "task_id": task_id,
                    "scope": str(meta.get("scope") or root_scope),
                    "state": state,
                    "live_terminals": live_count,
                    "total_terminals": total_count,
                    "artifact_count": len(artifacts),
                    "artifacts": artifacts,
                    "age_days": round(age_days, 3),
                    "age_human": common.format_age(age_days),
                    "created_at": created_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "project": str(meta.get("project") or "-"),
                    "workdir": meta.get("workdir"),
                    "path": str(child),
                }
            )

    entries.sort(
        key=lambda e: (0 if e["state"] == "active" else 1, e["age_days"], e["task_id"])
    )
    return entries, hc_counts, hc_warn
