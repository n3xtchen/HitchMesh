"""Tests for self-contained orchestrator, optional archive hooks, and adapter extraction."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest

from hitchmesh import adapters, orchestrator, wiring
from hitchmesh.adapters.agy import AgyAdapter
from hitchmesh.adapters.pi import PiAdapter
from hitchmesh.orchestrator import artifacts, hooks


def _write_config(tmp_path: Path, payload: dict) -> Path:
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    return cfg


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["hc"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def test_importing_orchestrator_avoids_optional_and_backend_modules() -> None:
    """Importing hitchmesh.orchestrator must have zero third-party deps and avoid backend/optional modules."""
    probe = (
        "import json, sys\n"
        "before = set(sys.modules)\n"
        "import hitchmesh.orchestrator\n"
        "added = set(sys.modules) - before\n"
        "external_hm = sorted(\n"
        "    m for m in sys.modules\n"
        "    if m.startswith('hitchmesh.') and not m.startswith('hitchmesh.orchestrator')\n"
        ")\n"
        "third_party = sorted(\n"
        "    m for m in added\n"
        "    if m != 'hitchmesh'\n"
        "    and not m.startswith('hitchmesh.')\n"
        "    and m.split('.', 1)[0] not in sys.stdlib_module_names\n"
        ")\n"
        "print(json.dumps({'external_hm': external_hm, 'third_party': third_party}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(proc.stdout)
    allowed_core = {"hitchmesh.compat", "hitchmesh.config", "hitchmesh.paths"}
    forbidden_optional = {
        "hitchmesh.herdr",
        "hitchmesh.session",
        "hitchmesh.bundle",
        "hitchmesh.case_store",
        "hitchmesh.adapters",
        "hitchmesh.wiring",
    }
    loaded_external = set(result["external_hm"])
    assert loaded_external <= allowed_core
    assert loaded_external.isdisjoint(forbidden_optional)
    assert result["third_party"] == []


def test_get_current_terminal_id_and_config_error_translation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ports.get_current_terminal_id() fallback and ConfigError -> LauncherError translation."""
    prev_backend = orchestrator.get_terminal_backend() if orchestrator.ports._TERMINAL_BACKEND else None
    try:
        orchestrator.set_terminal_backend(None)
        monkeypatch.setenv("HC_TERMINAL_ID", "env-t1")
        assert orchestrator.get_current_terminal_id() == "env-t1"

        class CustomBackend:
            def current_terminal_id(self) -> str:
                return "backend-t2"

        orchestrator.set_terminal_backend(CustomBackend())
        assert orchestrator.get_current_terminal_id() == "backend-t2"
    finally:
        orchestrator.set_terminal_backend(prev_backend)

    with pytest.raises(orchestrator.LauncherError) as exc_info:
        orchestrator.load_config(str(tmp_path / "does-not-exist.json"))
    assert exc_info.value.exit_code == 2


def test_orchestrator_requires_configured_backend_and_accepts_custom_backend(
    tmp_path: Path,
) -> None:
    """Orchestrator works with any custom TerminalBackend (e.g. future Rex) without herdr."""
    prev_backend = orchestrator.get_terminal_backend() if orchestrator.ports._TERMINAL_BACKEND else None
    try:
        orchestrator.set_terminal_backend(None)
        with pytest.raises(orchestrator.LauncherError, match="No TerminalBackend configured"):
            orchestrator.get_terminal_backend()

        class FakeRexBackend:
            def list_task_terminals(self, task_id: str, include_finished: bool):
                return [
                    {
                        "address": "rex-1",
                        "name": f"dev-{task_id}",
                        "role": "dev",
                        "state": "live",
                        "status": "idle",
                        "turn": 1,
                        "parent": "rex-0",
                        "cwd": str(tmp_path),
                    }
                ]

        orchestrator.configure(backend=FakeRexBackend())
        out = io.StringIO()
        with redirect_stdout(out):
            rc = orchestrator.main(
                ["status", "--task", "rex-demo", "--workdir", str(tmp_path), "--json"]
            )
        assert rc == 0
        payload = json.loads(out.getvalue())
        assert payload["terminals"][0]["address"] == "rex-1"
    finally:
        orchestrator.set_terminal_backend(prev_backend)


