"""Unit tests for HitchMesh ops modules (install, uninstall, doctor, migrate)."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from hitchmesh import cli, paths
from hitchmesh.ops import doctor, install, migrate


class TestOps(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="hm-ops-test-")
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.home / ".config"),
                "XDG_STATE_HOME": str(self.home / ".local" / "state"),
                "XDG_CACHE_HOME": str(self.home / ".cache"),
                "XDG_DATA_HOME": str(self.home / ".local" / "share"),
                "HM_BIN_DIR": str(self.home / ".local" / "bin"),
                "HM_HOOKS_CONFIG": str(self.home / ".gemini" / "config" / "hooks.json"),
                "HM_HOOKS_DIR": str(self.home / ".gemini" / "config" / "hooks"),
                "HM_PI_EXT_DIR": str(self.home / ".pi" / "agent" / "extensions"),
            },
            clear=False,
        )
        self.env_patch.start()
        # Strip inherited env vars that could interfere with isolated doctor/config tests.
        os.environ.pop("HM_CONFIG", None)
        for old_name in (
            "HC_SUBAGENT_CONFIG",
            "HC_CASE_STORE_CONFIG",
            "HC_SUBAGENT_INDEX_PATH",
            "HC_SUBAGENT_RUN_DIR",
            "HC_SUBAGENT_RUNS_ROOT",
            "HC_SUBAGENT_TMP_ROOT",
            "HC_SUBAGENT_NO_SPACE",
            "HC_SUBAGENT_NO_ARCHIVE",
            "HC_CALLER_CLI",
            "HC_DEFAULT_CLI",
            "HC_SESSION_CACHE_DIR",
            "HC_SESSION_AGENT_PID",
            "HC_SESSION_BIN_DIR",
            "HC_SESSION_HOOKS_CONFIG",
            "HC_SESSION_HOOKS_DIR",
            "HC_SESSION_PI_EXT_DIR",
            "HC_CASES_RCLONE_BIN",
            "HC_CASES_RCLONE_REMOTE",
            "HC_CASES_LEDGER_DIR",
            "HC_CASES_STATE_DIR",
            "HC_CASES_MIRROR_LEDGER",
        ):
            os.environ.pop(old_name, None)

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def _make_fake_hc(self, output: str = "[]") -> tuple[Path, Path]:
        fake_bin = Path(self.tmp.name) / f"fake-hc-{abs(hash(output)) % 10000}"
        fake_bin.mkdir(exist_ok=True)
        fake_hc = fake_bin / "hc"
        fake_hc.write_text(f"#!/bin/sh\nprintf '%s\\n' '{output}'\n", encoding="utf-8")
        fake_hc.chmod(0o755)
        return fake_bin, fake_hc

    def test_install_dry_run_makes_no_changes(self) -> None:
        lines: list[str] = []
        rc = install.run_install(dry_run=True, out=lines.append)
        self.assertEqual(rc, 0)
        self.assertTrue(any("[dry-run]" in line for line in lines))
        self.assertFalse((self.home / ".local" / "bin" / "hm").exists())
        self.assertFalse((self.home / ".gemini" / "config" / "hooks.json").exists())
        self.assertFalse((self.home / ".config" / "herdr-app" / "mods" / "hitchmesh-handoff").exists())
        self.assertFalse((self.home / ".agents" / "skills" / "hitchmesh").exists())

    def test_install_and_uninstall_idempotent_and_safe(self) -> None:
        # Install twice (idempotent).
        self.assertEqual(install.run_install(out=lambda _s: None), 0)
        self.assertEqual(install.run_install(out=lambda _s: None), 0)

        bin_hm = self.home / ".local" / "bin" / "hm"
        bin_hitchmesh = self.home / ".local" / "bin" / "hitchmesh"
        expected_bin = (paths.REPO_ROOT / "bin" / "hm").resolve()
        self.assertTrue(bin_hm.is_symlink())
        self.assertEqual(bin_hm.resolve(), expected_bin)
        self.assertEqual(bin_hitchmesh.resolve(), expected_bin)

        agy_hook = self.home / ".gemini" / "config" / "hooks" / "hm-session-agy.sh"
        pi_ext = self.home / ".pi" / "agent" / "extensions" / "hm-session.ts"
        hooks_cfg = self.home / ".gemini" / "config" / "hooks.json"
        self.assertTrue(agy_hook.is_file())
        self.assertTrue(stat.S_IMODE(agy_hook.stat().st_mode) & stat.S_IXUSR)
        self.assertTrue(pi_ext.is_file())
        hooks_data = json.loads(hooks_cfg.read_text(encoding="utf-8"))
        self.assertIn("hitchmesh-session", hooks_data)
        self.assertIn("SessionStart", hooks_data["hitchmesh-session"])
        self.assertIn("PreInvocation", hooks_data["hitchmesh-session"])
        self.assertIn("Stop", hooks_data["hitchmesh-session"])

        mod_link = self.home / ".config" / "herdr-app" / "mods" / "hitchmesh-handoff"
        skill_hm = self.home / ".agents" / "skills" / "hitchmesh"
        skill_retro = self.home / ".agents" / "skills" / "task-retro"
        self.assertTrue(mod_link.is_symlink())
        self.assertEqual(mod_link.resolve(), (paths.REPO_ROOT / "mods" / "hitchmesh-handoff").resolve())
        self.assertEqual(skill_hm.resolve(), (paths.REPO_ROOT / "skills" / "hitchmesh").resolve())
        self.assertEqual(skill_retro.resolve(), (paths.REPO_ROOT / "skills" / "task-retro").resolve())

        # Doctor passes with both HM_BIN_DIR and fake hc on PATH.
        fake_bin, fake_hc = self._make_fake_hc("[]")
        with mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.home / '.local' / 'bin'}:{fake_bin}",
                "HC_BIN": str(fake_hc),
            },
        ):
            buf = io.StringIO()
            doc_rc = doctor.run_doctor(as_json=True, stream=buf)
        self.assertEqual(doc_rc, 0, buf.getvalue())
        doc_payload = json.loads(buf.getvalue())
        self.assertTrue(doc_payload["ok"])

        # Uninstall twice (idempotent).
        self.assertEqual(install.run_uninstall(out=lambda _s: None), 0)
        self.assertEqual(install.run_uninstall(out=lambda _s: None), 0)
        self.assertFalse(bin_hm.exists())
        self.assertFalse(agy_hook.exists())
        self.assertFalse(pi_ext.exists())
        self.assertFalse(mod_link.exists())
        self.assertFalse(skill_hm.exists())
        self.assertFalse(skill_retro.exists())
        self.assertNotIn("hitchmesh-session", json.loads(hooks_cfg.read_text(encoding="utf-8")))

    def test_install_refuses_to_overwrite_non_symlink(self) -> None:
        target = self.home / ".local" / "bin" / "hm"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("custom script", encoding="utf-8")

        with self.assertRaises(install.OpsError):
            install.run_install(["cli"], out=lambda _s: None)
        self.assertEqual(target.read_text(encoding="utf-8"), "custom script")

    def test_install_preflight_prevents_partial_install_on_hooks_error(self) -> None:
        hooks_cfg = self.home / ".gemini" / "config" / "hooks.json"
        hooks_cfg.parent.mkdir(parents=True, exist_ok=True)
        hooks_cfg.write_bytes(b"\xff\xfeinvalid-utf8")

        with self.assertRaises(install.OpsError):
            install.run_install(None, out=lambda _s: None)
        self.assertFalse((self.home / ".local" / "bin" / "hm").exists())
        self.assertFalse((self.home / ".config" / "herdr-app" / "mods" / "hitchmesh-handoff").exists())

    def test_uninstall_refuses_to_remove_external_symlink(self) -> None:
        external = Path(self.tmp.name) / "my-task-retro"
        external.mkdir()
        skill_dst = self.home / ".agents" / "skills" / "task-retro"
        skill_dst.parent.mkdir(parents=True, exist_ok=True)
        skill_dst.symlink_to(external)

        with self.assertRaises(install.OpsError):
            install.run_uninstall(["skills"], out=lambda _s: None)
        self.assertTrue(skill_dst.is_symlink())
        self.assertEqual(skill_dst.resolve(), external.resolve())

    def test_install_unknown_component_returns_2(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = cli.main(["install", "nonexistent"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown component", err.getvalue())

    def test_doctor_catches_path_shadowing_bad_hooks_bad_hc_and_config(self) -> None:
        install.run_install(out=lambda _s: None)
        # Corrupt hooks group command to point at wrong path.
        hooks_cfg = self.home / ".gemini" / "config" / "hooks.json"
        data = json.loads(hooks_cfg.read_text(encoding="utf-8"))
        data["hitchmesh-session"] = {"SessionStart": [{"type": "command", "command": "echo wrong"}]}
        data["hc-session"] = {"PreInvocation": []}
        hooks_cfg.write_text(json.dumps(data), encoding="utf-8")

        # Add legacy CLI leftover.
        legacy_cli = self.home / ".local" / "bin" / "hc-session"
        legacy_cli.symlink_to("/bin/true")

        # Point HM_CONFIG at a broken symlink.
        broken_cfg = self.home / "broken-config.json"
        broken_cfg.symlink_to(self.home / "does-not-exist.json")

        with mock.patch.dict(
            os.environ,
            {
                "PATH": "",
                "HC_BIN": "/nonexistent/hc",
                "HM_CONFIG": str(broken_cfg),
                "HC_SUBAGENT_NO_SPACE": "1",
            },
        ):
            buf = io.StringIO()
            rc = doctor.run_doctor(as_json=True, stream=buf)
        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue())
        by_name = {c["name"]: c for c in payload["checks"]}
        self.assertEqual(by_name["cli:hm"]["status"], "fail")
        self.assertEqual(by_name["herdr-core"]["status"], "fail")
        self.assertEqual(by_name["hooks.json:group"]["status"], "fail")
        self.assertEqual(by_name["legacy:cli"]["status"], "fail")
        self.assertEqual(by_name["legacy:hooks.json"]["status"], "fail")
        self.assertEqual(by_name["config"]["status"], "fail")
        self.assertEqual(by_name["legacy:env"]["status"], "warn")

    def test_doctor_detects_legacy_hc_cases_env_vars(self) -> None:
        install.run_install(out=lambda _s: None)
        fake_bin, fake_hc = self._make_fake_hc("[]")
        legacy_cases_vars = {
            "HC_CASES_RCLONE_BIN": "/usr/bin/rclone",
            "HC_CASES_RCLONE_REMOTE": "gdrive:old-cases",
            "HC_CASES_LEDGER_DIR": "/tmp/ledger",
            "HC_CASES_STATE_DIR": "/tmp/state",
            "HC_CASES_MIRROR_LEDGER": "1",
        }
        with mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.home / '.local' / 'bin'}:{fake_bin}",
                "HC_BIN": str(fake_hc),
                **legacy_cases_vars,
            },
        ):
            buf = io.StringIO()
            rc = doctor.run_doctor(as_json=True, stream=buf)
        self.assertEqual(rc, 0, buf.getvalue())
        payload = json.loads(buf.getvalue())
        by_name = {c["name"]: c for c in payload["checks"]}
        self.assertIn("legacy:env", by_name)
        self.assertEqual(by_name["legacy:env"]["status"], "warn")
        detail = by_name["legacy:env"]["detail"]
        for old_name, new_name in (
            ("HC_CASES_RCLONE_BIN", "HM_CASES_RCLONE_BIN"),
            ("HC_CASES_RCLONE_REMOTE", "HM_CASES_RCLONE_REMOTE"),
            ("HC_CASES_LEDGER_DIR", "HM_CASES_LEDGER_DIR"),
            ("HC_CASES_STATE_DIR", "HM_CASES_STATE_DIR"),
            ("HC_CASES_MIRROR_LEDGER", "HM_CASES_MIRROR_LEDGER"),
        ):
            self.assertIn(f"{old_name} -> {new_name}", detail)

    def test_doctor_handles_non_list_hc_ls_json(self) -> None:
        install.run_install(out=lambda _s: None)
        fake_bin, fake_hc = self._make_fake_hc("null")
        with mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.home / '.local' / 'bin'}:{fake_bin}",
                "HC_BIN": str(fake_hc),
            },
        ):
            buf = io.StringIO()
            rc = doctor.run_doctor(as_json=True, stream=buf)
        self.assertEqual(rc, 0, buf.getvalue())

    def test_rollback_rejects_path_traversal_and_supports_dry_run(self) -> None:
        for bad_id in ("../evil", "../../etc/passwd", "/tmp/evil", "..", "."):
            with self.assertRaises(migrate.MigrateError):
                migrate.run_rollback(bad_id, out=lambda _s: None)

        # Create a minimal valid backup and verify --rollback --dry-run is read-only.
        backup_dir = migrate.backups_root() / "20260101000000"
        backup_dir.mkdir(parents=True)
        dummy_target = self.home / "dummy.txt"
        dummy_target.write_text("new", encoding="utf-8")
        bak_file = backup_dir / "files" / "dummy.txt"
        bak_file.parent.mkdir(parents=True)
        bak_file.write_text("old", encoding="utf-8")
        manifest = {
            "backup_id": "20260101000000",
            "files_backed_up": [{"original": str(dummy_target), "backup": "files/dummy.txt"}],
            "symlinks_removed": [],
        }
        (backup_dir / migrate.MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")

        lines: list[str] = []
        rc = migrate.run_migrate(rollback_id="20260101000000", dry_run=True, out=lines.append)
        self.assertEqual(rc, 0)
        self.assertEqual(dummy_target.read_text(encoding="utf-8"), "new")
        self.assertTrue(any("[dry-run]" in line for line in lines))

    def test_migrate_dry_run_migrate_idempotent_and_full_rollback(self) -> None:
        # Prepare legacy hc-* environment including task-retro symlink & global gitignore.
        old_cli = self.home / ".local" / "bin" / "hc-session"
        old_cli.parent.mkdir(parents=True, exist_ok=True)
        old_cli.symlink_to("/usr/bin/true")

        old_agy_hook = self.home / ".gemini" / "config" / "hooks" / "hc-session-agy.sh"
        old_agy_hook.parent.mkdir(parents=True, exist_ok=True)
        old_agy_hook.write_text("#!/bin/sh\n# old\n", encoding="utf-8")
        old_agy_hook.chmod(0o755)

        hooks_cfg = self.home / ".gemini" / "config" / "hooks.json"
        hooks_cfg.write_text(
            json.dumps(
                {
                    "other-group": {"SessionStart": []},
                    "hc-session": {"PreInvocation": [{"type": "command", "command": "old"}]},
                }
            ),
            encoding="utf-8",
        )

        old_pi_ext = self.home / ".pi" / "agent" / "extensions" / "hc-session.ts"
        old_pi_ext.parent.mkdir(parents=True, exist_ok=True)
        old_pi_ext.write_text("// old pi ext\n", encoding="utf-8")

        old_mod = self.home / ".config" / "herdr-app" / "mods" / "subagent-handoff"
        old_mod.parent.mkdir(parents=True, exist_ok=True)
        old_mod.symlink_to("/tmp/old-mod")

        old_skill = self.home / ".agents" / "skills" / "hc-subagent"
        old_skill.parent.mkdir(parents=True, exist_ok=True)
        old_skill.symlink_to("/tmp/old-skill")

        external_retro = Path(self.tmp.name) / "old-task-retro"
        external_retro.mkdir()
        task_retro_link = self.home / ".agents" / "skills" / "task-retro"
        task_retro_link.symlink_to(external_retro)

        old_orch_cfg = self.home / ".config" / "hc-subagent" / "config.json"
        old_orch_cfg.parent.mkdir(parents=True, exist_ok=True)
        old_orch_cfg.write_text(json.dumps({"default_cli": "pi", "no_space": False}), encoding="utf-8")

        old_cs_cfg = self.home / ".config" / "hc-case-store" / "config.json"
        old_cs_cfg.parent.mkdir(parents=True, exist_ok=True)
        old_cs_cfg.write_text(
            json.dumps(
                {
                    "rclone_remote": "gdrive:old-cases",
                    "state_dir": str(self.home / ".local" / "share" / "hc-cases"),
                }
            ),
            encoding="utf-8",
        )

        old_idx = self.home / ".local" / "state" / "hc-subagent" / "index.json"
        old_idx.parent.mkdir(parents=True, exist_ok=True)
        old_idx.write_text(json.dumps({"tasks": {"t1": {}}}), encoding="utf-8")

        old_case_file = self.home / ".local" / "share" / "hc-cases" / "ledger.jsonl"
        old_case_file.parent.mkdir(parents=True, exist_ok=True)
        old_case_file.write_text('{"id":"c1"}\n', encoding="utf-8")

        global_gi = self.home / ".gitignore_global"
        global_gi.write_text(".DS_Store", encoding="utf-8")  # intentionally no trailing newline

        # 1. Dry-run creates no backup dir and touches no files.
        dry_lines: list[str] = []
        with mock.patch.object(migrate, "_read_global_gitignore", return_value=global_gi):
            rc_dry = migrate.run_migrate(from_hc=True, dry_run=True, out=dry_lines.append)
        self.assertEqual(rc_dry, 0)
        self.assertFalse(migrate.backups_root().exists())
        self.assertTrue(old_cli.is_symlink())
        self.assertIn("hc-session", json.loads(hooks_cfg.read_text(encoding="utf-8")))
        self.assertFalse(paths.default_config_path().exists())

        # 2. Full migrate with fake hc & bin_dir on PATH.
        fake_bin, fake_hc = self._make_fake_hc("[]")
        mig_lines: list[str] = []
        with mock.patch.object(migrate, "_read_global_gitignore", return_value=global_gi), \
             mock.patch.dict(
                 os.environ,
                 {
                     "PATH": f"{self.home / '.local' / 'bin'}:{fake_bin}",
                     "HC_BIN": str(fake_hc),
                 },
             ):
            rc_mig = migrate.run_migrate(from_hc=True, dry_run=False, out=mig_lines.append)
        self.assertEqual(rc_mig, 0, "\n".join(mig_lines))

        # Verify state_dir hint emitted and backup-id recorded.
        self.assertTrue(any("state_dir" in line for line in mig_lines))
        backup_line = next(line for line in mig_lines if line.startswith("[migrate:backup] backup-id="))
        backup_id = backup_line.split("backup-id=")[1].split()[0]

        # Legacy install points removed, new ones installed, gitignore updated safely.
        self.assertFalse(old_cli.exists() or old_cli.is_symlink())
        self.assertFalse(old_agy_hook.exists())
        self.assertFalse(old_pi_ext.exists())
        self.assertFalse(old_mod.exists() or old_mod.is_symlink())
        self.assertFalse(old_skill.exists() or old_skill.is_symlink())
        self.assertEqual(task_retro_link.resolve(), (paths.REPO_ROOT / "skills" / "task-retro").resolve())
        self.assertEqual(global_gi.read_text(encoding="utf-8"), ".DS_Store\n.hm-runs/\n")

        # Data migrated AND sources preserved.
        new_cfg = json.loads(paths.default_config_path().read_text(encoding="utf-8"))
        self.assertEqual(new_cfg["orchestrator"]["default_cli"], "pi")
        self.assertEqual(new_cfg["case_store"]["rclone_remote"], "gdrive:old-cases")
        self.assertTrue(old_orch_cfg.is_file())
        self.assertTrue(old_cs_cfg.is_file())
        self.assertTrue(paths.default_index_path().is_file())
        self.assertTrue(old_idx.is_file())
        self.assertTrue((paths.default_cases_state_dir() / "ledger.jsonl").is_file())
        self.assertTrue(old_case_file.is_file())

        # 3. Second migrate is idempotent AND does not create a redundant backup dir.
        backup_count_before = len(list(migrate.backups_root().iterdir()))
        new_cfg["orchestrator"]["default_cli"] = "agy"
        paths.default_config_path().write_text(json.dumps(new_cfg), encoding="utf-8")
        second_lines: list[str] = []
        with mock.patch.object(migrate, "_read_global_gitignore", return_value=global_gi), \
             mock.patch.dict(
                 os.environ,
                 {
                     "PATH": f"{self.home / '.local' / 'bin'}:{fake_bin}",
                     "HC_BIN": str(fake_hc),
                 },
             ):
            rc_mig2 = migrate.run_migrate(from_hc=True, dry_run=False, out=second_lines.append)
        self.assertEqual(rc_mig2, 0, "\n".join(second_lines))
        self.assertEqual(len(list(migrate.backups_root().iterdir())), backup_count_before)
        new_cfg_after = json.loads(paths.default_config_path().read_text(encoding="utf-8"))
        self.assertEqual(new_cfg_after["orchestrator"]["default_cli"], "agy")

        # 4. Rollback restores legacy state including task-retro, gitignore, and removes migrated data copies.
        rb_rc = migrate.run_rollback(backup_id, out=lambda _s: None)
        self.assertEqual(rb_rc, 0)
        self.assertTrue(old_cli.is_symlink())
        self.assertEqual(os.readlink(old_cli), "/usr/bin/true")
        self.assertTrue(old_agy_hook.is_file())
        self.assertTrue(old_pi_ext.is_file())
        self.assertTrue(old_mod.is_symlink())
        self.assertTrue(old_skill.is_symlink())
        self.assertTrue(task_retro_link.is_symlink())
        self.assertEqual(task_retro_link.resolve(), external_retro.resolve())
        self.assertEqual(global_gi.read_text(encoding="utf-8"), ".DS_Store")
        hooks_rb = json.loads(hooks_cfg.read_text(encoding="utf-8"))
        self.assertIn("hc-session", hooks_rb)
        self.assertNotIn("hitchmesh-session", hooks_rb)
        self.assertFalse(paths.default_config_path().exists())
        self.assertFalse(paths.default_index_path().exists())
        self.assertFalse((paths.default_cases_state_dir() / "ledger.jsonl").exists())

    def test_migrate_aborts_before_touching_legacy_on_new_target_conflict_or_corrupt_config(self) -> None:
        old_cli = self.home / ".local" / "bin" / "hc-session"
        old_cli.parent.mkdir(parents=True, exist_ok=True)
        old_cli.symlink_to("/usr/bin/true")

        # Case A: new install target `hm` is already a regular file.
        new_hm = self.home / ".local" / "bin" / "hm"
        new_hm.write_text("custom", encoding="utf-8")
        with mock.patch.object(migrate, "_read_global_gitignore", return_value=None):
            with self.assertRaises(migrate.MigrateError):
                migrate.run_migrate(from_hc=True, dry_run=False, out=lambda _s: None)
        self.assertTrue(old_cli.is_symlink())
        self.assertFalse(migrate.backups_root().exists())
        new_hm.unlink()

        # Case B: existing unified config.json is corrupt.
        new_cfg = paths.default_config_path()
        new_cfg.parent.mkdir(parents=True, exist_ok=True)
        new_cfg.write_text("{corrupt", encoding="utf-8")
        with mock.patch.object(migrate, "_read_global_gitignore", return_value=None):
            with self.assertRaises(migrate.MigrateError):
                migrate.run_migrate(from_hc=True, dry_run=False, out=lambda _s: None)
        self.assertEqual(new_cfg.read_text(encoding="utf-8"), "{corrupt")
        self.assertTrue(old_cli.is_symlink())
        self.assertFalse(migrate.backups_root().exists())

    def test_migrate_aborts_on_non_symlink_conflict(self) -> None:
        old_cli = self.home / ".local" / "bin" / "hc-session"
        old_cli.parent.mkdir(parents=True, exist_ok=True)
        old_cli.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")

        with mock.patch.object(migrate, "_read_global_gitignore", return_value=None):
            with self.assertRaises(migrate.MigrateError):
                migrate.run_migrate(from_hc=True, dry_run=False, out=lambda _s: None)
        self.assertFalse(migrate.backups_root().exists())

    def test_doctor_flags_missing_stop_hook_event(self) -> None:
        install.run_install(out=lambda _s: None)
        hooks_cfg = self.home / ".gemini" / "config" / "hooks.json"
        data = json.loads(hooks_cfg.read_text(encoding="utf-8"))
        data["hitchmesh-session"].pop("Stop", None)
        hooks_cfg.write_text(json.dumps(data), encoding="utf-8")

        fake_bin, fake_hc = self._make_fake_hc("[]")
        with mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.home / '.local' / 'bin'}:{fake_bin}",
                "HC_BIN": str(fake_hc),
            },
        ):
            buf = io.StringIO()
            rc = doctor.run_doctor(as_json=True, stream=buf)
        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue())
        by_name = {c["name"]: c for c in payload["checks"]}
        self.assertEqual(by_name["hooks.json:group"]["status"], "fail")
        self.assertIn("Stop", by_name["hooks.json:group"]["detail"])
