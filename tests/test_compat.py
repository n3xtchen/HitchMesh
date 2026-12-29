"""Tests for Stage 3 contract rename and centralized legacy read-compatibility."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from hitchmesh import compat, config, herdr, orchestrator, paths, session


def _clean_env(**overrides: str | None) -> dict[str, str]:
    base = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": overrides.pop("HOME", os.environ.get("HOME", "")),
    }
    for k, v in overrides.items():
        if v is not None:
            base[k] = v
    return base


class CompatLabelsAndDirsTests(unittest.TestCase):
    def setUp(self) -> None:
        compat.reset_warnings()

    def test_label_prefers_hm_over_hc(self) -> None:
        both = {"hm.task": "new-task", "hc.task": "old-task", "hc.role": "review"}
        self.assertEqual(compat.get_label_str(both, compat.LABEL_TASK), "new-task")
        self.assertEqual(compat.get_label_str(both, compat.LABEL_ROLE), "review")
        self.assertEqual(compat.get_label(both, compat.LABEL_WORKER, "none"), "none")
        self.assertTrue(compat.has_legacy_label(both))
        self.assertFalse(compat.has_legacy_label({"hm.task": "only-new"}))

    def test_runs_dir_compat_and_tmp_fallback_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            runtime_dir = root / "runtime"
            runtime_dir.mkdir()

            # Non-Git fallback: XDG_RUNTIME_DIR/hm-runs when HM_TMP_ROOT is unset
            with mock.patch.dict(os.environ, _clean_env(HOME=str(home), XDG_RUNTIME_DIR=str(runtime_dir)), clear=True):
                self.assertEqual(paths.default_tmp_runs_root(), runtime_dir / "hm-runs")
                self.assertEqual(paths.get_tmp_runs_root(), runtime_dir / "hm-runs")

            # Without XDG_RUNTIME_DIR -> /tmp/hm-runs
            with mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True):
                self.assertEqual(paths.default_tmp_runs_root(), Path("/tmp/hm-runs"))

            # HM_TMP_ROOT wins over XDG_RUNTIME_DIR
            custom_tmp = root / "custom-tmp"
            with mock.patch.dict(
                os.environ,
                _clean_env(HOME=str(home), XDG_RUNTIME_DIR=str(runtime_dir), HM_TMP_ROOT=str(custom_tmp)),
                clear=True,
            ):
                self.assertEqual(paths.get_tmp_runs_root(), custom_tmp.resolve())

            # Legacy HC_SUBAGENT_TMP_ROOT works with one-time deprecation warning
            stderr_buf = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    _clean_env(HOME=str(home), HC_SUBAGENT_TMP_ROOT=str(custom_tmp)),
                    clear=True,
                ),
                contextlib.redirect_stderr(stderr_buf),
            ):
                self.assertEqual(paths.get_tmp_runs_root(), custom_tmp.resolve())
                self.assertEqual(paths.get_tmp_runs_root(), custom_tmp.resolve())
            self.assertEqual(stderr_buf.getvalue().count("HC_SUBAGENT_TMP_ROOT"), 1)

    def test_resolve_existing_task_dir_prefers_hm_runs_falls_back_to_hc_runs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)

            legacy_dir = repo / ".hc-runs" / "task-legacy"
            legacy_dir.mkdir(parents=True)
            resolved, scope, _ = orchestrator.resolve_existing_task_dir("task-legacy", workdir=str(repo))
            self.assertEqual(scope, "project")
            self.assertEqual(resolved, legacy_dir.resolve())

            new_dir = repo / ".hm-runs" / "task-legacy"
            new_dir.mkdir(parents=True)
            resolved_new, _, _ = orchestrator.resolve_existing_task_dir("task-legacy", workdir=str(repo))
            self.assertEqual(resolved_new, new_dir.resolve())

            self.assertTrue(compat.is_protected_runs_dirname(".hm-runs"))
            self.assertTrue(compat.is_protected_runs_dirname(".hc-runs"))
            with self.assertRaises(orchestrator.LauncherError):
                orchestrator.assert_safe_rmtree_target(repo / ".hm-runs")
            with self.assertRaises(orchestrator.LauncherError):
                orchestrator.assert_safe_rmtree_target(repo / ".hc-runs")


class CompatEnvAndIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        compat.reset_warnings()

    def test_env_fallback_warns_once_and_prefers_new_var(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.dict(
                os.environ,
                _clean_env(HM_DEFAULT_CLI="codex", HC_DEFAULT_CLI="pi"),
                clear=True,
            ),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(compat.get_env("HM_DEFAULT_CLI"), "codex")
        self.assertEqual(err.getvalue(), "")

        err = io.StringIO()
        with (
            mock.patch.dict(os.environ, _clean_env(HC_DEFAULT_CLI="pi"), clear=True),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(compat.get_env("HM_DEFAULT_CLI"), "pi")
            self.assertEqual(compat.get_env("HM_DEFAULT_CLI"), "pi")
        self.assertEqual(err.getvalue().count("HC_DEFAULT_CLI"), 1)

    def test_index_reads_legacy_and_writes_new_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            legacy_index = home / ".local" / "state" / "hc-subagent" / "index.json"
            legacy_index.parent.mkdir(parents=True)
            legacy_index.write_text(
                json.dumps(
                    {
                        "runs": [
                            {
                                "task_id": "old-task",
                                "repo": "/repo",
                                "run_dir": "/repo/.hc-runs/old-task",
                                "status": "running",
                                "created_at": "2026-12-01T00:00:00Z",
                                "updated_at": "2026-12-01T00:00:00Z",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            new_index = home / ".local" / "state" / "hitchmesh" / "index.json"
            self.assertFalse(new_index.exists())

            err = io.StringIO()
            with (
                mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True),
                contextlib.redirect_stderr(err),
            ):
                orchestrator.upsert_run_index(
                    task_id="new-task",
                    run_dir="/repo/.hm-runs/new-task",
                    repo="/repo",
                    status="running",
                )
            self.assertTrue(new_index.is_file())
            self.assertIn("legacy index", err.getvalue())
            saved = json.loads(new_index.read_text(encoding="utf-8"))
            task_ids = [r["task_id"] for r in saved["runs"]]
            self.assertEqual(task_ids, ["old-task", "new-task"])

    def test_session_cache_uses_new_dir_without_legacy_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            with mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True):
                self.assertEqual(
                    session.cache_dir(),
                    home / ".cache" / "hitchmesh" / "sessions",
                )
            override = home / "custom-cache"
            with mock.patch.dict(
                os.environ,
                _clean_env(HOME=str(home), HM_SESSION_CACHE_DIR=str(override)),
                clear=True,
            ):
                self.assertEqual(session.cache_dir(), override)


class CompatConfigAndCaseVersionTests(unittest.TestCase):
    def setUp(self) -> None:
        compat.reset_warnings()

    def test_unified_config_and_missing_explicit_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cfg_path = home / ".config" / "hitchmesh" / "config.json"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(
                json.dumps(
                    {
                        "orchestrator": {"default_cli": "codex", "no_space": False},
                        "case_store": {"rclone_remote": "gdrive:hitchmesh-cases", "with_diff": False},
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True):
                orch = config.load_orchestrator_config()
                cs = config.load_case_store_config()
            self.assertEqual(orch["default_cli"], "codex")
            self.assertFalse(orch["no_space"])
            self.assertEqual(cs["rclone_remote"], "gdrive:hitchmesh-cases")
            self.assertFalse(cs["with_diff"])

            with self.assertRaises(config.ConfigError) as ctx:
                config.load_orchestrator_config(str(home / "missing.json"))
            self.assertEqual(ctx.exception.exit_code, 2)

            with (
                mock.patch.dict(
                    os.environ,
                    _clean_env(HOME=str(home), HM_CONFIG=str(home / "missing-env.json")),
                    clear=True,
                ),
                self.assertRaises(config.ConfigError) as env_ctx,
            ):
                config.load_case_store_config()
            self.assertEqual(env_ctx.exception.exit_code, 2)

    def test_legacy_single_section_env_config_autowraps_and_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            legacy_orch = home / "old-orch.json"
            legacy_orch.write_text(json.dumps({"default_cli": "pi"}), encoding="utf-8")

            err = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    _clean_env(HOME=str(home), HC_SUBAGENT_CONFIG=str(legacy_orch)),
                    clear=True,
                ),
                contextlib.redirect_stderr(err),
            ):
                orch = config.load_orchestrator_config()
            self.assertEqual(orch["default_cli"], "pi")
            self.assertIn("HC_SUBAGENT_CONFIG", err.getvalue())
            self.assertIn("legacy single-section", err.getvalue())

            compat.reset_warnings()
            legacy_cs = home / "old-cs.json"
            legacy_cs.write_text(json.dumps({"rclone_remote": "local:/cases"}), encoding="utf-8")
            err = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    _clean_env(HOME=str(home), HC_CASE_STORE_CONFIG=str(legacy_cs)),
                    clear=True,
                ),
                contextlib.redirect_stderr(err),
            ):
                cs = config.load_case_store_config()
            self.assertEqual(cs["rclone_remote"], "local:/cases")
            self.assertIn("HC_CASE_STORE_CONFIG", err.getvalue())

    def test_legacy_split_default_configs_fallback_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            old_orch = home / ".config" / "hc-subagent" / "config.json"
            old_orch.parent.mkdir(parents=True)
            old_orch.write_text(json.dumps({"default_cli": "claude"}), encoding="utf-8")

            old_cs = home / ".config" / "hc-case-store" / "config.json"
            old_cs.parent.mkdir(parents=True)
            old_cs.write_text(json.dumps({"ledger_dir": "/notes/ledger"}), encoding="utf-8")

            err = io.StringIO()
            with (
                mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True),
                contextlib.redirect_stderr(err),
            ):
                orch = config.load_orchestrator_config()
                cs = config.load_case_store_config()
            self.assertEqual(orch["default_cli"], "claude")
            self.assertEqual(cs["ledger_dir"], "/notes/ledger")
            self.assertIn("hc-subagent", err.getvalue())
            self.assertIn("hc-case-store", err.getvalue())

    def test_case_version_prefers_hitchmesh_and_falls_back_to_hc_subagent(self) -> None:
        self.assertEqual(
            compat.get_case_version_info(
                {
                    "hitchmesh": {"commit": "new123"},
                    "hc_subagent": {"commit": "old456"},
                }
            ),
            {"commit": "new123"},
        )
        self.assertEqual(
            compat.get_case_version_info({"hc_subagent": {"commit": "old456"}}),
            {"commit": "old456"},
        )
        self.assertEqual(compat.get_case_version_info({}), {})

    def test_both_legacy_config_env_vars_coexist_without_shadowing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            legacy_orch = home / "old-orch.json"
            legacy_orch.write_text(json.dumps({"default_cli": "pi"}), encoding="utf-8")
            legacy_cs = home / "old-cs.json"
            legacy_cs.write_text(json.dumps({"rclone_remote": "local:/cases"}), encoding="utf-8")

            err = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    _clean_env(
                        HOME=str(home),
                        HC_SUBAGENT_CONFIG=str(legacy_orch),
                        HC_CASE_STORE_CONFIG=str(legacy_cs),
                    ),
                    clear=True,
                ),
                contextlib.redirect_stderr(err),
            ):
                orch = config.load_orchestrator_config()
                cs = config.load_case_store_config()
            self.assertEqual(orch["default_cli"], "pi")
            self.assertEqual(cs["rclone_remote"], "local:/cases")
            self.assertIn("HC_SUBAGENT_CONFIG", err.getvalue())
            self.assertIn("HC_CASE_STORE_CONFIG", err.getvalue())

    def test_only_hc_case_store_config_does_not_shadow_orchestrator(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            unified = home / ".config" / "hitchmesh" / "config.json"
            unified.parent.mkdir(parents=True)
            unified.write_text(json.dumps({"orchestrator": {"default_cli": "codex"}}), encoding="utf-8")
            legacy_cs = home / "old-cs.json"
            legacy_cs.write_text(json.dumps({"rclone_remote": "local:/override-cases"}), encoding="utf-8")

            err = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    _clean_env(HOME=str(home), HC_CASE_STORE_CONFIG=str(legacy_cs)),
                    clear=True,
                ),
                contextlib.redirect_stderr(err),
            ):
                orch = config.load_orchestrator_config()
                cs = config.load_case_store_config()
            self.assertEqual(orch["default_cli"], "codex")
            self.assertEqual(cs["rclone_remote"], "local:/override-cases")

    def test_single_section_default_fallback_does_not_warn_on_other_legacy_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            old_orch = home / ".config" / "hc-subagent" / "config.json"
            old_orch.parent.mkdir(parents=True)
            old_orch.write_text(json.dumps({"default_cli": "claude"}), encoding="utf-8")

            old_cs = home / ".config" / "hc-case-store" / "config.json"
            old_cs.parent.mkdir(parents=True)
            old_cs.write_text("{corrupt json", encoding="utf-8")

            err = io.StringIO()
            with (
                mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True),
                contextlib.redirect_stderr(err),
            ):
                orch = config.load_orchestrator_config()
            self.assertEqual(orch["default_cli"], "claude")
            self.assertIn("hc-subagent", err.getvalue())
            self.assertNotIn("hc-case-store", err.getvalue())

    def test_empty_unified_config_does_not_warn_legacy_single_section(self) -> None:
        self.assertFalse(compat.is_legacy_single_section_config({}))
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cfg_path = home / ".config" / "hitchmesh" / "config.json"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text("{}", encoding="utf-8")

            err = io.StringIO()
            with (
                mock.patch.dict(os.environ, _clean_env(HOME=str(home)), clear=True),
                contextlib.redirect_stderr(err),
            ):
                orch = config.load_orchestrator_config()
            self.assertEqual(orch, {})
            self.assertNotIn("legacy single-section", err.getvalue())


class HerdrTermSelectorTests(unittest.TestCase):
    def test_selector_resolves_hm_and_hc_labels_and_passes_through_non_selectors(self) -> None:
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
            self.assertEqual(herdr.term_cli(["send", "auth-fix/dev", "hello"]), 0)
            self.assertEqual(calls[-1], ["send", "t-hm-dev", "hello"])

            self.assertEqual(herdr.term_cli(["read", "--lines", "50", "auth-fix/review"]), 0)
            self.assertEqual(calls[-1], ["read", "--lines", "50", "t-hc-rev"])

            self.assertEqual(herdr.term_cli(["get", "auth-fix/worker/a", "--json"]), 0)
            self.assertEqual(calls[-1], ["get", "t-worker-a", "--json"])

            self.assertEqual(herdr.term_cli(["send", "--if", "idle", "auth-fix/dev", "hi"]), 0)
            self.assertEqual(calls[-1], ["send", "--if", "idle", "t-hm-dev", "hi"])

            self.assertEqual(herdr.term_cli(["attach", "--history", "100", "auth-fix/dev"]), 0)
            self.assertEqual(calls[-1], ["attach", "--history", "100", "t-hm-dev"])

            # Value flag containing '/' must not be treated as a selector
            calls.clear()
            self.assertEqual(herdr.term_cli(["wait", "--output", "/ready/ok", "t12"]), 0)
            self.assertEqual(calls, [["wait", "--output", "/ready/ok", "t12"]])

            # Non-selector positional arg passes through verbatim without calling `hc ls`
            calls.clear()
            self.assertEqual(herdr.term_cli(["send", "t99", "path/with/slash"]), 0)
            self.assertEqual(calls, [["send", "t99", "path/with/slash"]])

            # Missing selector fails with exit code 1
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = herdr.term_cli(["read", "auth-fix/missing"])
            self.assertEqual(rc, 1)
            self.assertIn("no terminal matching selector", err.getvalue())


if __name__ == "__main__":
    unittest.main()
