"""Pure-pytest tests for Stage 3 contract rename and centralized legacy read-compatibility."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from hitchmesh import compat, config, herdr, orchestrator, paths, session


@pytest.fixture(autouse=True)
def _reset_compat_warnings() -> None:
    compat.reset_warnings()


def _clean_env(**overrides: str | None) -> dict[str, str]:
    base = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": overrides.pop("HOME", os.environ.get("HOME", "")),
    }
    for k, v in overrides.items():
        if v is not None:
            base[k] = v
    return base


def test_label_prefers_hm_over_hc() -> None:
    both = {"hm.task": "new-task", "hc.task": "old-task", "hc.role": "review"}
    assert compat.get_label_str(both, compat.LABEL_TASK) == "new-task"
    assert compat.get_label_str(both, compat.LABEL_ROLE) == "review"
    assert compat.get_label(both, compat.LABEL_WORKER, "none") == "none"
    assert compat.has_legacy_label(both) is True
    assert compat.has_legacy_label({"hm.task": "only-new"}) is False


def test_runs_dir_compat_and_tmp_fallback_order(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()

    # Non-Git fallback: XDG_RUNTIME_DIR/hm-runs when HM_TMP_ROOT is unset
    with mock.patch.dict(
        os.environ,
        _clean_env(HOME=str(home), XDG_RUNTIME_DIR=str(runtime_dir)),
        clear=True,
    ):
        assert paths.default_tmp_runs_root() == runtime_dir / "hm-runs"
        assert paths.get_tmp_runs_root() == runtime_dir / "hm-runs"

    # Without XDG_RUNTIME_DIR -> /tmp/hm-runs
    with mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True):
        assert paths.default_tmp_runs_root() == Path("/tmp/hm-runs")

    # HM_TMP_ROOT wins over XDG_RUNTIME_DIR
    custom_tmp = tmp_path / "custom-tmp"
    with mock.patch.dict(
        os.environ,
        _clean_env(
            HOME=str(home),
            XDG_RUNTIME_DIR=str(runtime_dir),
            HM_TMP_ROOT=str(custom_tmp),
        ),
        clear=True,
    ):
        assert paths.get_tmp_runs_root() == custom_tmp.resolve()

    # Legacy HC_SUBAGENT_TMP_ROOT works with one-time deprecation warning
    capsys.readouterr()
    with mock.patch.dict(
        os.environ,
        _clean_env(HOME=str(home), HC_SUBAGENT_TMP_ROOT=str(custom_tmp)),
        clear=True,
    ):
        assert paths.get_tmp_runs_root() == custom_tmp.resolve()
        assert paths.get_tmp_runs_root() == custom_tmp.resolve()
    assert capsys.readouterr().err.count("HC_SUBAGENT_TMP_ROOT") == 1


def test_resolve_existing_task_dir_prefers_hm_runs_and_compat_finds_hc_runs(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    legacy_dir = repo / ".hc-runs" / "task-legacy"
    legacy_dir.mkdir(parents=True)
    found_legacy = compat.find_existing_project_task_dir(repo, "task-legacy")
    assert found_legacy is not None
    assert found_legacy.resolve() == legacy_dir.resolve()

    new_dir = repo / ".hm-runs" / "task-legacy"
    new_dir.mkdir(parents=True)
    resolved_new, scope, _ = orchestrator.resolve_existing_task_dir(
        "task-legacy", workdir=str(repo)
    )
    assert scope == "project"
    assert resolved_new == new_dir.resolve()
    found_new = compat.find_existing_project_task_dir(repo, "task-legacy")
    assert found_new is not None
    assert found_new.resolve() == new_dir.resolve()

    assert compat.is_protected_runs_dirname(".hm-runs") is True
    assert compat.is_protected_runs_dirname(".hc-runs") is True
    with pytest.raises(orchestrator.LauncherError):
        orchestrator.assert_safe_rmtree_target(repo / ".hm-runs")


def test_env_fallback_warns_once_and_prefers_new_var(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with mock.patch.dict(
        os.environ,
        _clean_env(HM_DEFAULT_CLI="codex", HC_DEFAULT_CLI="pi"),
        clear=True,
    ):
        assert compat.get_env("HM_DEFAULT_CLI") == "codex"
    assert capsys.readouterr().err == ""

    with mock.patch.dict(os.environ, _clean_env(HC_DEFAULT_CLI="pi"), clear=True):
        assert compat.get_env("HM_DEFAULT_CLI") == "pi"
        assert compat.get_env("HM_DEFAULT_CLI") == "pi"
    assert capsys.readouterr().err.count("HC_DEFAULT_CLI") == 1


def test_index_compat_resolves_legacy_and_orchestrator_uses_canonical_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state_home = tmp_path / ".local" / "state"
    legacy_index = state_home / "hc-subagent" / "index.json"
    legacy_index.parent.mkdir(parents=True)
    legacy_index.write_text(json.dumps({"runs": []}), encoding="utf-8")
    new_index = state_home / "hitchmesh" / "index.json"
    assert not new_index.exists()

    resolved = compat.resolve_index_read_path(new_index, state_home, explicit=False)
    assert resolved == legacy_index
    assert "legacy index" in capsys.readouterr().err

    with mock.patch.dict(os.environ, _clean_env(HOME=str(tmp_path)), clear=True):
        orchestrator.upsert_run_index(
            task_id="new-task",
            run_dir="/repo/.hm-runs/new-task",
            repo="/repo",
            status="running",
        )
    assert new_index.is_file()
    saved = json.loads(new_index.read_text(encoding="utf-8"))
    assert [r["task_id"] for r in saved["runs"]] == ["new-task"]


def test_session_cache_uses_new_dir_without_legacy_fallback(tmp_path: Path) -> None:
    with mock.patch.dict(os.environ, _clean_env(HOME=str(tmp_path)), clear=True):
        assert session.cache_dir() == tmp_path / ".cache" / "hitchmesh" / "sessions"
    override = tmp_path / "custom-cache"
    with mock.patch.dict(
        os.environ,
        _clean_env(HOME=str(tmp_path), HM_SESSION_CACHE_DIR=str(override)),
        clear=True,
    ):
        assert session.cache_dir() == override


def test_unified_config_and_missing_explicit_exit_2(tmp_path: Path) -> None:
    cfg_path = tmp_path / ".config" / "hitchmesh" / "config.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        json.dumps(
            {
                "orchestrator": {"default_cli": "codex", "no_space": False},
                "case_store": {
                    "rclone_remote": "gdrive:hitchmesh-cases",
                    "with_diff": False,
                },
            }
        ),
        encoding="utf-8",
    )
    with mock.patch.dict(os.environ, _clean_env(HOME=str(tmp_path)), clear=True):
        orch = config.load_orchestrator_config()
        cs = config.load_case_store_config()
    assert orch["default_cli"] == "codex"
    assert orch["no_space"] is False
    assert cs["rclone_remote"] == "gdrive:hitchmesh-cases"
    assert cs["with_diff"] is False

    with pytest.raises(config.ConfigError) as exc_info:
        config.load_orchestrator_config(str(tmp_path / "missing.json"))
    assert exc_info.value.exit_code == 2

    with (
        mock.patch.dict(
            os.environ,
            _clean_env(HOME=str(tmp_path), HM_CONFIG=str(tmp_path / "missing-env.json")),
            clear=True,
        ),
        pytest.raises(config.ConfigError) as env_exc_info,
    ):
        config.load_case_store_config()
    assert env_exc_info.value.exit_code == 2


def test_legacy_single_section_env_config_autowraps_and_warns(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    legacy_orch = tmp_path / "old-orch.json"
    legacy_orch.write_text(json.dumps({"default_cli": "pi"}), encoding="utf-8")

    with mock.patch.dict(
        os.environ,
        _clean_env(HOME=str(tmp_path), HC_SUBAGENT_CONFIG=str(legacy_orch)),
        clear=True,
    ):
        orch = config.load_orchestrator_config()
    err1 = capsys.readouterr().err
    assert orch["default_cli"] == "pi"
    assert "HC_SUBAGENT_CONFIG" in err1
    assert "legacy single-section" in err1

    compat.reset_warnings()
    legacy_cs = tmp_path / "old-cs.json"
    legacy_cs.write_text(json.dumps({"rclone_remote": "local:/cases"}), encoding="utf-8")
    with mock.patch.dict(
        os.environ,
        _clean_env(HOME=str(tmp_path), HC_CASE_STORE_CONFIG=str(legacy_cs)),
        clear=True,
    ):
        cs = config.load_case_store_config()
    err2 = capsys.readouterr().err
    assert cs["rclone_remote"] == "local:/cases"
    assert "HC_CASE_STORE_CONFIG" in err2


def test_legacy_split_default_configs_fallback_with_warning(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old_orch = tmp_path / ".config" / "hc-subagent" / "config.json"
    old_orch.parent.mkdir(parents=True)
    old_orch.write_text(json.dumps({"default_cli": "claude"}), encoding="utf-8")

    old_cs = tmp_path / ".config" / "hc-case-store" / "config.json"
    old_cs.parent.mkdir(parents=True)
    old_cs.write_text(json.dumps({"ledger_dir": "/notes/ledger"}), encoding="utf-8")

    with mock.patch.dict(os.environ, _clean_env(HOME=str(tmp_path)), clear=True):
        orch = config.load_orchestrator_config()
        cs = config.load_case_store_config()
    err = capsys.readouterr().err
    assert orch["default_cli"] == "claude"
    assert cs["ledger_dir"] == "/notes/ledger"
    assert "hc-subagent" in err
    assert "hc-case-store" in err


def test_case_version_prefers_hitchmesh_and_falls_back_to_hc_subagent() -> None:
    assert compat.get_case_version_info(
        {
            "hitchmesh": {"commit": "new123"},
            "hc_subagent": {"commit": "old456"},
        }
    ) == {"commit": "new123"}
    assert compat.get_case_version_info({"hc_subagent": {"commit": "old456"}}) == {
        "commit": "old456"
    }
    assert compat.get_case_version_info({}) == {}


def test_both_legacy_config_env_vars_coexist_without_shadowing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    legacy_orch = tmp_path / "old-orch.json"
    legacy_orch.write_text(json.dumps({"default_cli": "pi"}), encoding="utf-8")
    legacy_cs = tmp_path / "old-cs.json"
    legacy_cs.write_text(json.dumps({"rclone_remote": "local:/cases"}), encoding="utf-8")

    with mock.patch.dict(
        os.environ,
        _clean_env(
            HOME=str(tmp_path),
            HC_SUBAGENT_CONFIG=str(legacy_orch),
            HC_CASE_STORE_CONFIG=str(legacy_cs),
        ),
        clear=True,
    ):
        orch = config.load_orchestrator_config()
        cs = config.load_case_store_config()
    err = capsys.readouterr().err
    assert orch["default_cli"] == "pi"
    assert cs["rclone_remote"] == "local:/cases"
    assert "HC_SUBAGENT_CONFIG" in err
    assert "HC_CASE_STORE_CONFIG" in err


def test_only_hc_case_store_config_does_not_shadow_orchestrator(tmp_path: Path) -> None:
    unified = tmp_path / ".config" / "hitchmesh" / "config.json"
    unified.parent.mkdir(parents=True)
    unified.write_text(json.dumps({"orchestrator": {"default_cli": "codex"}}), encoding="utf-8")
    legacy_cs = tmp_path / "old-cs.json"
    legacy_cs.write_text(
        json.dumps({"rclone_remote": "local:/override-cases"}), encoding="utf-8"
    )

    with mock.patch.dict(
        os.environ,
        _clean_env(HOME=str(tmp_path), HC_CASE_STORE_CONFIG=str(legacy_cs)),
        clear=True,
    ):
        orch = config.load_orchestrator_config()
        cs = config.load_case_store_config()
    assert orch["default_cli"] == "codex"
    assert cs["rclone_remote"] == "local:/override-cases"


def test_single_section_default_fallback_does_not_warn_on_other_legacy_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old_orch = tmp_path / ".config" / "hc-subagent" / "config.json"
    old_orch.parent.mkdir(parents=True)
    old_orch.write_text(json.dumps({"default_cli": "claude"}), encoding="utf-8")

    old_cs = tmp_path / ".config" / "hc-case-store" / "config.json"
    old_cs.parent.mkdir(parents=True)
    old_cs.write_text("{corrupt json", encoding="utf-8")

    with mock.patch.dict(os.environ, _clean_env(HOME=str(tmp_path)), clear=True):
        orch = config.load_orchestrator_config()
    err = capsys.readouterr().err
    assert orch["default_cli"] == "claude"
    assert "hc-subagent" in err
    assert "hc-case-store" not in err


def test_empty_unified_config_does_not_warn_legacy_single_section(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert compat.is_legacy_single_section_config({}) is False
    cfg_path = tmp_path / ".config" / "hitchmesh" / "config.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("{}", encoding="utf-8")

    with mock.patch.dict(os.environ, _clean_env(HOME=str(tmp_path)), clear=True):
        orch = config.load_orchestrator_config()
    assert orch == {}
    assert "legacy single-section" not in capsys.readouterr().err


def test_selector_resolves_hm_and_hc_labels_and_passes_through_non_selectors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_ls = json.dumps(
        {
            "terminals": [
                {
                    "address": "t-hm-dev",
                    "state": "live",
                    "labels": {"hm.task": "auth-fix", "hm.role": "dev"},
                },
                {
                    "address": "t-hc-rev",
                    "state": "live",
                    "labels": {"hc.task": "auth-fix", "hc.role": "review"},
                },
                {
                    "address": "t-worker-a",
                    "state": "live",
                    "labels": {"hm.task": "auth-fix", "hm.role": "worker", "hm.worker": "a"},
                },
            ]
        }
    )
    calls: list[list[str]] = []

    def fake_run_hc(args, **kwargs):
        calls.append(list(args))
        if list(args) == ["ls", "--all", "--json"]:
            return subprocess.CompletedProcess(args, 0, stdout=fake_ls, stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    with mock.patch.object(herdr, "run_hc", side_effect=fake_run_hc):
        assert herdr.term_cli(["send", "auth-fix/dev", "hello"]) == 0
        assert calls[-1] == ["send", "t-hm-dev", "hello"]

        assert herdr.term_cli(["read", "--lines", "50", "auth-fix/review"]) == 0
        assert calls[-1] == ["read", "--lines", "50", "t-hc-rev"]

        assert herdr.term_cli(["get", "auth-fix/worker/a", "--json"]) == 0
        assert calls[-1] == ["get", "t-worker-a", "--json"]

        assert herdr.term_cli(["send", "--if", "idle", "auth-fix/dev", "hi"]) == 0
        assert calls[-1] == ["send", "--if", "idle", "t-hm-dev", "hi"]

        assert herdr.term_cli(["attach", "--history", "100", "auth-fix/dev"]) == 0
        assert calls[-1] == ["attach", "--history", "100", "t-hm-dev"]

        # Value flag containing '/' must not be treated as a selector
        calls.clear()
        assert herdr.term_cli(["wait", "--output", "/ready/ok", "t12"]) == 0
        assert calls == [["wait", "--output", "/ready/ok", "t12"]]

        # Non-selector positional arg passes through verbatim without calling `hc ls`
        calls.clear()
        assert herdr.term_cli(["send", "t99", "path/with/slash"]) == 0
        assert calls == [["send", "t99", "path/with/slash"]]

        # Missing selector fails with exit code 1
        capsys.readouterr()
        rc = herdr.term_cli(["read", "auth-fix/missing"])
        assert rc == 1
        assert "no terminal matching selector" in capsys.readouterr().err
