"""Pure pytest contract tests for `hm term`, `config.py`, `paths.py`, and `HerdrError` handling."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from hitchmesh import config, herdr, orchestrator, paths
from hitchmesh.orchestrator import workspace
from hitchmesh.orchestrator.commands import cleanup as cleanup_cmd


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["hc"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


# ---------------------------------------------------------------------------
# 1. `hm term` selector resolution & passthrough
# ---------------------------------------------------------------------------


def test_resolve_selector_task_role_and_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    terminals = {
        "terminals": [
            {
                "address": "t-old",
                "state": "exited",
                "labels": {"hm.task": "demo", "hm.role": "review"},
            },
            {
                "address": "t-live",
                "state": "live",
                "labels": {"hm.task": "demo", "hm.role": "review"},
            },
            {
                "address": "t-w1",
                "state": "live",
                "labels": {"hm.task": "demo", "hm.role": "dev", "hm.worker": "w1"},
            },
            {
                "address": "t-w2",
                "state": "live",
                "labels": {"hm.task": "demo", "hm.role": "dev", "hm.worker": "w2"},
            },
            {
                "address": "t-legacy",
                "state": "live",
                "labels": {"hc.task": "legacy-task", "hc.role": "dev"},
            },
        ]
    }
    monkeypatch.setattr(
        herdr,
        "run_hc",
        lambda args, **_kw: _cp(stdout=json.dumps(terminals), returncode=0),
    )

    # Prefers live terminal when both exited and live match <task>/<role>.
    assert herdr.resolve_selector("demo/review") == "t-live"
    # Disambiguates <task>/<role>/<worker>.
    assert herdr.resolve_selector("demo/dev/w2") == "t-w2"
    # Ambiguous <task>/<role> with multiple live workers raises exit_code=2.
    with pytest.raises(herdr.SelectorError) as amb_exc:
        herdr.resolve_selector("demo/dev")
    assert amb_exc.value.exit_code == 2
    # Legacy hc.* labels are no longer resolved.
    with pytest.raises(herdr.SelectorError) as leg_exc:
        herdr.resolve_selector("legacy-task/dev")
    assert leg_exc.value.exit_code == 1


def test_term_cli_resolves_selector_and_preserves_value_flag_slashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forwarded_calls: list[list[str]] = []

    def fake_run_hc(args, **kwargs):
        forwarded_calls.append(list(args))
        if list(args) == ["ls", "--all", "--json"]:
            payload = {
                "terminals": [
                    {
                        "address": "t-rev-1",
                        "state": "live",
                        "labels": {"hm.task": "auth", "hm.role": "review", "hm.worker": "r1"},
                    }
                ]
            }
            return _cp(stdout=json.dumps(payload), returncode=0)
        return _cp(returncode=0)

    monkeypatch.setattr(herdr, "run_hc", fake_run_hc)

    # Value flag `--output /ready/ok` must NOT be treated as a selector;
    # the real first positional `auth/review/r1` is resolved instead.
    rc = herdr.term_cli(["wait", "--output", "/ready/ok", "auth/review/r1", "--timeout", "10"])
    assert rc == 0
    assert forwarded_calls[-1] == ["wait", "--output", "/ready/ok", "t-rev-1", "--timeout", "10"]

    # Non-selector positional arg passes through verbatim (later args with `/` are untouched).
    forwarded_calls.clear()
    rc2 = herdr.term_cli(["send", "t-direct", "check path /a/b/c"])
    assert rc2 == 0
    assert forwarded_calls == [["send", "t-direct", "check path /a/b/c"]]


def test_term_cli_missing_selector_target_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        herdr,
        "run_hc",
        lambda args, **_kw: _cp(stdout=json.dumps({"terminals": []}), returncode=0),
    )
    err = io.StringIO()
    with redirect_stderr(err):
        rc = herdr.term_cli(["read", "missing-task/dev"])
    assert rc == 1
    assert "no terminal matching selector 'missing-task/dev'" in err.getvalue()


# ---------------------------------------------------------------------------
# 2. `config.py` unified config & shared contract helpers
# ---------------------------------------------------------------------------


def test_config_loads_default_unified_path_and_empty_dict_without_warnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HM_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    cfg_path = tmp_path / "hitchmesh" / "config.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        json.dumps({"orchestrator": {"default_cli": "codex", "no_space": False}}),
        encoding="utf-8",
    )

    sections, src = config.load_unified_config()
    assert src == cfg_path
    assert sections["orchestrator"]["default_cli"] == "codex"
    assert config.load_orchestrator_config() == {"default_cli": "codex", "no_space": False}

    # Empty `{}` unified config emits zero stderr warnings.
    cfg_path.write_text("{}", encoding="utf-8")
    err = io.StringIO()
    with redirect_stderr(err):
        empty_sections, empty_src = config.load_unified_config()
    assert empty_sections == {}
    assert empty_src == cfg_path
    assert err.getvalue() == ""


def test_config_hm_config_missing_raises_exit_code_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing-config.json"
    monkeypatch.setenv("HM_CONFIG", str(missing))

    with pytest.raises(config.ConfigError) as exc_info:
        config.load_unified_config()
    assert exc_info.value.exit_code == 2


def test_load_case_store_config_defaults_file_and_env_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("HM_CONFIG", raising=False)
    for var in (
        "HM_CASES_RCLONE_BIN",
        "HM_CASES_RCLONE_REMOTE",
        "HM_CASES_LEDGER_DIR",
        "HM_CASES_STATE_DIR",
        "HM_CASES_MIRROR_LEDGER",
    ):
        monkeypatch.delenv(var, raising=False)

    # 1. Defaults when no config file exists.
    defaults = config.load_case_store_config()
    assert defaults["rclone_bin"] == "rclone"
    assert defaults["rclone_remote"] == ""
    assert defaults["state_dir"] == str(tmp_path / "data" / "hitchmesh" / "cases")
    assert defaults["mirror_ledger"] is True

    # 2. Config file overrides defaults.
    cfg_file = tmp_path / "cfg" / "hitchmesh" / "config.json"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(
        json.dumps(
            {
                "case_store": {
                    "rclone_bin": "/opt/rclone",
                    "rclone_remote": "gdrive:team-cases",
                    "ledger_dir": "/var/ledger",
                    "mirror_ledger": False,
                }
            }
        ),
        encoding="utf-8",
    )
    from_file = config.load_case_store_config()
    assert from_file["rclone_bin"] == "/opt/rclone"
    assert from_file["rclone_remote"] == "gdrive:team-cases"
    assert from_file["ledger_dir"] == "/var/ledger"
    assert from_file["mirror_ledger"] is False

    # 3. HM_CASES_* env vars override config file.
    monkeypatch.setenv("HM_CASES_RCLONE_BIN", "/usr/local/bin/rclone")
    monkeypatch.setenv("HM_CASES_RCLONE_REMOTE", "s3:override")
    monkeypatch.setenv("HM_CASES_LEDGER_DIR", "/tmp/ledger-override")
    monkeypatch.setenv("HM_CASES_STATE_DIR", "/tmp/state-override")
    monkeypatch.setenv("HM_CASES_MIRROR_LEDGER", "true")
    from_env = config.load_case_store_config()
    assert from_env["rclone_bin"] == "/usr/local/bin/rclone"
    assert from_env["rclone_remote"] == "s3:override"
    assert from_env["ledger_dir"] == "/tmp/ledger-override"
    assert from_env["state_dir"] == "/tmp/state-override"
    assert from_env["mirror_ledger"] is True


def test_get_case_version_info_only_recognizes_hitchmesh() -> None:
    assert config.get_case_version_info({"hitchmesh": {"version": "0.2.0"}}) == {"version": "0.2.0"}
    assert config.get_case_version_info({"hc_subagent": {"version": "0.1.0"}}) == {}
    assert config.get_case_version_info({"hitchmesh": "not-a-dict"}) == {}
    assert config.get_case_version_info(None) == {}


def test_get_label_str_and_parse_env_bool(monkeypatch: pytest.MonkeyPatch) -> None:
    labels = {"hm.task": "t1", "hm.round": 2, "hm.empty": "", "hm.none": None}
    assert config.get_label_str(labels, "hm.task") == "t1"
    assert config.get_label_str(labels, "hm.round") == "2"
    assert config.get_label_str(labels, "hm.empty", "fallback") == "fallback"
    assert config.get_label_str(labels, "hm.none", "fallback") == "fallback"
    assert config.get_label_str(None, "hm.task", "fallback") == "fallback"

    monkeypatch.delenv("HM_TEST_BOOL", raising=False)
    assert config.parse_env_bool("HM_TEST_BOOL") is None

    for val in ("1", "true", "YES", "On"):
        monkeypatch.setenv("HM_TEST_BOOL", val)
        assert config.parse_env_bool("HM_TEST_BOOL") is True

    for val in ("0", "false", "NO", "Off"):
        monkeypatch.setenv("HM_TEST_BOOL", val)
        assert config.parse_env_bool("HM_TEST_BOOL") is False

    monkeypatch.setenv("HM_TEST_BOOL", "maybe")
    err = io.StringIO()
    with redirect_stderr(err):
        assert config.parse_env_bool("HM_TEST_BOOL") is None
    assert "invalid boolean HM_TEST_BOOL='maybe'" in err.getvalue()


# ---------------------------------------------------------------------------
# 3. `paths.py` tmp dir priority, deduplication, and `.hm-runs` lookup
# ---------------------------------------------------------------------------


def test_paths_tmp_runs_root_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HM_TMP_ROOT", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert paths.get_tmp_runs_root() == Path("/tmp/hm-runs")

    xdg_rt = tmp_path / "xdg-runtime"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg_rt))
    assert paths.get_tmp_runs_root() == xdg_rt / "hm-runs"

    hm_tmp = tmp_path / "custom-tmp-runs"
    monkeypatch.setenv("HM_TMP_ROOT", str(hm_tmp))
    assert paths.get_tmp_runs_root() == hm_tmp.resolve()


def test_paths_iter_tmp_runs_roots_deduplicates(tmp_path: Path) -> None:
    primary = tmp_path / "primary"
    sys_tmp = tmp_path / "sys-tmp"
    roots = paths.iter_tmp_runs_roots(primary, system_tmp=sys_tmp)
    assert roots == [primary, sys_tmp / "hm-runs", Path("/tmp/hm-runs")]

    # Deduplicates when primary already points to /tmp/hm-runs.
    deduped = paths.iter_tmp_runs_roots(Path("/tmp/hm-runs"), system_tmp=Path("/tmp"))
    assert len(deduped) == 1
    assert deduped[0].resolve() == Path("/tmp/hm-runs").resolve()


def test_paths_find_existing_project_task_dir_only_recognizes_hm_runs(tmp_path: Path) -> None:
    legacy_dir = tmp_path / ".hc-runs" / "task-a"
    legacy_dir.mkdir(parents=True)
    assert paths.find_existing_project_task_dir(tmp_path, "task-a") is None

    canonical_dir = tmp_path / ".hm-runs" / "task-a"
    canonical_dir.mkdir(parents=True)
    assert paths.find_existing_project_task_dir(tmp_path, "task-a") == canonical_dir


# ---------------------------------------------------------------------------
# 4. Direct `HerdrError` catch paths in orchestrator
# ---------------------------------------------------------------------------


def test_orchestrator_main_catches_herdr_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        herdr,
        "list_task_terminals",
        lambda _task, include_finished=False: (_ for _ in ()).throw(
            herdr.HerdrError("hc binary missing", exit_code=127)
        ),
    )
    err = io.StringIO()
    with redirect_stderr(err):
        rc = orchestrator.main(["status", "--task", "demo"])
    assert rc == 127
    assert "error: hc binary missing" in err.getvalue()


def test_cmd_cleanup_catches_herdr_error_per_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_dir = tmp_path / ".hm-runs" / "demo"
    run_dir.mkdir(parents=True)
    (run_dir / "meta.json").write_text(json.dumps({"task_id": "demo"}), encoding="utf-8")

    monkeypatch.setattr(
        herdr,
        "list_task_terminals",
        lambda _task, include_finished=False: [
            {"address": "t-1", "role": "dev", "state": "live", "parent": "-"},
        ],
    )
    monkeypatch.setattr(
        herdr,
        "kill_terminal",
        lambda _addr: (_ for _ in ()).throw(herdr.HerdrError("kill boom", exit_code=1)),
    )
    monkeypatch.setattr(workspace, "mark_run_index_status", lambda **_kw: None)

    args = argparse.Namespace(
        task="demo",
        workdir=str(tmp_path),
        run_dir=str(run_dir),
        role=None,
        clean_dir=False,
        no_archive=True,
        dry_run=False,
        json=True,
    )
    out = io.StringIO()
    with redirect_stdout(out):
        rc = cleanup_cmd.cmd_cleanup(args)
    assert rc == 1
    payload = json.loads(out.getvalue())
    assert payload["cleaned"] == []
    assert payload["errors"] == ["kill boom"]


def test_scan_run_entries_catches_herdr_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs_root = tmp_path / "runs"
    task_dir = runs_root / "task-err"
    task_dir.mkdir(parents=True)
    (task_dir / "meta.json").write_text(
        json.dumps({"task_id": "task-err", "created_at": "2026-12-31T00:00:00Z"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        herdr,
        "list_all_hc_terminals",
        lambda: (_ for _ in ()).throw(herdr.HerdrError("hc ls failed", exit_code=1)),
    )

    entries, hc_counts, hc_warn = workspace.scan_run_entries(
        workdir=str(tmp_path),
        scope="all",
        runs_root=str(runs_root),
    )
    assert hc_counts is None
    assert hc_warn == "hc ls failed"
    assert len(entries) == 1
    assert entries[0]["task_id"] == "task-err"
    assert entries[0]["state"] == "unknown"