@pytest.mark.parametrize(
    ("cfg_payload", "env_vars", "expected"),
    [
        ({}, {}, False),
        ({"case_store": {"rclone_remote": ""}}, {}, True),
        ({"case_store": {"rclone_remote": ""}, "features": {"archive": False}}, {}, False),
        ({"features": {"archive": True}}, {}, True),
        ({"features": {"archive": False}}, {"HM_ARCHIVE": "1"}, True),
        ({"features": {"archive": True}}, {"HM_ARCHIVE": "0"}, False),
        ({"features": {"archive": True}}, {"HM_ARCHIVE": "1", "HM_NO_ARCHIVE": "1"}, False),
    ],
)
def test_is_archive_enabled_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cfg_payload: dict,
    env_vars: dict[str, str],
    expected: bool,
) -> None:
    cfg = _write_config(tmp_path, cfg_payload)
    monkeypatch.setenv("HM_CONFIG", str(cfg))
    for key in ("HM_ARCHIVE", "HM_NO_ARCHIVE"):
        monkeypatch.delenv(key, raising=False)
    for key, val in env_vars.items():
        monkeypatch.setenv(key, val)

    assert wiring.is_archive_enabled() is expected


def test_archive_hooks_degrade_gracefully_when_optional_modules_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HM_ARCHIVE", "1")
    monkeypatch.delenv("HM_NO_ARCHIVE", raising=False)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    def _raise_import_error(name: str):
        raise ImportError(f"optional module missing: {name}")

    monkeypatch.setattr(wiring.importlib, "import_module", _raise_import_error)
    try:
        hooks.clear_hooks()
        hooks.register_hook(wiring.ArchiveLifecycleHook())

        hooks.emit_task_init(task_id="t1", run_dir=run_dir)
        hooks.emit_worker_spawn(task_id="t1", cwd=str(tmp_path), run_dir=run_dir, role="dev")
        result = hooks.emit_task_cleanup(task_id="t1", cwd=str(tmp_path), run_dir=run_dir)
        assert result is None
    finally:
        hooks.clear_hooks()


def test_custom_lifecycle_hook_and_fault_isolation(tmp_path: Path) -> None:
    events: list[str] = []

    class BrokenHook:
        def on_task_init(self, **_kwargs) -> None:
            raise RuntimeError("boom-init")

        def on_worker_spawn(self, **_kwargs) -> None:
            raise RuntimeError("boom-spawn")

        def on_task_cleanup(self, **_kwargs) -> str | None:
            raise RuntimeError("boom-cleanup")

    class RecordingHook:
        def on_task_init(self, *, task_id: str, **_kwargs) -> None:
            events.append(f"init:{task_id}")

        def on_worker_spawn(self, *, task_id: str, role: str = "", **_kwargs) -> None:
            events.append(f"spawn:{task_id}:{role}")

        def on_task_cleanup(self, *, task_id: str, **_kwargs) -> str | None:
            events.append(f"cleanup:{task_id}")
            return "case-custom-1"

    try:
        hooks.clear_hooks()
        hooks.register_hook(BrokenHook())
        hooks.register_hook(RecordingHook())

        err = io.StringIO()
        with redirect_stderr(err):
            hooks.emit_task_init(task_id="demo", run_dir=tmp_path)
            hooks.emit_worker_spawn(task_id="demo", cwd=str(tmp_path), run_dir=tmp_path, role="review")
            case_id = hooks.emit_task_cleanup(task_id="demo", cwd=str(tmp_path), run_dir=tmp_path)

        assert events == ["init:demo", "spawn:demo:review", "cleanup:demo"]
        assert case_id == "case-custom-1"
        assert "boom-init" in err.getvalue()
        assert "boom-spawn" in err.getvalue()
        assert "boom-cleanup" in err.getvalue()
    finally:
        hooks.clear_hooks()


