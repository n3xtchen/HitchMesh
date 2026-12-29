#!/usr/bin/env python3
"""hc-case-store: Cross-repo registry, local spool queue, Drive (rclone) sync, and issue ledger CLI.

Bridges:
  - tools/hc-run-bundle/hc_run_bundle.py (pack full+diff bundles with hc_subagent version metadata)
  - rclone (Google Drive or any remote, plus local-directory backend for offline tests)
  - Local Markdown issue ledger (ledger.md + issues/ISS-NNN-*.md + reports/)

Zero third-party dependencies (Python 3 standard library only).
"""

from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
import zipfile

from . import bundle, herdr, paths

REPO_ROOT = paths.REPO_ROOT

DEFAULT_CONFIG_PATH = Path("~/.config/hc-case-store/config.json")
DEFAULT_STATE_DIR = Path("~/.local/share/hc-cases")
REGISTRY_FILENAME = "registry.jsonl"
SPOOL_DIRNAME = "spool"
CACHE_DIRNAME = "cache"
INDEX_FILENAME = "index.json"
SPOOL_META_FILENAME = "spool-meta.json"
LEDGER_INDEX_FILENAME = "ledger.md"
ISSUES_DIRNAME = "issues"
REPORTS_DIRNAME = "reports"

INDEX_SCHEMA_VERSION = 1
META_FILENAME = "meta.json"
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
ISSUE_ID_RE = re.compile(r"^ISS-(\d+)$")

VALID_ISSUE_STATUSES = (
    "open",
    "fixing",
    "verifying",
    "candidate-resolved",
    "regressed",
    "resolved",
    "wontfix",
)

DEFAULT_CONFIG: dict[str, Any] = {
    "rclone_bin": "rclone",
    "rclone_remote": "",
    "ledger_dir": "",
    "state_dir": str(DEFAULT_STATE_DIR),
    "default_preset": "full",
    "with_diff": True,
    "mirror_ledger": True,
    "sweep_idle_minutes": 30,
    "spool_keep_days": 14,
}


class StoreError(Exception):
    """Raised on validation or operational errors."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code


def eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def sanitize_segment(value: str, fallback: str = "item") -> str:
    cleaned = SAFE_NAME_RE.sub("_", value.strip()).strip("._-")
    return cleaned or fallback


def parse_env_bool(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return None


def load_json_file(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def get_tmp_runs_root() -> Path:
    override = os.environ.get("HC_SUBAGENT_TMP_ROOT")
    if override and override.strip():
        return Path(override.strip()).expanduser().resolve()
    return Path(tempfile.gettempdir()) / "hc-runs"


def load_config(explicit_path: str | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    env_cfg = os.environ.get("HC_CASE_STORE_CONFIG")
    cfg_path: Path | None = None
    must_exist = False
    if explicit_path:
        cfg_path = Path(explicit_path).expanduser()
        must_exist = True
    elif env_cfg and env_cfg.strip():
        cfg_path = Path(env_cfg.strip()).expanduser()
        must_exist = True
    else:
        default_path = DEFAULT_CONFIG_PATH.expanduser()
        if default_path.is_file():
            cfg_path = default_path

    if cfg_path is not None:
        if not cfg_path.is_file():
            if must_exist:
                raise StoreError(f"Config file not found: {cfg_path}", exit_code=2)
        else:
            raw = load_json_file(cfg_path)
            if not isinstance(raw, dict):
                raise StoreError(f"Invalid JSON object in config: {cfg_path}", exit_code=2)
            cfg.update(raw)

    # Environment overrides
    if os.environ.get("HC_CASES_RCLONE_BIN"):
        cfg["rclone_bin"] = os.environ["HC_CASES_RCLONE_BIN"].strip()
    if os.environ.get("HC_CASES_RCLONE_REMOTE") is not None and os.environ.get("HC_CASES_RCLONE_REMOTE", "").strip():
        cfg["rclone_remote"] = os.environ["HC_CASES_RCLONE_REMOTE"].strip()
    if os.environ.get("HC_CASES_LEDGER_DIR"):
        cfg["ledger_dir"] = os.environ["HC_CASES_LEDGER_DIR"].strip()
    if os.environ.get("HC_CASES_STATE_DIR"):
        cfg["state_dir"] = os.environ["HC_CASES_STATE_DIR"].strip()
    env_mirror = parse_env_bool("HC_CASES_MIRROR_LEDGER")
    if env_mirror is not None:
        cfg["mirror_ledger"] = env_mirror

    return cfg


def get_state_dir(cfg: dict[str, Any], override: str | None = None) -> Path:
    raw = override or str(cfg.get("state_dir") or DEFAULT_STATE_DIR)
    return Path(raw).expanduser().resolve()


def get_ledger_dir(cfg: dict[str, Any], override: str | None = None) -> Path | None:
    raw = override or str(cfg.get("ledger_dir") or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def get_rclone_remote(cfg: dict[str, Any], override: str | None = None) -> str:
    return (override if override is not None else str(cfg.get("rclone_remote") or "")).strip()


# ---------------------------------------------------------------------------
# Minimal YAML frontmatter parser / serializer (zero external dependencies)
# ---------------------------------------------------------------------------


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if val == "" or val == "null" or val == "~":
        return None
    if val == "[]":
        return []
    if val.lower() == "true":
        return True
    if val.lower() == "false":
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        inner = val[1:-1]
        if val.startswith('"'):
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    if re.fullmatch(r"-?\d+", val):
        try:
            return int(val)
        except ValueError:
            pass
    if re.fullmatch(r"-?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            pass
    return val


def _format_scalar(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    text = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse simple YAML frontmatter (scalars and single-level string lists)."""
    if not text.startswith("---\n"):
        return {}, text
    end_idx = text.find("\n---", 4)
    if end_idx == -1:
        return {}, text
    fm_block = text[4:end_idx]
    rest = text[end_idx + 4 :]
    if rest.startswith("\n"):
        rest = rest[1:]

    data: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in fm_block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - ") or line.startswith("- "):
            if current_list_key is not None:
                item = line.lstrip()[2:].strip()
                data[current_list_key].append(_parse_scalar(item))
            continue
        current_list_key = None
        if ":" not in line:
            continue
        key, raw_val = line.split(":", 1)
        key = key.strip()
        raw_val = raw_val.strip()
        if raw_val == "":
            data[key] = []
            current_list_key = key
        else:
            data[key] = _parse_scalar(raw_val)
    return data, rest


