#!/usr/bin/env python3
"""Unit and end-to-end tests for hc_case_store.py (zero external dependencies)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hitchmesh import case_store as hc_case_store  # noqa: E402


class TestHcCaseStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="test-hc-case-store-")
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.remote_dir = self.root / "remote-drive"
        self.ledger_dir = self.root / "ledger"
        self.tmp_runs = self.root / "tmp-hc-runs"
        self.gemini_dir = self.root / "gemini"
        self.pi_dir = self.root / "pi"
        self.remote_dir.mkdir(parents=True)
        self.tmp_runs.mkdir(parents=True)

        # Fake git repo with a sample run directory
        self.repo = self.root / "demo-repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Test"], check=True)
        (self.repo / "hello.txt").write_text("v1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "hello.txt"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "init"], check=True)
        (self.repo / "hello.txt").write_text("v2\n", encoding="utf-8")

        self.run_dir = self.repo / ".hc-runs" / "demo-task"
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "meta.json").write_text(
            json.dumps(
                {
                    "task_id": "demo-task",
                    "project": "demo-repo",
                    "repo_root": str(self.repo),
                    "workdir": str(self.repo),
                    "scope": "project",
                    "created_at": "2026-12-26T10:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        (self.run_dir / "task.md").write_text("# Task demo-task\n\n目标：验证归档\n", encoding="utf-8")
        (self.run_dir / "final.md").write_text("# Final\n\n全部通过。\n", encoding="utf-8")
        (self.run_dir / "sessions.json").write_text(json.dumps({"sessions": []}), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["HC_SUBAGENT_TMP_ROOT"] = str(self.tmp_runs)
        env["HC_CASES_STATE_DIR"] = str(self.state_dir)
        env["HC_CASES_LEDGER_DIR"] = str(self.ledger_dir)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-m", "hitchmesh", "case", *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_frontmatter_roundtrip(self) -> None:
        fm = {
            "id": "ISS-001",
            "title": "只读 review 拦截写文件",
            "status": "verifying",
            "min_pass_cases": 2,
            "baseline_cases": ["c1", "c2"],
            "verified_cases": [],
            "flag": True,
        }
        rendered = hc_case_store.dump_frontmatter(fm) + "\n正文内容\n"
        parsed, body = hc_case_store.parse_frontmatter(rendered)
        self.assertEqual(parsed, fm)
        self.assertIn("正文内容", body)

    def test_register_archive_list_and_pull_with_local_remote(self) -> None:
        reg = self.run_cli(
            "register",
            "--task",
            "demo-task",
            "--run-dir",
            str(self.run_dir),
            "--repo-root",
            str(self.repo),
            "--project",
            "demo-repo",
            "--json",
        )
        self.assertEqual(reg.returncode, 0, reg.stderr)

        arc = self.run_cli(
            "--remote",
            str(self.remote_dir),
            "archive",
            "--task",
            "demo-task",
            "--cwd",
            str(self.repo),
            "--run-dir",
            str(self.run_dir),
            "--no-live-bind",
            "--gemini-dir",
            str(self.gemini_dir),
            "--pi-dir",
            str(self.pi_dir),
            "--json",
        )
        self.assertEqual(arc.returncode, 0, arc.stderr)
        res = json.loads(arc.stdout)
        case_id = res["case_id"]
        self.assertEqual(res["upload_status"], "uploaded")

        # Remote layout: index.json + cases/YYYY-MM/<case_id>/{bundle.zip,case.json,summary.md}
        index_path = self.remote_dir / "index.json"
        self.assertTrue(index_path.is_file())
        index_data = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(len(index_data["cases"]), 1)
        entry = index_data["cases"][0]
        self.assertEqual(entry["case_id"], case_id)

        case_remote_dir = self.remote_dir / entry["rel_dir"]
        self.assertTrue((case_remote_dir / "bundle.zip").is_file())
        self.assertTrue((case_remote_dir / "case.json").is_file())
        self.assertTrue((case_remote_dir / "summary.md").is_file())
        summary_text = (case_remote_dir / "summary.md").read_text(encoding="utf-8")
        self.assertIn("task.md", summary_text)
        self.assertIn("final.md", summary_text)

        # Ensure zip includes diff and v2 case.json
        with zipfile.ZipFile(case_remote_dir / "bundle.zip", "r") as zf:
            names = zf.namelist()
            self.assertIn("code/changes.patch", names)
            cm = json.loads(zf.read("case.json").decode("utf-8"))
            self.assertEqual(cm["schema_version"], 2)
            self.assertIn("hc_subagent", cm)

        # list
        ls_proc = self.run_cli("--remote", str(self.remote_dir), "list", "--project", "demo-repo", "--json")
        self.assertEqual(ls_proc.returncode, 0, ls_proc.stderr)
        self.assertEqual(json.loads(ls_proc.stdout)["count"], 1)

        # pull --case --unpack
        pull_proc = self.run_cli(
            "--remote",
            str(self.remote_dir),
            "pull",
            "--case",
            case_id,
            "--unpack",
            "--json",
        )
        self.assertEqual(pull_proc.returncode, 0, pull_proc.stderr)
        pulled = json.loads(pull_proc.stdout)["cases"][0]
        self.assertIsNotNone(pulled["unpacked_dir"])
        self.assertTrue((Path(pulled["unpacked_dir"]) / "case.json").is_file())

    def test_archive_without_remote_keeps_pending_then_sweep_retries(self) -> None:
        arc = self.run_cli(
            "--remote",
            "",
            "archive",
            "--task",
            "demo-task",
            "--cwd",
            str(self.repo),
            "--run-dir",
            str(self.run_dir),
            "--no-live-bind",
            "--json",
        )
        self.assertEqual(arc.returncode, 0, arc.stderr)
        res = json.loads(arc.stdout)
        self.assertEqual(res["upload_status"], "pending")
        case_id = res["case_id"]
        spool_meta = json.loads((self.state_dir / "spool" / case_id / "spool-meta.json").read_text(encoding="utf-8"))
        self.assertEqual(spool_meta["status"], "pending")

        # Now sweep with remote configured retries pending upload
        sw = self.run_cli("--remote", str(self.remote_dir), "sweep", "--json")
        self.assertEqual(sw.returncode, 0, sw.stderr)
        sw_res = json.loads(sw.stdout)
        self.assertEqual(len(sw_res["retried"]), 1)
        self.assertTrue(sw_res["retried"][0]["ok"])

        spool_meta_after = json.loads((self.state_dir / "spool" / case_id / "spool-meta.json").read_text(encoding="utf-8"))
        self.assertEqual(spool_meta_after["status"], "uploaded")

    def test_sweep_auto_archives_orphan_final_idle_and_mirrors_ledger(self) -> None:
        # Initialize ledger
        init_proc = self.run_cli("ledger", "init")
        self.assertEqual(init_proc.returncode, 0, init_proc.stderr)
        new_iss = self.run_cli(
            "ledger",
            "new-issue",
            "--title",
            "测试问题单",
            "--status",
            "verifying",
            "--fix-date",
            "2026-12-01",
            "--criterion",
            "不再出现缺失文件",
            "--json",
        )
        self.assertEqual(new_iss.returncode, 0, new_iss.stderr)

        # Put an unregistered orphan run dir under tmp_runs with old final.md
        orphan_dir = self.tmp_runs / "orphan-task"
        orphan_dir.mkdir(parents=True)
        (orphan_dir / "task.md").write_text("# orphan\n", encoding="utf-8")
        final_file = orphan_dir / "final.md"
        final_file.write_text("# orphan final\n", encoding="utf-8")
        old_ts = time.time() - 3600 * 2
        os.utime(orphan_dir / "task.md", (old_ts, old_ts))
        os.utime(final_file, (old_ts, old_ts))
        os.utime(orphan_dir, (old_ts, old_ts))

        sw = self.run_cli(
            "--remote",
            str(self.remote_dir),
            "sweep",
            "--idle-minutes",
            "30",
            "--json",
        )
        self.assertEqual(sw.returncode, 0, sw.stderr)
        sw_res = json.loads(sw.stdout)
        self.assertTrue(any(item["task_id"] == "orphan-task" for item in sw_res["auto_archived"]))
        self.assertTrue(sw_res["mirrored_ledger"])
        self.assertTrue((self.remote_dir / "ledger-mirror" / "ledger.md").is_file())

    def test_ledger_validate_and_pull_issue(self) -> None:
        self.assertEqual(self.run_cli("ledger", "init").returncode, 0)
        # Seed index cache with baseline + post-fix candidate
        index_data = {
            "schema_version": 1,
            "cases": [
                {
                    "case_id": "20261220-100000__demo__old",
                    "task_id": "old",
                    "project": "demo",
                    "created_at": "2026-12-20T10:00:00Z",
                    "rel_dir": "cases/2026-12/20261220-100000__demo__old",
                    "hc_subagent": {"commit": "", "dirty": None},
                },
                {
                    "case_id": "20261226-100000__demo__new",
                    "task_id": "new",
                    "project": "demo",
                    "created_at": "2026-12-26T10:00:00Z",
                    "rel_dir": "cases/2026-12/20261226-100000__demo__new",
                    "hc_subagent": {"commit": "", "dirty": None},
                },
            ],
        }
        (self.remote_dir / "index.json").write_text(json.dumps(index_data), encoding="utf-8")
        for c in index_data["cases"]:
            cdir = self.remote_dir / c["rel_dir"]
            cdir.mkdir(parents=True)
            (cdir / "case.json").write_text(json.dumps(c), encoding="utf-8")
            (cdir / "summary.md").write_text(f"# {c['case_id']}\n", encoding="utf-8")

        new_iss = self.run_cli(
            "ledger",
            "new-issue",
            "--title",
            "交接文件缺失",
            "--status",
            "verifying",
            "--baseline-case",
            "20261220-100000__demo__old",
            "--fix-date",
            "2026-12-25",
            "--json",
        )
        self.assertEqual(new_iss.returncode, 0, new_iss.stderr)
        issue_id = json.loads(new_iss.stdout)["id"]

        val = self.run_cli("ledger", "validate", "--json")
        self.assertEqual(val.returncode, 0, val.stderr)
        self.assertTrue(json.loads(val.stdout)["ok"])

        pull = self.run_cli("--remote", str(self.remote_dir), "pull", "--issue", issue_id, "--json")
        self.assertEqual(pull.returncode, 0, pull.stderr)
        payload = json.loads(pull.stdout)
        self.assertEqual([x["case_id"] for x in payload["baseline"]], ["20261220-100000__demo__old"])
        self.assertEqual([x["case_id"] for x in payload["candidates"]], ["20261226-100000__demo__new"])

    def test_archive_async_upload_from_external_cwd(self) -> None:
        ext_cwd = self.root / "other-cwd"
        ext_cwd.mkdir()
        env = dict(os.environ)
        env["HC_SUBAGENT_TMP_ROOT"] = str(self.tmp_runs)
        env["HC_CASES_STATE_DIR"] = str(self.state_dir)
        env["HC_CASES_LEDGER_DIR"] = str(self.ledger_dir)
        env["PYTHONPATH"] = str(REPO_ROOT)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "hitchmesh",
                "case",
                "--remote",
                str(self.remote_dir),
                "archive",
                "--task",
                "demo-task",
                "--cwd",
                str(self.repo),
                "--run-dir",
                str(self.run_dir),
                "--no-live-bind",
                "--async-upload",
                "--json",
            ],
            cwd=str(ext_cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        case_id = data["case_id"]
        spool_meta = self.state_dir / "spool" / case_id / "spool-meta.json"
        deadline = time.time() + 10.0
        uploaded = False
        while time.time() < deadline:
            if spool_meta.is_file():
                meta = json.loads(spool_meta.read_text(encoding="utf-8"))
                if meta.get("status") == "uploaded":
                    uploaded = True
                    break
            time.sleep(0.1)
        self.assertTrue(uploaded, f"async upload did not finish in time; meta exists={spool_meta.is_file()}")


if __name__ == "__main__":
    unittest.main()