def test_load_optional_adapters_ignores_import_error() -> None:
    loaded = adapters._load_optional_adapters((".agy", ".nonexistent_adapter_xyz"))
    assert "agy" in loaded
    assert "nonexistent_adapter_xyz" not in loaded


def test_disabled_adapters_env_filters_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HM_DISABLED_ADAPTERS", "agy,  ")
    assert adapters.get_adapter("agy") is None
    assert adapters.get_adapter("agy", include_disabled=True) is not None
    assert "agy" not in [a.name for a in adapters.list_adapters()]
    assert "agy" in [a.name for a in adapters.list_adapters(include_disabled=True)]
    assert adapters.get_adapter("pi") is not None


def test_adapter_extract_degrades_gracefully_on_missing_extract_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib

    monkeypatch.setattr(
        importlib,
        "import_module",
        mock.Mock(side_effect=ImportError("optional extract missing")),
    )

    assert AgyAdapter().extract_last_assistant_text("conv-1") is None
    assert PiAdapter().extract_last_assistant_text("sess-1") is None


@pytest.mark.parametrize(
    ("cfg_payload", "env_vars", "expected"),
    [
        ({}, {}, True),
        ({"features": {"transcript_extract": False}}, {}, False),
        ({"features": {"transcript_extract": False}}, {"HM_TRANSCRIPT_EXTRACT": "1"}, True),
        ({"features": {"transcript_extract": True}}, {"HM_TRANSCRIPT_EXTRACT": "0"}, False),
    ],
)
def test_is_transcript_extract_enabled_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cfg_payload: dict,
    env_vars: dict[str, str],
    expected: bool,
) -> None:
    cfg = _write_config(tmp_path, cfg_payload)
    monkeypatch.setenv("HM_CONFIG", str(cfg))
    monkeypatch.delenv("HM_TRANSCRIPT_EXTRACT", raising=False)
    for key, val in env_vars.items():
        monkeypatch.setenv(key, val)

    assert artifacts.is_transcript_extract_enabled() is expected


@pytest.mark.parametrize(
    "disable_mode",
    ["env_feature", "config_feature", "disabled_adapter"],
)
def test_wait_falls_back_to_terminal_read_when_transcript_extract_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    disable_mode: str,
) -> None:
    wiring.configure_default_orchestrator()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    valid_report = (
        "# Review Report - Round 1\n\n"
        "- verdict: `PASS`\n"
        "- blocking_issues: `0`\n\n"
        "## Summary\n" + "All checks passed cleanly via fallback terminal read. " * 3 + "\n"
    )
    idle_resp = _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))

    monkeypatch.delenv("HM_TRANSCRIPT_EXTRACT", raising=False)
    monkeypatch.delenv("HM_DISABLED_ADAPTERS", raising=False)

    if disable_mode == "env_feature":
        cfg = _write_config(tmp_path, {})
        monkeypatch.setenv("HM_CONFIG", str(cfg))
        monkeypatch.setenv("HM_TRANSCRIPT_EXTRACT", "0")
    elif disable_mode == "config_feature":
        cfg = _write_config(tmp_path, {"features": {"transcript_extract": False}})
        monkeypatch.setenv("HM_CONFIG", str(cfg))
    else:
        cfg = _write_config(tmp_path, {})
        monkeypatch.setenv("HM_CONFIG", str(cfg))
        monkeypatch.setenv("HM_DISABLED_ADAPTERS", "agy")

    agy_adapter = adapters.get_adapter("agy", include_disabled=True)
    assert agy_adapter is not None

    out = io.StringIO()
    with (
        redirect_stdout(out),
        mock.patch.object(
            wiring.herdr,
            "get_caller_info",
            return_value={"labels": {"hm.role": "review"}},
        ),
        mock.patch.object(
            wiring.herdr,
            "run_cmd",
            side_effect=[idle_resp, _cp(stdout=valid_report)],
        ) as m_cmd,
        mock.patch.object(
            wiring.session,
            "validate_record",
            return_value=({"agent": "agy", "session_id": "conv-123"}, ""),
        ),
        mock.patch.object(
            agy_adapter,
            "extract_last_assistant_text",
            side_effect=AssertionError("should not invoke agy transcript extractor"),
        ),
    ):
        rc = orchestrator.main(
            [
                "wait",
                "--terminal",
                "trev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--since",
                "1000",
                "--json",
            ]
        )

    assert rc == 0
    payload = json.loads(out.getvalue())
    assert payload["captured"] is True
    assert payload["checks"]["capture_source"] == "terminal_read"
    assert m_cmd.call_count == 2
    assert "verdict: `PASS`" in (run_dir / "review-r1.md").read_text(encoding="utf-8")