def dump_frontmatter(data: dict[str, Any]) -> str:
    lines = ["---"]
    for key, val in data.items():
        if isinstance(val, list):
            if not val:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in val:
                    lines.append(f"  - {_format_scalar(item)}")
        else:
            lines.append(f"{key}: {_format_scalar(val)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Cross-repo registry (<state_dir>/registry.jsonl)
# ---------------------------------------------------------------------------


def load_registry(state_dir: Path) -> list[dict[str, Any]]:
    path = state_dir / REGISTRY_FILENAME
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                entries.append(item)
        except json.JSONDecodeError:
            continue
    return entries


def save_registry(state_dir: Path, entries: list[dict[str, Any]]) -> None:
    path = state_dir / REGISTRY_FILENAME
    text = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)
    atomic_write_text(path, text)


def upsert_registry_entry(state_dir: Path, entry: dict[str, Any]) -> dict[str, Any]:
    entries = load_registry(state_dir)
    run_dir = str(entry.get("run_dir") or "")
    task_id = str(entry.get("task_id") or "")

    updated = False
    merged_entry = dict(entry)
    for idx, existing in enumerate(entries):
        same_dir = run_dir and str(existing.get("run_dir") or "") == run_dir
        if same_dir or (not run_dir and task_id and existing.get("task_id") == task_id):
            merged = dict(existing)
            for k, v in entry.items():
                if v is not None and v != "":
                    merged[k] = v
            merged["updated_at"] = utc_now_iso()
            entries[idx] = merged
            merged_entry = merged
            updated = True
            break

    if not updated:
        merged_entry.setdefault("registered_at", utc_now_iso())
        merged_entry.setdefault("archived_case_id", None)
        merged_entry["updated_at"] = utc_now_iso()
        entries.append(merged_entry)

    save_registry(state_dir, entries)
    return merged_entry


def mark_registry_archived(state_dir: Path, run_dir: Path | None, task_id: str, case_id: str) -> None:
    entries = load_registry(state_dir)
    target_dir = str(run_dir.resolve()) if run_dir else ""
    changed = False
    for item in entries:
        if (target_dir and str(item.get("run_dir") or "") == target_dir) or (
            not target_dir and task_id and str(item.get("task_id") or "") == task_id
        ):
            item["archived_case_id"] = case_id
            item["archived_at"] = utc_now_iso()
            item["updated_at"] = utc_now_iso()
            changed = True
    if changed:
        save_registry(state_dir, entries)


# ---------------------------------------------------------------------------
# Remote backend (rclone remote with ":" or local directory path for tests)
# ---------------------------------------------------------------------------


def is_local_remote(remote: str) -> bool:
    if not remote:
        return False
    # Windows drive letter isn't expected on macOS; rclone remotes use "name:path"
    return ":" not in remote


def remote_join(remote: str, rel_path: str) -> str:
    base = remote.rstrip("/")
    rel = rel_path.strip("/")
    if not rel:
        return base
    if base.endswith(":"):
        return f"{base}{rel}"
    return f"{base}/{rel}"