def test_herdr_run_cmd_honors_hc_bin_override(monkeypatch: pytest.MonkeyPatch) -> None:
    from hitchmesh import herdr

    monkeypatch.setenv("HC_BIN", "/custom/bin/hc-alt")
    captured: list[list[str]] = []

    def fake_run(cmd, capture_output=True, text=True):
        captured.append(list(cmd))
        return _cp(stdout="ok", returncode=0)

    monkeypatch.setattr(herdr.subprocess, "run", fake_run)
    proc = herdr.run_cmd(["hc", "ls", "--json"])
    assert proc.stdout == "ok"
    assert captured == [["/custom/bin/hc-alt", "ls", "--json"]]


def test_assert_safe_rmtree_target_blocks_git_and_unmarked_custom_dirs(
    tmp_path: Path,
) -> None:
    # 1. Directory containing .git must always be rejected
    fake_repo = tmp_path / "my-repo"
    (fake_repo / ".git").mkdir(parents=True)
    with pytest.raises(orchestrator.LauncherError, match=r"containing \.git"):
        orchestrator.assert_safe_rmtree_target(fake_repo)

    # 2. Custom dir outside .hm-runs/hm-runs without meta.json or task.md must be rejected
    custom_dir = tmp_path / "random-dir"
    custom_dir.mkdir()
    with pytest.raises(orchestrator.LauncherError, match="without HitchMesh markers"):
        orchestrator.assert_safe_rmtree_target(custom_dir)

    # 3. Custom dir with meta.json is allowed
    (custom_dir / "meta.json").write_text("{}", encoding="utf-8")
    orchestrator.assert_safe_rmtree_target(custom_dir)

    # 4. Managed dir under .hm-runs/<task> is allowed
    managed = tmp_path / ".hm-runs" / "demo-task"
    managed.mkdir(parents=True)
    orchestrator.assert_safe_rmtree_target(managed)


def test_is_archive_enabled_honors_legacy_case_store_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for key in (
        "HM_CONFIG",
        "HM_ARCHIVE",
        "HM_NO_ARCHIVE",
        "HC_CASE_STORE_CONFIG",
        "HC_SUBAGENT_CONFIG",
    ):
        monkeypatch.delenv(key, raising=False)
    legacy_cs = tmp_path / "hc-case-store" / "config.json"
    legacy_cs.parent.mkdir(parents=True)
    legacy_cs.write_text(json.dumps({"rclone_remote": "gd:cases"}), encoding="utf-8")

    assert wiring.is_archive_enabled() is True


def test_spawn_no_session_counts_as_override_and_skips_auto_template(
    tmp_path: Path,
) -> None:
    wiring.configure_default_orchestrator()
    out = io.StringIO()
    with (
        redirect_stdout(out),
        mock.patch.object(wiring.herdr, "get_caller_info", return_value={"foreground": {"name": "pi"}}),
        mock.patch.object(wiring.herdr, "detect_herdr_space", return_value=(None, None)),
        mock.patch.object(wiring.herdr, "list_hc_templates", return_value=(["dev"], None)),
    ):
        rc = orchestrator.main(
            [
                "spawn",
                "--role",
                "dev",
                "--cwd",
                str(tmp_path),
                "--prompt",
                "implement feature",
                "--no-session",
                "--dry-run",
                "--json",
            ]
        )
    assert rc == 0
    payload = json.loads(out.getvalue())
    assert payload["cli"] == "pi"
    assert "--no-session" in payload["command"]


def test_wait_cleans_up_review_pointer_on_failure(tmp_path: Path) -> None:
    wiring.configure_default_orchestrator()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    timeout_resp = _cp(stdout=json.dumps({"reason": "timeout"}), returncode=124)

    out = io.StringIO()
    err = io.StringIO()
    with (
        redirect_stdout(out),
        redirect_stderr(err),
        mock.patch.object(
            wiring.herdr,
            "get_caller_info",
            return_value={"address": "t-rev-fail", "labels": {"hm.role": "review"}},
        ),
        mock.patch.object(wiring.herdr, "run_cmd", return_value=timeout_resp),
    ):
        rc = orchestrator.main(
            [
                "wait",
                "--terminal",
                "t-rev-fail",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--timeout",
                "1",
                "--json",
            ]
        )
    assert rc == 1
    assert not (run_dir / ".review-target.t-rev-fail").exists()


def test_upsert_run_index_concurrent_updates_preserve_all_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import concurrent.futures

    index_file = tmp_path / "state" / "index.json"
    monkeypatch.setenv("HM_INDEX_PATH", str(index_file))

    def _worker(idx: int) -> None:
        orchestrator.upsert_run_index(
            task_id=f"task-{idx}",
            run_dir=str(tmp_path / f"run-{idx}"),
            repo=str(tmp_path),
            status="running",
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_worker, range(16)))

    data = json.loads(index_file.read_text(encoding="utf-8"))
    found_ids = {item["task_id"] for item in data["runs"]}
    assert found_ids == {f"task-{i}" for i in range(16)}


def test_soft_archive_hooks_real_bundle_and_case_store_contracts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify soft_register_task / soft_bind_task / soft_archive_task match real CLI contracts without stdout pollution."""
    state_dir = tmp_path / "cases-state"
    cfg_path = _write_config(
        tmp_path,
        {
            "case_store": {
                "rclone_remote": "",
                "state_dir": str(state_dir),
                "with_diff": False,
            },
            "features": {"archive": True},
        },
    )
    monkeypatch.setenv("HM_CONFIG", str(cfg_path))
    monkeypatch.setenv("HM_ARCHIVE", "1")
    monkeypatch.delenv("HM_NO_ARCHIVE", raising=False)

    workdir = tmp_path / "proj"
    run_dir = workdir / ".hm-runs" / "hook-smoke"
    run_dir.mkdir(parents=True)
    (run_dir / "task.md").write_text("# Task: hook-smoke\n", encoding="utf-8")
    (run_dir / "meta.json").write_text(
        json.dumps({"task_id": "hook-smoke", "project": "proj", "scope": "project"}),
        encoding="utf-8",
    )

    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        wiring.soft_register_task(
            task_id="hook-smoke",
            run_dir=run_dir,
            repo_root=workdir,
            project="proj",
            scope="project",
        )
        with mock.patch("hitchmesh.bundle.query_hc_ls", return_value=[]):
            wiring.soft_bind_task(
                task_id="hook-smoke",
                cwd=str(workdir),
                run_dir=run_dir,
            )
            case_id = wiring.soft_archive_task(
                task_id="hook-smoke",
                cwd=str(workdir),
                run_dir=run_dir,
            )

    # None of the soft hooks should leak output onto caller stdout or emit argument/attribute errors.
    assert out.getvalue() == ""
    assert err.getvalue() == ""
    assert (state_dir / "registry.jsonl").is_file()
    assert "hook-smoke" in (state_dir / "registry.jsonl").read_text(encoding="utf-8")
    assert case_id is not None and "hook-smoke" in case_id
    assert (state_dir / "spool" / case_id).is_dir()