def run_rclone(cfg: dict[str, Any], args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    rclone_bin = str(cfg.get("rclone_bin") or "rclone")
    if not shutil.which(rclone_bin):
        raise StoreError(f"rclone binary not found: {rclone_bin}")
    try:
        proc = subprocess.run(
            [rclone_bin, *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise StoreError(f"failed to execute rclone: {exc}") from exc
    if check and proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise StoreError(f"rclone {' '.join(args[:2])} failed: {detail}")
    return proc


def remote_read_json(cfg: dict[str, Any], remote: str, rel_path: str) -> Any:
    if is_local_remote(remote):
        target = Path(remote).expanduser() / rel_path
        if not target.is_file():
            return None
        return load_json_file(target)

    proc = run_rclone(cfg, ["cat", remote_join(remote, rel_path)], check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def remote_write_json(cfg: dict[str, Any], remote: str, rel_path: str, payload: Any) -> None:
    if is_local_remote(remote):
        target = Path(remote).expanduser() / rel_path
        atomic_write_json(target, payload)
        return

    with tempfile.TemporaryDirectory(prefix="hc-case-json-") as tmp:
        tmp_file = Path(tmp) / Path(rel_path).name
        atomic_write_json(tmp_file, payload)
        run_rclone(cfg, ["copyto", str(tmp_file), remote_join(remote, rel_path)], check=True)


def remote_copy_dir(cfg: dict[str, Any], local_dir: Path, remote: str, rel_dir: str) -> None:
    if is_local_remote(remote):
        dest = Path(remote).expanduser() / rel_dir
        dest.mkdir(parents=True, exist_ok=True)
        for item in local_dir.iterdir():
            if item.name == SPOOL_META_FILENAME:
                continue
            target = dest / item.name
            if item.is_file():
                shutil.copy2(item, target)
            elif item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
        return

    run_rclone(
        cfg,
        [
            "copy",
            str(local_dir),
            remote_join(remote, rel_dir),
            "--exclude",
            SPOOL_META_FILENAME,
        ],
        check=True,
    )


def remote_sync_dir(cfg: dict[str, Any], local_dir: Path, remote: str, rel_dir: str) -> None:
    if is_local_remote(remote):
        dest = Path(remote).expanduser() / rel_dir
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(local_dir, dest)
        return

    run_rclone(cfg, ["sync", str(local_dir), remote_join(remote, rel_dir)], check=True)


def remote_download_file(cfg: dict[str, Any], remote: str, rel_path: str, local_dest: Path) -> bool:
    if is_local_remote(remote):
        src = Path(remote).expanduser() / rel_path
        if not src.is_file():
            return False
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, local_dest)
        return True

    local_dest.parent.mkdir(parents=True, exist_ok=True)
    proc = run_rclone(
        cfg,
        ["copyto", remote_join(remote, rel_path), str(local_dest)],
        check=False,
    )
    return proc.returncode == 0 and local_dest.is_file()


# ---------------------------------------------------------------------------
# Case summary, spool, upload, and index helpers
# ---------------------------------------------------------------------------


def build_case_id(project: str, task_id: str, ts: datetime | None = None) -> str:
    now = ts or utc_now()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    proj = sanitize_segment(project or "project", "project")
    task = sanitize_segment(task_id or "task", "task")
    return f"{stamp}__{proj}__{task}"


def build_summary_markdown(
    case_id: str,
    case_manifest: dict[str, Any],
    run_dir: Path | None,
    bundle_zip: Path,
) -> str:
    hc_ver = case_manifest.get("hc_subagent") if isinstance(case_manifest.get("hc_subagent"), dict) else {}
    summary = case_manifest.get("run_summary") if isinstance(case_manifest.get("run_summary"), dict) else {}
    lines = [
        f"# 案例摘要：{case_id}",
        "",
        f"- task_id: `{case_manifest.get('task_id') or ''}`",
        f"- created_at: `{case_manifest.get('created_at') or ''}`",
        f"- mode: `{summary.get('mode') or 'unknown'}`",
        f"- roles: `{', '.join(summary.get('roles') or []) or 'none'}`",
        f"- dev_rounds: `{summary.get('dev_rounds', 0)}` / review_rounds: `{summary.get('review_rounds', 0)}`",
        f"- hc_subagent commit: `{hc_ver.get('commit') or 'unknown'}` (dirty: `{hc_ver.get('dirty')}`)",
        "",
    ]

    def _read_from_sources(rel_name: str, run_name: str) -> str:
        if run_dir and (run_dir / run_name).is_file():
            try:
                return (run_dir / run_name).read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                pass
        try:
            with zipfile.ZipFile(bundle_zip, "r") as zf:
                if rel_name in zf.namelist():
                    return zf.read(rel_name).decode("utf-8", errors="replace").strip()
        except (OSError, zipfile.BadZipFile):
            pass
        return ""

    task_md = _read_from_sources("artifacts/task.md", "task.md")
    if task_md:
        lines.extend(["## task.md", "", task_md, ""])

    final_md = _read_from_sources("artifacts/final.md", "final.md")
    if final_md:
        lines.extend(["## final.md", "", final_md, ""])

    git_status = _read_from_sources("code/git-status.txt", "")
    if git_status:
        lines.extend(["## git status", "", "```text", git_status, "```", ""])

    return "\n".join(lines).rstrip() + "\n"


def make_index_entry(case_id: str, project: str, rel_dir: str, case_manifest: dict[str, Any]) -> dict[str, Any]:
    hc_ver = case_manifest.get("hc_subagent") if isinstance(case_manifest.get("hc_subagent"), dict) else {}
    summary = case_manifest.get("run_summary") if isinstance(case_manifest.get("run_summary"), dict) else {}
    sessions = case_manifest.get("sessions") if isinstance(case_manifest.get("sessions"), list) else []
    return {
        "case_id": case_id,
        "task_id": case_manifest.get("task_id") or "",
        "project": project,
        "created_at": case_manifest.get("created_at") or utc_now_iso(),
        "rel_dir": rel_dir,
        "preset": case_manifest.get("preset") or "full",
        "hc_subagent": {
            "commit": hc_ver.get("commit"),
            "branch": hc_ver.get("branch"),
            "dirty": hc_ver.get("dirty"),
        },
        "run_summary": summary,
        "sessions_total": len(sessions),
        "sessions_ok": sum(1 for s in sessions if isinstance(s, dict) and s.get("status") == "ok"),
    }


def update_index_file(cfg: dict[str, Any], state_dir: Path, remote: str, new_entry: dict[str, Any]) -> dict[str, Any]:
    local_cache_index = state_dir / INDEX_FILENAME
    index_data = remote_read_json(cfg, remote, INDEX_FILENAME) if remote else None
    if not isinstance(index_data, dict):
        cached = load_json_file(local_cache_index)
        index_data = cached if isinstance(cached, dict) else {"schema_version": INDEX_SCHEMA_VERSION, "cases": []}

    cases = index_data.get("cases")
    if not isinstance(cases, list):
        cases = []

    case_id = new_entry["case_id"]
    filtered = [c for c in cases if isinstance(c, dict) and c.get("case_id") != case_id]
    filtered.append(new_entry)
    filtered.sort(key=lambda c: str(c.get("created_at") or ""), reverse=True)

    index_data["schema_version"] = INDEX_SCHEMA_VERSION
    index_data["updated_at"] = utc_now_iso()
    index_data["cases"] = filtered

    atomic_write_json(local_cache_index, index_data)
    if remote:
        remote_write_json(cfg, remote, INDEX_FILENAME, index_data)
    return index_data


def upload_spool_case(cfg: dict[str, Any], state_dir: Path, remote: str, case_id: str) -> tuple[bool, str]:
    spool_dir = state_dir / SPOOL_DIRNAME / case_id
    meta_path = spool_dir / SPOOL_META_FILENAME
    if not spool_dir.is_dir() or not meta_path.is_file():
        return False, f"spool case not found: {case_id}"

    spool_meta = load_json_file(meta_path)
    if not isinstance(spool_meta, dict):
        return False, f"invalid spool meta: {meta_path}"

    if not remote:
        spool_meta["last_error"] = "rclone_remote is not configured"
        spool_meta["last_attempt_at"] = utc_now_iso()
        atomic_write_json(meta_path, spool_meta)
        return False, "rclone_remote is not configured (kept in local spool as pending)"

    rel_dir = str(spool_meta.get("rel_dir") or f"cases/{utc_now().strftime('%Y-%m')}/{case_id}")
    case_manifest = load_json_file(spool_dir / "case.json")
    if not isinstance(case_manifest, dict):
        return False, f"missing case.json in spool dir: {spool_dir}"

    try:
        remote_copy_dir(cfg, spool_dir, remote, rel_dir)
        entry = make_index_entry(
            case_id=case_id,
            project=str(spool_meta.get("project") or "project"),
            rel_dir=rel_dir,
            case_manifest=case_manifest,
        )
        update_index_file(cfg, state_dir, remote, entry)
    except StoreError as exc:
        spool_meta["status"] = "pending"
        spool_meta["last_error"] = exc.message
        spool_meta["last_attempt_at"] = utc_now_iso()
        spool_meta["attempts"] = int(spool_meta.get("attempts") or 0) + 1
        atomic_write_json(meta_path, spool_meta)
        return False, exc.message

    spool_meta["status"] = "uploaded"
    spool_meta["uploaded_at"] = utc_now_iso()
    spool_meta["last_error"] = None
    spool_meta["remote"] = remote
    spool_meta["rel_dir"] = rel_dir
    spool_meta["attempts"] = int(spool_meta.get("attempts") or 0) + 1
    atomic_write_json(meta_path, spool_meta)
    return True, f"uploaded {case_id} -> {remote_join(remote, rel_dir)}"


def pack_into_spool(
    cfg: dict[str, Any],
    state_dir: Path,
    task_id: str,
    cwd: str,
    run_dir: Path | None,
    project: str,
    preset: str,
    with_diff: bool,
    no_live_bind: bool = False,
    gemini_dir: str | None = None,
    pi_dir: str | None = None,
) -> tuple[str, Path, dict[str, Any]]:
    now = utc_now()
    case_id = build_case_id(project, task_id, now)
    rel_dir = f"cases/{now.strftime('%Y-%m')}/{case_id}"
    spool_dir = state_dir / SPOOL_DIRNAME / case_id
    spool_dir.mkdir(parents=True, exist_ok=True)
    bundle_zip = spool_dir / "bundle.zip"

    argv = [
        "pack",
        "--task",
        task_id,
        "--case-name",
        case_id,
        "--cwd",
        cwd,
        "--preset",
        preset,
        "--out",
        str(bundle_zip),
        "--json",
    ]
    if run_dir is not None:
        argv.extend(["--run-dir", str(run_dir)])
    if with_diff:
        argv.append("--with-diff")
    if no_live_bind:
        argv.append("--no-live-bind")
    if gemini_dir:
        argv.extend(["--gemini-dir", gemini_dir])
    if pi_dir:
        argv.extend(["--pi-dir", pi_dir])

    rc, stdout_str, stderr_str = bundle.call_in_process(bundle.main, argv)

    if rc != 0 or not bundle_zip.is_file():
        shutil.rmtree(spool_dir, ignore_errors=True)
        detail = stderr_str.strip() or stdout_str.strip() or f"exit {rc}"
        raise StoreError(f"hc-run-bundle pack failed: {detail}")

    case_manifest: dict[str, Any] = {}
    with zipfile.ZipFile(bundle_zip, "r") as zf:
        if "case.json" in zf.namelist():
            loaded = json.loads(zf.read("case.json").decode("utf-8"))
            if isinstance(loaded, dict):
                case_manifest = loaded
    atomic_write_json(spool_dir / "case.json", case_manifest)

    summary_md = build_summary_markdown(case_id, case_manifest, run_dir, bundle_zip)
    atomic_write_text(spool_dir / "summary.md", summary_md)

    spool_meta = {
        "case_id": case_id,
        "task_id": task_id,
        "project": project,
        "run_dir": str(run_dir) if run_dir else "",
        "rel_dir": rel_dir,
        "status": "pending",
        "created_at": utc_now_iso(),
        "uploaded_at": None,
        "attempts": 0,
        "last_error": None,
    }
    atomic_write_json(spool_dir / SPOOL_META_FILENAME, spool_meta)
    mark_registry_archived(state_dir, run_dir, task_id, case_id)
    return case_id, spool_dir, case_manifest


def spawn_async_upload(
    case_id: str,
    config_path: str | None,
    state_dir: Path,
    remote: str,
) -> None:
    cmd = [
        sys.executable,
        "-m",
        "hitchmesh",
        "case",
    ]
    if config_path:
        cmd.extend(["--config", config_path])
    if state_dir:
        cmd.extend(["--state-dir", str(state_dir)])
    if remote:
        cmd.extend(["--remote", remote])
    cmd.extend(
        [
            "upload-one",
            "--case",
            case_id,
        ]
    )
    env = os.environ.copy()
    repo_root_str = str(paths.REPO_ROOT)
    existing_py_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{repo_root_str}{os.pathsep}{existing_py_path}" if existing_py_path else repo_root_str
    )
    subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


# ---------------------------------------------------------------------------
# Live terminal & git ancestor helpers
# ---------------------------------------------------------------------------


def list_live_hc_tasks() -> set[str] | None:
    """Return task IDs with live hc terminals, or None if hc is unavailable."""
    if not herdr.find_hc_bin():
        return None
    try:
        proc = herdr.run_hc(["ls", "--json"], capture_output=True, text=True, check=False)
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    terminals = data.get("terminals") if isinstance(data, dict) else None
    if not isinstance(terminals, list):
        return None
    tasks: set[str] = set()
    for t in terminals:
        if not isinstance(t, dict):
            continue
        labels = t.get("labels")
        if isinstance(labels, dict) and labels.get("hc.task"):
            tasks.add(str(labels["hc.task"]))
    return tasks


def dir_latest_mtime(path: Path) -> float:
    latest = path.stat().st_mtime
    for item in path.rglob("*"):
        try:
            mt = item.stat().st_mtime
            if mt > latest:
                latest = mt
        except OSError:
            continue
    return latest


def is_git_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool | None:
    """Return True/False if git can decide ancestor <= descendant, else None."""
    if not ancestor or not descendant or not repo_root.is_dir():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", ancestor, descendant],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


# ---------------------------------------------------------------------------
# Ledger helpers
# ---------------------------------------------------------------------------


def list_issue_files(ledger_dir: Path) -> list[Path]:
    issues_dir = ledger_dir / ISSUES_DIRNAME
    if not issues_dir.is_dir():
        return []
    return sorted(p for p in issues_dir.glob("ISS-*.md") if p.is_file())


def load_issues(ledger_dir: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in list_issue_files(ledger_dir):
        text = path.read_text(encoding="utf-8")
        fm, body = parse_frontmatter(text)
        items.append({"path": path, "frontmatter": fm, "body": body})
    return items


def next_issue_id(ledger_dir: Path) -> str:
    max_num = 0
    for path in list_issue_files(ledger_dir):
        stem_prefix = path.stem.split("-", 2)
        if len(stem_prefix) >= 2:
            candidate = f"{stem_prefix[0]}-{stem_prefix[1]}"
            m = ISSUE_ID_RE.match(candidate)
            if m:
                max_num = max(max_num, int(m.group(1)))
    return f"ISS-{max_num + 1:03d}"


def build_ledger_index_md(issues: list[dict[str, Any]]) -> str:
    lines = [
        "---",
        'title: "hc-subagent 问题台账总览"',
        f'updated: "{utc_now_iso()}"',
        "---",
        "",
        "| ID | 标题 | 状态 | 严重级 | 分类 | 修复 commit | 基线案数 | 验证通过 | 复发 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in issues:
        fm = item["frontmatter"]
        path: Path = item["path"]
        issue_id = str(fm.get("id") or path.stem)
        title = str(fm.get("title") or path.stem).replace("|", "\\|")
        status = str(fm.get("status") or "open")
        severity = str(fm.get("severity") or "-")
        category = str(fm.get("category") or "-")
        fix_commit = str(fm.get("fix_commit") or "-")
        if fix_commit and fix_commit != "-":
            fix_commit = f"`{fix_commit[:12]}`"
        baseline = len(fm.get("baseline_cases") or [])
        verified = len(fm.get("verified_cases") or [])
        regressed = len(fm.get("regressed_cases") or [])
        rel_link = f"[{issue_id}](issues/{path.name})"
        lines.append(
            f"| {rel_link} | {title} | `{status}` | {severity} | {category} | {fix_commit} | {baseline} | {verified} | {regressed} |"
        )
    if not issues:
        lines.append("| - | 暂无已登记问题 | - | - | - | - | 0 | 0 | 0 |")
    lines.append("")
    return "\n".join(lines)


def classify_cases_for_issue(
    issue_fm: dict[str, Any],
    all_cases: list[dict[str, Any]],
    repo_root: Path = REPO_ROOT,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    baseline_ids = set(str(x) for x in (issue_fm.get("baseline_cases") or []))
    verified_ids = set(str(x) for x in (issue_fm.get("verified_cases") or []))
    regressed_ids = set(str(x) for x in (issue_fm.get("regressed_cases") or []))
    fix_commit = str(issue_fm.get("fix_commit") or "").strip()
    fix_date = str(issue_fm.get("fix_date") or "").strip()

    baseline: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for entry in all_cases:
        cid = str(entry.get("case_id") or "")
        if cid in baseline_ids:
            baseline.append(entry)
            continue
        if cid in verified_ids or cid in regressed_ids:
            continue

        matched = False
        hc_ver = entry.get("hc_subagent") if isinstance(entry.get("hc_subagent"), dict) else {}
        case_commit = str(hc_ver.get("commit") or "").strip()
        case_dirty = hc_ver.get("dirty")
        if fix_commit and case_commit and case_dirty is False:
            anc = is_git_ancestor(repo_root, fix_commit, case_commit)
            if anc is True:
                matched = True
            elif anc is False:
                matched = False
            elif fix_date:
                matched = str(entry.get("created_at") or "") >= fix_date
        elif fix_date:
            matched = str(entry.get("created_at") or "") >= fix_date

        if matched:
            candidates.append(entry)
    return baseline, candidates


# ---------------------------------------------------------------------------
# CLI subcommands
# ---------------------------------------------------------------------------


def cmd_register(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    state_dir = get_state_dir(cfg, args.state_dir)
    run_dir = Path(args.run_dir).expanduser().resolve()
    repo_root = str(Path(args.repo_root).expanduser().resolve()) if args.repo_root else ""
    project = args.project or (Path(repo_root).name if repo_root else run_dir.parent.parent.name or "project")

    entry = upsert_registry_entry(
        state_dir,
        {
            "task_id": args.task,
            "project": project,
            "repo_root": repo_root or None,
            "run_dir": str(run_dir),
            "scope": args.scope or "project",
            "mode": args.mode or "",
        },
    )
    if args.json:
        print(json.dumps(entry, ensure_ascii=False, indent=2))
    else:
        print(f"registered task={args.task} run_dir={run_dir}")
    return 0


def cmd_upload_one(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    state_dir = get_state_dir(cfg, args.state_dir)
    remote = get_rclone_remote(cfg, args.remote)
    ok, msg = upload_spool_case(cfg, state_dir, remote, args.case)
    if args.json:
        print(json.dumps({"case_id": args.case, "ok": ok, "message": msg}, ensure_ascii=False, indent=2))
    else:
        if ok:
            print(msg)
        else:
            eprint(f"warning: {msg}")
    return 0 if ok else 1


def cmd_archive(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    state_dir = get_state_dir(cfg, args.state_dir)
    remote = get_rclone_remote(cfg, args.remote)
    cwd = str(Path(args.cwd).expanduser().resolve())
    run_dir = Path(args.run_dir).expanduser().resolve() if args.run_dir else None
    meta = load_json_file(run_dir / META_FILENAME) if (run_dir and (run_dir / META_FILENAME).is_file()) else None
    project = args.project or (str(meta.get("project")) if isinstance(meta, dict) and meta.get("project") else Path(cwd).name)
    preset = args.preset or str(cfg.get("default_preset") or "full")
    with_diff = bool(args.with_diff) if args.with_diff is not None else bool(cfg.get("with_diff", True))

    if args.dry_run:
        plan = {
            "dry_run": True,
            "task_id": args.task,
            "project": project,
            "run_dir": str(run_dir) if run_dir else "",
            "preset": preset,
            "with_diff": with_diff,
            "remote": remote,
            "async_upload": bool(args.async_upload),
        }
        print(json.dumps(plan, ensure_ascii=False, indent=2) if args.json else f"DRY RUN: archive task={args.task} preset={preset} remote={remote or '(none)'}")
        return 0

    case_id, spool_dir, case_manifest = pack_into_spool(
        cfg=cfg,
        state_dir=state_dir,
        task_id=args.task,
        cwd=cwd,
        run_dir=run_dir,
        project=project,
        preset=preset,
        with_diff=with_diff,
        no_live_bind=bool(args.no_live_bind),
        gemini_dir=args.gemini_dir,
        pi_dir=args.pi_dir,
    )

    upload_status = "pending"
    upload_msg = "queued in local spool"
    if args.async_upload:
        if remote:
            spawn_async_upload(case_id, args.config, state_dir, remote)
            upload_status = "uploading_async"
            upload_msg = f"spawned background upload to {remote}"
        else:
            upload_msg = "rclone_remote not configured; kept in local spool as pending"
    elif not args.no_upload:
        ok, upload_msg = upload_spool_case(cfg, state_dir, remote, case_id)
        upload_status = "uploaded" if ok else "pending"

    payload = {
        "case_id": case_id,
        "task_id": args.task,
        "project": project,
        "spool_dir": str(spool_dir),
        "upload_status": upload_status,
        "message": upload_msg,
        "hc_subagent": case_manifest.get("hc_subagent"),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"archived {case_id} ({upload_status}): {spool_dir}")
        if upload_status == "pending":
            eprint(f"warning: {upload_msg}")
    return 0


def cmd_sweep(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    state_dir = get_state_dir(cfg, args.state_dir)
    remote = get_rclone_remote(cfg, args.remote)
    ledger_dir = get_ledger_dir(cfg, args.ledger_dir)
    idle_seconds = float(args.idle_minutes if args.idle_minutes is not None else cfg.get("sweep_idle_minutes", 30)) * 60.0
    keep_seconds = float(cfg.get("spool_keep_days", 14)) * 86400.0
    mirror_ledger = bool(cfg.get("mirror_ledger", True))

    retried: list[dict[str, Any]] = []
    auto_archived: list[dict[str, Any]] = []
    pruned_spool: list[str] = []
    mirrored = False
    warnings: list[str] = []

    # 1. Retry pending spool uploads
    spool_root = state_dir / SPOOL_DIRNAME
    if spool_root.is_dir():
        for item in sorted(spool_root.iterdir()):
            meta_path = item / SPOOL_META_FILENAME
            if not item.is_dir() or not meta_path.is_file():
                continue
            sm = load_json_file(meta_path)
            if not isinstance(sm, dict):
                continue
            status = str(sm.get("status") or "pending")
            if status == "pending":
                if args.dry_run:
                    retried.append({"case_id": item.name, "action": "would_upload"})
                else:
                    ok, msg = upload_spool_case(cfg, state_dir, remote, item.name)
                    retried.append({"case_id": item.name, "ok": ok, "message": msg})
                    if not ok:
                        warnings.append(f"{item.name}: {msg}")
            elif status == "uploaded" and keep_seconds >= 0:
                ref_time = item.stat().st_mtime
                if time.time() - ref_time > keep_seconds:
                    if args.dry_run:
                        pruned_spool.append(item.name)
                    else:
                        shutil.rmtree(item, ignore_errors=True)
                        pruned_spool.append(item.name)

    # 2. Discover orphan run dirs from registry + tmp_runs_root
    live_tasks = list_live_hc_tasks()
    candidates: list[dict[str, Any]] = []
    seen_dirs: set[str] = set()
    for entry in load_registry(state_dir):
        if entry.get("archived_case_id"):
            continue
        rdir = Path(str(entry.get("run_dir") or ""))
        if not rdir.is_dir():
            continue
        key = str(rdir.resolve())
        seen_dirs.add(key)
        candidates.append(
            {
                "task_id": str(entry.get("task_id") or rdir.name),
                "project": str(entry.get("project") or "project"),
                "repo_root": str(entry.get("repo_root") or rdir.parent.parent),
                "run_dir": rdir.resolve(),
            }
        )

    tmp_root = get_tmp_runs_root()
    if tmp_root.is_dir():
        for child in sorted(tmp_root.iterdir()):
            if not child.is_dir():
                continue
            key = str(child.resolve())
            if key in seen_dirs:
                continue
            meta = load_json_file(child / META_FILENAME)
            if isinstance(meta, dict):
                tid = str(meta.get("task_id") or child.name)
                proj = str(meta.get("project") or "tmp")
                wd = str(meta.get("workdir") or meta.get("repo_root") or child)
            else:
                tid = child.name
                proj = "tmp"
                wd = str(child)
            seen_dirs.add(key)
            candidates.append(
                {
                    "task_id": tid,
                    "project": proj,
                    "repo_root": wd,
                    "run_dir": child.resolve(),
                }
            )

    now_ts = time.time()
    for cand in candidates:
        rdir: Path = cand["run_dir"]
        tid: str = cand["task_id"]
        no_live = live_tasks is not None and tid not in live_tasks
        final_idle = (rdir / "final.md").is_file() and (now_ts - dir_latest_mtime(rdir) >= idle_seconds)
        if not (no_live or final_idle):
            continue
        reason = "no_live_terminal" if no_live else "final_idle"
        if args.dry_run:
            auto_archived.append({"task_id": tid, "run_dir": str(rdir), "reason": reason, "action": "would_archive"})
            continue
        try:
            case_id, _, _ = pack_into_spool(
                cfg=cfg,
                state_dir=state_dir,
                task_id=tid,
                cwd=cand["repo_root"],
                run_dir=rdir,
                project=cand["project"],
                preset=str(cfg.get("default_preset") or "full"),
                with_diff=bool(cfg.get("with_diff", True)),
                no_live_bind=no_live,
                gemini_dir=args.gemini_dir,
                pi_dir=args.pi_dir,
            )
            ok, msg = upload_spool_case(cfg, state_dir, remote, case_id)
            auto_archived.append({"task_id": tid, "case_id": case_id, "reason": reason, "uploaded": ok, "message": msg})
            if not ok:
                warnings.append(f"{case_id}: {msg}")
        except StoreError as exc:
            warnings.append(f"archive {tid}: {exc.message}")

    # 3. Optional one-way mirror of local ledger directory
    if mirror_ledger and ledger_dir and ledger_dir.is_dir() and remote:
        if args.dry_run:
            mirrored = True
        else:
            try:
                remote_sync_dir(cfg, ledger_dir, remote, "ledger-mirror")
                mirrored = True
            except StoreError as exc:
                warnings.append(f"mirror_ledger: {exc.message}")

    report = {
        "dry_run": bool(args.dry_run),
        "retried": retried,
        "auto_archived": auto_archived,
        "pruned_spool": pruned_spool,
        "mirrored_ledger": mirrored,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        prefix = "DRY RUN: " if args.dry_run else ""
        print(
            f"{prefix}sweep retried={len(retried)} auto_archived={len(auto_archived)} "
            f"pruned_spool={len(pruned_spool)} mirrored_ledger={mirrored}"
        )
        for w in warnings:
            eprint(f"warning: {w}")
    return 0


def _load_index_cases(cfg: dict[str, Any], state_dir: Path, remote: str, offline: bool = False) -> list[dict[str, Any]]:
    data = None
    if remote and not offline:
        data = remote_read_json(cfg, remote, INDEX_FILENAME)
        if isinstance(data, dict):
            atomic_write_json(state_dir / INDEX_FILENAME, data)
    if not isinstance(data, dict):
        data = load_json_file(state_dir / INDEX_FILENAME)
    if not isinstance(data, dict):
        return []
    cases = data.get("cases")
    return [c for c in cases if isinstance(c, dict)] if isinstance(cases, list) else []


def cmd_list(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    state_dir = get_state_dir(cfg, args.state_dir)
    remote = get_rclone_remote(cfg, args.remote)
    cases = _load_index_cases(cfg, state_dir, remote, offline=bool(args.offline))

    filtered: list[dict[str, Any]] = []
    for c in cases:
        if args.since and str(c.get("created_at") or "") < args.since:
            continue
        if args.project and str(c.get("project") or "") != args.project:
            continue
        if args.task and str(c.get("task_id") or "") != args.task:
            continue
        if args.commit:
            hc_ver = c.get("hc_subagent") if isinstance(c.get("hc_subagent"), dict) else {}
            if not str(hc_ver.get("commit") or "").startswith(args.commit):
                continue
        filtered.append(c)

    if args.json:
        print(json.dumps({"count": len(filtered), "cases": filtered}, ensure_ascii=False, indent=2))
    else:
        if not filtered:
            print("No cases found.")
        for c in filtered:
            hc_ver = c.get("hc_subagent") if isinstance(c.get("hc_subagent"), dict) else {}
            commit = (str(hc_ver.get("commit") or "-"))[:10]
            print(
                f"{c.get('case_id')}  project={c.get('project')}  task={c.get('task_id')}  "
                f"commit={commit}  sessions={c.get('sessions_ok', 0)}/{c.get('sessions_total', 0)}"
            )
    return 0


def _pull_single_case(
    cfg: dict[str, Any],
    state_dir: Path,
    remote: str,
    entry: dict[str, Any],
    unpack: bool,
) -> dict[str, Any]:
    case_id = str(entry.get("case_id") or "")
    rel_dir = str(entry.get("rel_dir") or "")
    dest_dir = state_dir / CACHE_DIRNAME / case_id
    dest_dir.mkdir(parents=True, exist_ok=True)

    downloaded: list[str] = []
    for fname in ("case.json", "summary.md", "bundle.zip"):
        if fname == "bundle.zip" and not unpack:
            continue
        target = dest_dir / fname
        spool_src = state_dir / SPOOL_DIRNAME / case_id / fname
        if spool_src.is_file():
            shutil.copy2(spool_src, target)
            downloaded.append(fname)
        elif remote and rel_dir and remote_download_file(cfg, remote, f"{rel_dir}/{fname}", target):
            downloaded.append(fname)

    unpacked_dir: str | None = None
    zip_path = dest_dir / "bundle.zip"
    if unpack and zip_path.is_file():
        out_unpack = dest_dir / "unpacked"
        if out_unpack.exists():
            shutil.rmtree(out_unpack)
        out_unpack.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(out_unpack)
        unpacked_dir = str(out_unpack)

    return {
        "case_id": case_id,
        "local_dir": str(dest_dir),
        "files": downloaded,
        "unpacked_dir": unpacked_dir,
    }


def cmd_pull(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    state_dir = get_state_dir(cfg, args.state_dir)
    remote = get_rclone_remote(cfg, args.remote)
    cases = _load_index_cases(cfg, state_dir, remote, offline=bool(args.offline))
    by_id = {str(c.get("case_id") or ""): c for c in cases}

    baseline_out: list[dict[str, Any]] = []
    candidate_out: list[dict[str, Any]] = []
    selected_out: list[dict[str, Any]] = []

    if args.issue:
        ledger_dir = get_ledger_dir(cfg, args.ledger_dir)
        if not ledger_dir:
            raise StoreError("ledger_dir is not configured (pass --ledger-dir or set HC_CASES_LEDGER_DIR)", exit_code=2)
        matched_issue = None
        for item in load_issues(ledger_dir):
            if str(item["frontmatter"].get("id") or "") == args.issue:
                matched_issue = item
                break
        if matched_issue is None:
            raise StoreError(f"issue not found in ledger: {args.issue}", exit_code=1)
        base_entries, cand_entries = classify_cases_for_issue(matched_issue["frontmatter"], cases)
        for e in base_entries:
            baseline_out.append(_pull_single_case(cfg, state_dir, remote, e, unpack=bool(args.unpack)))
        for e in cand_entries:
            candidate_out.append(_pull_single_case(cfg, state_dir, remote, e, unpack=bool(args.unpack)))

    for cid in args.case or []:
        entry = by_id.get(cid)
        if entry is None:
            raise StoreError(f"case_id not found in index: {cid}", exit_code=1)
        selected_out.append(_pull_single_case(cfg, state_dir, remote, entry, unpack=bool(args.unpack)))

    if not args.issue and not args.case:
        raise StoreError("Must specify --issue or at least one --case", exit_code=2)

    payload = {
        "issue": args.issue or None,
        "baseline": baseline_out,
        "candidates": candidate_out,
        "cases": selected_out,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if args.issue:
            print(f"issue {args.issue}: baseline={len(baseline_out)} candidates={len(candidate_out)}")
        for item in baseline_out:
            print(f"  [baseline] {item['case_id']} -> {item['local_dir']}")
        for item in candidate_out:
            print(f"  [candidate] {item['case_id']} -> {item['local_dir']}")
        for item in selected_out:
            print(f"  [case] {item['case_id']} -> {item['local_dir']}")
    return 0


def cmd_ledger(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    ledger_dir = get_ledger_dir(cfg, args.ledger_dir)
    if not ledger_dir:
        raise StoreError("ledger_dir is not configured (pass --ledger-dir or set HC_CASES_LEDGER_DIR)", exit_code=2)

    action = args.ledger_action
    if action == "init":
        (ledger_dir / ISSUES_DIRNAME).mkdir(parents=True, exist_ok=True)
        (ledger_dir / REPORTS_DIRNAME).mkdir(parents=True, exist_ok=True)
        issues = load_issues(ledger_dir)
        atomic_write_text(ledger_dir / LEDGER_INDEX_FILENAME, build_ledger_index_md(issues))
        print(f"initialized ledger: {ledger_dir}")
        return 0

    if action == "new-issue":
        (ledger_dir / ISSUES_DIRNAME).mkdir(parents=True, exist_ok=True)
        issue_id = args.id or next_issue_id(ledger_dir)
        slug = sanitize_segment(args.slug or args.title, "issue").lower().replace("_", "-")
        issue_path = ledger_dir / ISSUES_DIRNAME / f"{issue_id}-{slug}.md"
        if issue_path.exists():
            raise StoreError(f"issue file already exists: {issue_path}", exit_code=1)
        fm = {
            "id": issue_id,
            "title": args.title,
            "status": args.status,
            "severity": args.severity,
            "category": args.category,
            "created": utc_now().strftime("%Y-%m-%d"),
            "baseline_cases": list(args.baseline_case or []),
            "fix_commit": args.fix_commit or "",
            "fix_date": args.fix_date or "",
            "min_pass_cases": args.min_pass_cases,
            "verify_criteria": list(args.criterion or []),
            "verified_cases": [],
            "regressed_cases": [],
        }
        body = (
            "\n## 1. 现象与复现特征\n\n待补充。\n\n"
            "## 2. 根因分析\n\n待补充。\n\n"
            "## 3. 修复改动说明\n\n待补充。\n\n"
            "## 4. 历次验证记录\n\n暂无。\n"
        )
        atomic_write_text(issue_path, dump_frontmatter(fm) + body)
        issues = load_issues(ledger_dir)
        atomic_write_text(ledger_dir / LEDGER_INDEX_FILENAME, build_ledger_index_md(issues))
        if args.json:
            print(json.dumps({"id": issue_id, "path": str(issue_path)}, ensure_ascii=False, indent=2))
        else:
            print(f"created {issue_id}: {issue_path}")
        return 0

    if action == "list-issues":
        issues = load_issues(ledger_dir)
        status_filter = {s.strip() for s in args.status.split(",") if s.strip()} if args.status else set()
        rows: list[dict[str, Any]] = []
        for item in issues:
            fm = item["frontmatter"]
            st = str(fm.get("status") or "open")
            if status_filter and st not in status_filter:
                continue
            rows.append(
                {
                    "id": fm.get("id"),
                    "title": fm.get("title"),
                    "status": st,
                    "severity": fm.get("severity"),
                    "fix_commit": fm.get("fix_commit"),
                    "fix_date": fm.get("fix_date"),
                    "baseline_cases": fm.get("baseline_cases") or [],
                    "verified_cases": fm.get("verified_cases") or [],
                    "regressed_cases": fm.get("regressed_cases") or [],
                    "path": str(item["path"]),
                }
            )
        if args.json:
            print(json.dumps({"count": len(rows), "issues": rows}, ensure_ascii=False, indent=2))
        else:
            for r in rows:
                print(f"{r['id']}  status={r['status']}  severity={r['severity']}  {r['title']}")
        return 0

    if action == "sync-index":
        issues = load_issues(ledger_dir)
        out_path = ledger_dir / LEDGER_INDEX_FILENAME
        atomic_write_text(out_path, build_ledger_index_md(issues))
        print(f"synced {out_path} ({len(issues)} issues)")
        return 0

    if action == "validate":
        issues = load_issues(ledger_dir)
        errors: list[str] = []
        required = ("id", "title", "status")
        for item in issues:
            fm = item["frontmatter"]
            name = item["path"].name
            for key in required:
                if not fm.get(key):
                    errors.append(f"{name}: missing required frontmatter key '{key}'")
            st = str(fm.get("status") or "")
            if st and st not in VALID_ISSUE_STATUSES:
                errors.append(f"{name}: invalid status '{st}'")
        if args.json:
            print(json.dumps({"ok": not errors, "count": len(issues), "errors": errors}, ensure_ascii=False, indent=2))
        else:
            if errors:
                for err in errors:
                    eprint(f"error: {err}")
            else:
                print(f"validated {len(issues)} issues: OK")
        return 1 if errors else 0

    raise StoreError(f"unknown ledger action: {action}", exit_code=2)


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hc-case-store",
        description="Manage hc-subagent case registry, local spool queue, Drive sync, and issue ledger.",
    )
    parser.add_argument("--config", help="Path to JSON config file")
    parser.add_argument("--state-dir", help="Override state directory (~/.local/share/hc-cases)")
    parser.add_argument("--remote", help="Override rclone remote or local directory path")
    parser.add_argument("--ledger-dir", help="Override local Markdown ledger directory")
    sub = parser.add_subparsers(dest="command", required=True)

    # register
    p_reg = sub.add_parser("register", help="Register a task run dir in local registry.jsonl")
    p_reg.add_argument("--task", required=True)
    p_reg.add_argument("--run-dir", required=True)
    p_reg.add_argument("--repo-root")
    p_reg.add_argument("--project")
    p_reg.add_argument("--scope", default="project")
    p_reg.add_argument("--mode", default="")
    p_reg.add_argument("--json", action="store_true")
    p_reg.set_defaults(func=cmd_register)

    # archive
    p_arc = sub.add_parser("archive", help="Pack a run into local spool and upload (sync or async)")
    p_arc.add_argument("--task", required=True)
    p_arc.add_argument("--cwd", default=".")
    p_arc.add_argument("--run-dir")
    p_arc.add_argument("--project")
    p_arc.add_argument("--preset", choices=("review", "full", "raw", "showcase"))
    p_arc.add_argument("--with-diff", action="store_true", default=None)
    p_arc.add_argument("--no-diff", dest="with_diff", action="store_false")
    p_arc.add_argument("--no-live-bind", action="store_true")
    p_arc.add_argument("--async-upload", action="store_true", help="Spawn detached background upload")
    p_arc.add_argument("--no-upload", action="store_true", help="Pack into local spool only")
    p_arc.add_argument("--gemini-dir")
    p_arc.add_argument("--pi-dir")
    p_arc.add_argument("--dry-run", action="store_true")
    p_arc.add_argument("--json", action="store_true")
    p_arc.set_defaults(func=cmd_archive)

    # upload-one
    p_up = sub.add_parser("upload-one", help="Upload one spooled case to remote")
    p_up.add_argument("--case", required=True)
    p_up.add_argument("--json", action="store_true")
    p_up.set_defaults(func=cmd_upload_one)

    # sweep
    p_sw = sub.add_parser("sweep", help="Retry pending uploads, auto-archive orphans, prune cache, mirror ledger")
    p_sw.add_argument("--idle-minutes", type=float)
    p_sw.add_argument("--gemini-dir")
    p_sw.add_argument("--pi-dir")
    p_sw.add_argument("--dry-run", action="store_true")
    p_sw.add_argument("--json", action="store_true")
    p_sw.set_defaults(func=cmd_sweep)

    # list
    p_ls = sub.add_parser("list", help="List cases from remote or cached index.json")
    p_ls.add_argument("--since")
    p_ls.add_argument("--project")
    p_ls.add_argument("--task")
    p_ls.add_argument("--commit")
    p_ls.add_argument("--offline", action="store_true")
    p_ls.add_argument("--json", action="store_true")
    p_ls.set_defaults(func=cmd_list)

    # pull
    p_pull = sub.add_parser("pull", help="Pull cases by --case or --issue")
    p_pull.add_argument("--issue")
    p_pull.add_argument("--case", action="append", default=[])
    p_pull.add_argument("--unpack", action="store_true")
    p_pull.add_argument("--offline", action="store_true")
    p_pull.add_argument("--json", action="store_true")
    p_pull.set_defaults(func=cmd_pull)

    # ledger
    p_led = sub.add_parser("ledger", help="Manage local Markdown issue ledger")
    lsub = p_led.add_subparsers(dest="ledger_action", required=True)

    p_linit = lsub.add_parser("init")
    p_linit.set_defaults(func=cmd_ledger)

    p_lnew = lsub.add_parser("new-issue")
    p_lnew.add_argument("--id")
    p_lnew.add_argument("--title", required=True)
    p_lnew.add_argument("--slug")
    p_lnew.add_argument("--status", choices=VALID_ISSUE_STATUSES, default="open")
    p_lnew.add_argument("--severity", default="P1")
    p_lnew.add_argument("--category", default="workflow")
    p_lnew.add_argument("--baseline-case", action="append", default=[])
    p_lnew.add_argument("--fix-commit", default="")
    p_lnew.add_argument("--fix-date", default="")
    p_lnew.add_argument("--min-pass-cases", type=int, default=2)
    p_lnew.add_argument("--criterion", action="append", default=[])
    p_lnew.add_argument("--json", action="store_true")
    p_lnew.set_defaults(func=cmd_ledger)

    p_lls = lsub.add_parser("list-issues")
    p_lls.add_argument("--status")
    p_lls.add_argument("--json", action="store_true")
    p_lls.set_defaults(func=cmd_ledger)

    p_lsync = lsub.add_parser("sync-index")
    p_lsync.set_defaults(func=cmd_ledger)

    p_lval = lsub.add_parser("validate")
    p_lval.add_argument("--json", action="store_true")
    p_lval.set_defaults(func=cmd_ledger)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except StoreError as exc:
        eprint(f"hc-case-store: {exc.message}")
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
