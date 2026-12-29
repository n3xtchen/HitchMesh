#!/usr/bin/env python3
"""Zero-dependency unit tests for hc-subagent.py (ADR-004 single-channel wait & regressions)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "hitchmesh" / "orchestrator.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("hc_subagent", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hc = _load_module()


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["hc"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _run_wait_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = hc.main(["wait", *argv])
    return rc, out.getvalue(), err.getvalue()


class TestWaitSuccessAndProfiles(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "task-run"
        self.run_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write(self, name: str, content: str, mtime: float | None = None) -> Path:
        p = self.run_dir / name
        p.write_text(content, encoding="utf-8")
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p

    def test_default_read_lines_in_adr_range(self) -> None:
        self.assertGreaterEqual(hc.DEFAULT_READ_LINES, 600)
        self.assertLessEqual(hc.DEFAULT_READ_LINES, 800)
        self.assertEqual(hc.DEFAULT_READ_LINES, 700)

    def test_wait_dev_idle_with_prompt_mtime_auto_baseline(self) -> None:
        self._write("dev-prompt-r1.md", "# prompt\n", mtime=1000.0)
        self._write(
            "dev-r1.md",
            "# Dev Report - Round 1\n\n## 改动文件清单\n- `a.py`: fix\n\n"
            "## 实际验证命令与输出\n- `pytest tests/ -q`: PASS\n  - 关键输出：`12 passed`\n",
            mtime=1050.0,
        )
        wait_resp = json.dumps({"state": "live", "status": {"state": "idle"}})
        with (
            mock.patch.object(hc, "get_caller_info", return_value={"labels": {"hc.role": "dev"}}),
            mock.patch.object(hc, "run_cmd", return_value=_cp(stdout=wait_resp)) as m_cmd,
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "t1a",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "dev-r1.md",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["reason"], "ok")
        self.assertEqual(data["profile"], "dev")
        self.assertEqual(data["since_source"], "prompt_mtime:dev-prompt-r1.md")
        self.assertFalse(data["captured"])
        self.assertEqual(m_cmd.call_args.args[0][:5], ["hc", "wait", "t1a", "--json", "--timeout"])

    def test_wait_done_status_and_final_profile_pass(self) -> None:
        self._write(
            "final.md",
            "# Final Delivery Report - demo\n\n"
            "- status: `PASS`\n"
            "- retro_recommended: `no`\n"
            "- rounds_executed: `1/3`\n\n"
            "## 总结\nAll verification commands passed cleanly without P0/P1 findings.\n",
            mtime=2000.0,
        )
        wait_resp = json.dumps({"state": "live", "status": {"state": "done"}})
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", return_value=_cp(stdout=wait_resp)),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "tcoord",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "final.md",
                    "--since",
                    "1900",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["profile"], "final")
        self.assertTrue(data["checks"]["profile_ok"])

    def test_wait_review_file_exists_fresh_valid_reused_without_overwrite(self) -> None:
        self._write("review-prompt-r1.md", "# review prompt\n", mtime=1000.0)
        original = (
            "# Review Report - Round 1\n\n"
            "- verdict: `PASS`\n"
            "- blocking_issues: `0`\n\n"
            "## P0 阻断项\n- 无阻断问题，改动范围合规，测试覆盖充分且通过。\n"
        )
        p = self._write("review-r1.md", original, mtime=1020.0)
        wait_resp = json.dumps({"state": "live", "status": {"state": "idle"}})
        with (
            mock.patch.object(hc, "get_caller_info", return_value={"labels": {"hc.role": "review"}}),
            mock.patch.object(hc, "run_cmd", return_value=_cp(stdout=wait_resp)) as m_cmd,
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--capture-review",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertFalse(data["captured"])
        # Only `hc wait` called; `hc read` not called because existing file is fresh and valid.
        self.assertEqual(m_cmd.call_count, 1)
        self.assertEqual(p.read_text(encoding="utf-8"), original)

    def test_wait_profile_none_skips_content_checks(self) -> None:
        self._write("note.txt", "x" * 120, mtime=1500.0)
        wait_resp = json.dumps({"state": "live", "status": {"state": "idle"}})
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", return_value=_cp(stdout=wait_resp)),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "t1",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "note.txt",
                    "--profile",
                    "none",
                    "--since",
                    "0",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["profile"], "none")
        self.assertTrue(data["checks"]["fresh_ok"])


class TestWaitArtifactFailures(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "task-run"
        self.run_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _idle_cmd(self, *_args, **_kwargs):
        return _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))

    def _write(self, name: str, content: str, mtime: float) -> Path:
        p = self.run_dir / name
        p.write_text(content, encoding="utf-8")
        os.utime(p, (mtime, mtime))
        return p

    def test_missing_artifact_fails(self) -> None:
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=self._idle_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "tdev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "dev-r1.md",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertFalse(data["checks"]["exists"])

    def test_too_small_artifact_fails(self) -> None:
        self._write("dev-r1.md", "## 实际验证\n- pytest: PASS\n", mtime=2000.0)
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=self._idle_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "tdev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "dev-r1.md",
                    "--min-bytes",
                    "100",
                    "--since",
                    "0",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["checks"]["size_ok"])

    def test_stale_artifact_rejected_by_prompt_mtime(self) -> None:
        self._write("dev-prompt-r2.md", "# rework prompt\n", mtime=2000.0)
        self._write(
            "dev-r2.md",
            "# Dev Report - Round 2\n\n## 实际验证命令与输出\n- `pytest`: PASS (all green, "
            + "detail " * 15
            + ")\n",
            mtime=1500.0,
        )
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=self._idle_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "tdev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "dev-r2.md",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["checks"]["fresh_ok"])
        self.assertEqual(data["since_source"], "prompt_mtime:dev-prompt-r2.md")

    def test_dev_missing_verification_evidence_fails(self) -> None:
        self._write(
            "dev-r1.md",
            "# Dev Report - Round 1\n\n## 改动文件清单\n- `foo.py`: edited some logic " * 5 + "\n",
            mtime=2000.0,
        )
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=self._idle_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "tdev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "dev-r1.md",
                    "--since",
                    "0",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["checks"]["profile_ok"])
        self.assertTrue(len(data["checks"]["profile_issues"]) >= 1)

    def test_final_missing_retro_recommended_or_status_fails(self) -> None:
        self._write(
            "final.md",
            "# Final Delivery Report\n\n- status: `PASS`\n\n## 结论\n" + "ok " * 40 + "\n",
            mtime=2000.0,
        )
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=self._idle_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "tcoord",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "final.md",
                    "--since",
                    "0",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["checks"]["profile_ok"])
        self.assertIn("retro_recommended", " ".join(data["checks"]["profile_issues"]))

        self._write(
            "final.md",
            "# Final Delivery Report\n\n- retro_recommended: `yes`\n\n## 结论\n" + "ok " * 40 + "\n",
            mtime=2000.0,
        )
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=self._idle_cmd),
        ):
            rc2, out2, _ = _run_wait_cli(
                [
                    "--terminal",
                    "tcoord",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "final.md",
                    "--since",
                    "0",
                    "--json",
                ]
            )
        self.assertEqual(rc2, 1)
        data2 = json.loads(out2)
        self.assertIn("status", " ".join(data2["checks"]["profile_issues"]))

    def test_review_missing_verdict_fails(self) -> None:
        self._write(
            "review-r1.md",
            "# Review Report - Round 1\n\nLooks like some code changed in foo.py. " * 4 + "\n",
            mtime=2000.0,
        )
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=self._idle_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--since",
                    "0",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["checks"]["profile_ok"])


class TestWaitTerminalStatesAndAuthGrace(unittest.TestCase):
    def test_non_idle_states_rejected(self) -> None:
        cases = [
            (
                "working",
                _cp(stdout=json.dumps({"state": "live", "status": {"state": "working"}})),
                "working",
            ),
            (
                "blocked_permission",
                _cp(
                    stdout=json.dumps(
                        {
                            "state": "live",
                            "status": {
                                "state": "blocked",
                                "reason": "permission",
                                "detail": "approve write_file",
                            },
                        }
                    )
                ),
                "blocked",
            ),
            (
                "error",
                _cp(
                    stdout=json.dumps(
                        {"state": "live", "status": {"state": "error", "detail": "crash"}}
                    )
                ),
                "error",
            ),
            (
                "exited",
                _cp(stdout=json.dumps({"state": "exited", "status": {"state": "finished"}})),
                "exited",
            ),
            (
                "timeout",
                _cp(stdout=json.dumps({"reason": "timeout"}), returncode=124),
                "timeout",
            ),
        ]
        for label, proc, expected_reason in cases:
            with self.subTest(label=label):
                with (
                    mock.patch.object(hc, "get_caller_info", return_value={}),
                    mock.patch.object(hc, "run_cmd", return_value=proc),
                ):
                    rc, out, _ = _run_wait_cli(["--terminal", "t1", "--json"])
                self.assertEqual(rc, 1)
                data = json.loads(out)
                self.assertFalse(data["ok"])
                self.assertEqual(data["reason"], expected_reason)
                self.assertIn("hc read t1", data["diagnostic"])

    def test_blocked_auth_debounces_and_recovers_within_grace(self) -> None:
        responses = [
            _cp(
                stdout=json.dumps(
                    {
                        "state": "live",
                        "status": {"state": "blocked", "reason": "auth", "detail": "OAuth login handshake"},
                    }
                )
            ),
            _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}})),
        ]
        mono_values = iter([100.0, 100.0, 102.0, 105.0, 105.0])
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", side_effect=responses),
            mock.patch.object(hc.time, "monotonic", side_effect=lambda: next(mono_values)),
            mock.patch.object(hc.time, "sleep") as m_sleep,
        ):
            rc, out, _ = _run_wait_cli(
                ["--terminal", "tauth", "--auth-grace", "15", "--json"]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["auth_retries"], 1)
        m_sleep.assert_called_once()

    def test_blocked_auth_fails_after_grace_expires(self) -> None:
        auth_proc = _cp(
            stdout=json.dumps(
                {
                    "state": "live",
                    "status": {"state": "blocked", "reason": "auth", "detail": "OAuth token required"},
                }
            )
        )
        # Start at 100.0 (grace deadline 115.0); first check is at 120.0 (expired).
        mono_values = iter([100.0, 100.0, 120.0])
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", return_value=auth_proc),
            mock.patch.object(hc.time, "monotonic", side_effect=lambda: next(mono_values)),
        ):
            rc, out, _ = _run_wait_cli(
                ["--terminal", "tauth", "--auth-grace", "15", "--json"]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertEqual(data["reason"], "blocked_auth_timeout")
        self.assertIn("OAuth token required", data["diagnostic"])


class TestWaitCaptureAndTargetResolution(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "task-run"
        self.run_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_capture_review_extracts_last_report_and_writes_atomically(self) -> None:
        review_terminal_output = (
            "Earlier chat noise...\n"
            "## Review Report - Draft\nverdict: FAIL\n\n"
            "\x1b[32m# Review Report - Round 1\x1b[0m\n\n"
            "- task_id: `demo`\n"
            "- verdict: `PASS`\n"
            "- blocking_issues: `0`\n\n"
            "## P0 阻断项\n- 无阻断项。\n\n"
            "## 验收证据核查\n- 所有单测与静态检查均已实际执行并通过。\n"
        )
        wait_proc = _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
        read_proc = _cp(stdout=review_terminal_output)

        def fake_run_cmd(cmd, check=True):
            if cmd[:2] == ["hc", "wait"]:
                return wait_proc
            if cmd[:2] == ["hc", "read"]:
                self.assertEqual(cmd, ["hc", "read", "trev", "--lines", "700"])
                return read_proc
            raise AssertionError(f"Unexpected cmd: {cmd}")

        with (
            mock.patch.object(hc, "get_caller_info", return_value={"labels": {"hc.role": "review"}}),
            mock.patch.object(hc, "run_cmd", side_effect=fake_run_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--capture-review",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertTrue(data["captured"])
        self.assertEqual(data["reason"], "ok_captured")
        written = (self.run_dir / "review-r1.md").read_text(encoding="utf-8")
        self.assertTrue(written.startswith("# Review Report - Round 1"))
        self.assertNotIn("Earlier chat noise", written)
        self.assertNotIn("\x1b[", written)

    def test_capture_review_invalid_output_refuses_to_write(self) -> None:
        target = self.run_dir / "review-r1.md"
        wait_proc = _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
        read_proc = _cp(stdout="Some random terminal output without any verdict token. " * 4)

        def fake_run_cmd(cmd, check=True):
            return wait_proc if cmd[:2] == ["hc", "wait"] else read_proc

        with (
            mock.patch.object(hc, "get_caller_info", return_value={"labels": {"hc.role": "review"}}),
            mock.patch.object(hc, "run_cmd", side_effect=fake_run_cmd),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--capture-review",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertEqual(data["reason"], "capture_validation_failed")
        self.assertFalse(target.exists())

    def test_resolve_terminal_by_task_ambiguous_raises(self) -> None:
        fake_terms = [
            {"address": "t1", "role": "dev", "state": "live"},
            {"address": "t2", "role": "review", "state": "live"},
        ]
        with mock.patch.object(hc, "list_task_terminals", return_value=fake_terms):
            rc, _, err = _run_wait_cli(["--task", "demo", "--run-dir", str(self.run_dir)])
        self.assertEqual(rc, 2)
        self.assertIn("Multiple live terminals", err)

    def test_resolve_terminal_by_task_and_role_succeeds(self) -> None:
        fake_terms = [
            {"address": "t1", "role": "dev", "state": "live"},
            {"address": "t2", "role": "review", "state": "live"},
        ]
        wait_proc = _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
        with (
            mock.patch.object(hc, "list_task_terminals", return_value=fake_terms),
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", return_value=wait_proc),
        ):
            rc, out, _ = _run_wait_cli(
                ["--task", "demo", "--role", "dev", "--run-dir", str(self.run_dir), "--json"]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["terminal"], "t1")
        self.assertEqual(data["role"], "dev")


class TestRound2ProtocolAndHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "task-run"
        self.run_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_real_flat_hc_wait_done_enriches_from_hc_get(self) -> None:
        p = self.run_dir / "dev-r1.md"
        p.write_text(
            "# Dev Report - Round 1\n\n## 实际验证命令与输出\n- `pytest`: PASS (all green)\n"
            + "detail " * 15,
            encoding="utf-8",
        )
        os.utime(p, (2000.0, 2000.0))
        flat_wait = json.dumps(
            {
                "children": [],
                "ended": True,
                "exit_code": None,
                "reason": "status",
                "signal": None,
                "status": "done",
                "terminal": "t16w",
                "turn": 1,
            }
        )
        hc_get = {
            "state": "live",
            "created_ms": 1900000,
            "labels": {"hc.role": "dev"},
            "status": {"app": "agy", "msg": "ready", "state": "done", "title": "done"},
        }
        with (
            mock.patch.object(hc, "get_caller_info", return_value=hc_get),
            mock.patch.object(hc, "run_cmd", return_value=_cp(stdout=flat_wait)),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "t16w",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "dev-r1.md",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["state"], "live")
        self.assertEqual(data["status"], "done")
        self.assertEqual(data["since_source"], "terminal_created_ms")

    def test_real_flat_hc_wait_exit_detected(self) -> None:
        flat_exit = json.dumps(
            {
                "children": [],
                "ended": True,
                "exit_code": 0,
                "reason": "exit",
                "signal": None,
                "status": None,
                "terminal": "t13g",
                "turn": 22,
            }
        )
        with (
            mock.patch.object(hc, "get_caller_info", return_value={}),
            mock.patch.object(hc, "run_cmd", return_value=_cp(stdout=flat_exit)),
        ):
            rc, out, _ = _run_wait_cli(["--terminal", "t13g", "--json"])
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertEqual(data["reason"], "exited")
        self.assertIn("exit_code=0", data["diagnostic"])

    def test_real_flat_hc_wait_blocked_auth_via_status_msg_recovers(self) -> None:
        wait_responses = [
            _cp(
                stdout=json.dumps(
                    {
                        "children": [],
                        "ended": True,
                        "exit_code": None,
                        "reason": "status",
                        "signal": None,
                        "status": "blocked",
                        "terminal": "tauth",
                        "turn": 0,
                    }
                )
            ),
            _cp(
                stdout=json.dumps(
                    {
                        "children": [],
                        "ended": True,
                        "exit_code": None,
                        "reason": "status",
                        "signal": None,
                        "status": "idle",
                        "terminal": "tauth",
                        "turn": 1,
                    }
                )
            ),
        ]
        get_responses = [
            # Initial target resolve
            {"state": "live", "status": {"state": "working"}},
            # Enrich blocked -> auth via status.msg
            {
                "state": "live",
                "status": {"state": "blocked", "msg": "OAuth login handshake", "title": "Auth"},
            },
            # Enrich idle
            {"state": "live", "status": {"state": "idle"}},
        ]
        mono_values = iter([100.0, 100.0, 102.0, 104.0, 104.0])
        with (
            mock.patch.object(hc, "get_caller_info", side_effect=get_responses),
            mock.patch.object(hc, "run_cmd", side_effect=wait_responses),
            mock.patch.object(hc.time, "monotonic", side_effect=lambda: next(mono_values)),
            mock.patch.object(hc.time, "sleep") as m_sleep,
        ):
            rc, out, _ = _run_wait_cli(
                ["--terminal", "tauth", "--auth-grace", "15", "--json"]
            )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["auth_retries"], 1)
        m_sleep.assert_called_once()

    def test_real_flat_hc_wait_blocked_permission_via_status_msg_fails(self) -> None:
        flat_blocked = _cp(
            stdout=json.dumps(
                {
                    "children": [],
                    "ended": True,
                    "exit_code": None,
                    "reason": "status",
                    "signal": None,
                    "status": "blocked",
                    "terminal": "tperm",
                    "turn": 1,
                }
            )
        )
        get_responses = [
            {"state": "live", "status": {"state": "working"}},
            {
                "state": "live",
                "status": {"state": "blocked", "msg": "permission required for write_file"},
            },
        ]
        with (
            mock.patch.object(hc, "get_caller_info", side_effect=get_responses),
            mock.patch.object(hc, "run_cmd", return_value=flat_blocked),
        ):
            rc, out, _ = _run_wait_cli(["--terminal", "tperm", "--json"])
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertEqual(data["reason"], "blocked")
        self.assertIn("permission required", data["diagnostic"])

    def test_review_prompt_echo_multi_choice_rejected(self) -> None:
        echoed = (
            "────────────────────────────────────\n"
            "> /plan Review with an explicit PASS or CHANGES_REQUESTED verdict.\n"
            "• verdict: PASS / CHANGES_REQUESTED\n"
            "Some incomplete output without a final decision. " * 4
        )
        target = self.run_dir / "review-r1.md"
        with (
            mock.patch.object(
                hc,
                "get_caller_info",
                return_value={"state": "live", "labels": {"hc.role": "review"}},
            ),
            mock.patch.object(
                hc,
                "run_cmd",
                side_effect=[
                    _cp(stdout=json.dumps({"reason": "status", "status": "done"})),
                    _cp(stdout=echoed),
                ],
            ),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--capture-review",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertEqual(data["reason"], "capture_validation_failed")
        self.assertFalse(target.exists())

    def test_review_r2_rejects_stale_r1_heading(self) -> None:
        multi_turn = (
            "# Review Report - Round 1\n"
            "- verdict: `PASS`\n"
            "- blocking_issues: `0`\n\n"
            "All checks passed in round 1. " * 4
            + "\n────────────────────────────────────\n"
            "> Round 2 re-review: Read review-prompt-r2.md\n"
            "Unexpected error before generating round 2 report.\n"
        )
        target = self.run_dir / "review-r2.md"
        with (
            mock.patch.object(
                hc,
                "get_caller_info",
                return_value={"state": "live", "labels": {"hc.role": "review"}},
            ),
            mock.patch.object(
                hc,
                "run_cmd",
                side_effect=[
                    _cp(stdout=json.dumps({"reason": "status", "status": "done"})),
                    _cp(stdout=multi_turn),
                ],
            ),
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r2.md",
                    "--capture-review",
                    "--json",
                ]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertEqual(data["reason"], "capture_validation_failed")
        self.assertFalse(target.exists())

        # Also guard direct round mismatch in _extract_review_report when no prompt echo exists
        _, round_err = hc._extract_review_report(
            "   Review Report — Round 1\n  • verdict: PASS\n", expected_round=2
        )
        self.assertIsNotNone(round_err)
        self.assertIn("Round 1", round_err)

    def test_tui_indented_heading_without_hash_extracted_and_chrome_stripped(self) -> None:
        raw = (
            "────────────────────────────────────\n"
            "> /plan Read review-prompt-r1.md\n"
            "○ Thought for 5s\n"
            "   Review Report — Round 1\n\n"
            "  • task_id: demo\n"
            "  • verdict: PASS\n"
            "  • blocking_issues: 0\n\n"
            "  No P0 or P1 findings; all unit tests passed.\n\n"
            " How's the CLI experience so far? Help us improve:\n"
            " [1] Good  [2] Fine  [3] Bad  [0] Skip\n\n"
            "? for shortcuts   plan\n"
            "[hc] incomplete: older output may be missing\n"
        )
        extracted, round_err = hc._extract_review_report(raw, expected_round=1)
        self.assertIsNone(round_err)
        self.assertTrue(extracted.startswith("Review Report — Round 1"))
        self.assertNotIn("How's the CLI experience", extracted)
        self.assertNotIn("[hc] incomplete", extracted)
        ok, issues = hc.validate_artifact_content(extracted, "review")
        self.assertTrue(ok, issues)

    def test_final_profile_bold_keys_accepted(self) -> None:
        text = "- **status**: `PASS`\n- **retro_recommended**: `no`\n"
        ok, issues = hc.validate_artifact_content(text, "final")
        self.assertTrue(ok, issues)

    def test_capture_without_expect_does_not_mark_captured_on_failure(self) -> None:
        with (
            mock.patch.object(
                hc,
                "get_caller_info",
                return_value={"state": "live", "labels": {"hc.role": "review"}},
            ),
            mock.patch.object(
                hc,
                "run_cmd",
                side_effect=[
                    _cp(stdout=json.dumps({"reason": "status", "status": "idle"})),
                    _cp(stdout="short"),
                ],
            ),
        ):
            rc, out, _ = _run_wait_cli(
                ["--terminal", "trev", "--capture-review", "--json"]
            )
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["captured"])
        self.assertEqual(data["reason"], "capture_validation_failed")

    def test_deadline_stops_loop_and_non_finite_args_rejected(self) -> None:
        with self.assertRaises(hc.LauncherError):
            hc._parse_since_value("nan")
        with self.assertRaises(hc.LauncherError):
            hc._parse_since_value("inf")
        rc_inf, _, err_inf = _run_wait_cli(["--terminal", "t1", "--timeout", "inf"])
        self.assertEqual(rc_inf, 2)
        self.assertIn("finite", err_inf)
        rc_nan, _, err_nan = _run_wait_cli(["--terminal", "t1", "--auth-grace", "nan"])
        self.assertEqual(rc_nan, 2)
        self.assertIn("finite", err_nan)

        # Auth debounce clamped to deadline (timeout=2 < auth_grace=15)
        mono_values = iter([100.0, 100.0, 101.0, 102.5])
        with (
            mock.patch.object(
                hc,
                "get_caller_info",
                side_effect=[
                    {"state": "live"},
                    {"state": "live", "status": {"state": "blocked", "msg": "OAuth login"}},
                ],
            ),
            mock.patch.object(
                hc,
                "run_cmd",
                return_value=_cp(
                    stdout=json.dumps({"reason": "status", "status": "blocked"})
                ),
            ) as m_cmd,
            mock.patch.object(hc.time, "monotonic", side_effect=lambda: next(mono_values)),
            mock.patch.object(hc.time, "sleep") as m_sleep,
        ):
            rc, out, _ = _run_wait_cli(
                ["--terminal", "tauth", "--timeout", "2", "--auth-grace", "15", "--json"]
            )
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["reason"], "timeout")
        # Only one hc wait call (no extra --timeout 1 call after deadline)
        self.assertEqual(m_cmd.call_count, 1)
        m_sleep.assert_called_once_with(1.0)


class TestRegressions(unittest.TestCase):
    def test_init_writes_adr004_task_md_and_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            index_file = Path(tmp) / "state" / "index.json"
            out = io.StringIO()
            with (
                redirect_stdout(out),
                mock.patch.dict(os.environ, {"HC_SUBAGENT_INDEX_PATH": str(index_file)}),
                mock.patch.object(hc, "soft_register_task"),
                mock.patch.object(hc, "collect_hc_subagent_version", return_value={"commit": "abc"}),
            ):
                rc = hc.main(
                    [
                        "init",
                        "--task",
                        "demo-task",
                        "--goal",
                        "Implement ADR-004 wait",
                        "--scope",
                        "skills/hc-subagent/",
                        "--verify",
                        "python3 -m unittest",
                        "--run-dir",
                        str(run_dir),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            task_md = (run_dir / "task.md").read_text(encoding="utf-8")
            self.assertIn("ADR-004 单通道等待", task_md)
            self.assertIn("retro_recommended", task_md)
            self.assertIn("hc keys", task_md)
            meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["task_id"], "demo-task")
            self.assertEqual(meta["terminals"], [])
            self.assertEqual(meta["updated_at"], meta["created_at"])

            index_data = json.loads(index_file.read_text(encoding="utf-8"))
            self.assertEqual(len(index_data["runs"]), 1)
            self.assertEqual(index_data["runs"][0]["task_id"], "demo-task")
            self.assertEqual(index_data["runs"][0]["status"], "running")

    def test_core_helpers(self) -> None:
        self.assertEqual(hc.validate_task_id("adr-004-wait"), "adr-004-wait")
        with self.assertRaises(hc.LauncherError):
            hc.validate_task_id("../bad")
        self.assertEqual(
            hc.check_artifact_warnings(["dev-r1.md"]),
            ["missing dev-prompt-r1.md for dev-r1.md"],
        )
        cmd = hc.build_cli_command(
            cli="agy",
            role="review",
            model=None,
            effort=None,
            thinking=None,
            provider=None,
            mode=None,
            prompt_text="review it",
            prompt_file=None,
        )
        self.assertIn("--mode", cmd)
        self.assertIn("plan", cmd)


class TestGlobalIndexAndMetaBackfill(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workdir = self.root / "repo"
        self.workdir.mkdir()
        self.run_dir = self.root / "runs" / "idx-demo"
        self.index_file = self.root / "state" / "index.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_spawn_wait_final_cleanup_lifecycle(self) -> None:
        env = {
            "HC_SUBAGENT_INDEX_PATH": str(self.index_file),
            "HC_SUBAGENT_RUN_DIR": str(self.run_dir),
            "HC_SUBAGENT_NO_ARCHIVE": "1",
        }
        with mock.patch.dict(os.environ, env):
            # 1. init -> status=running
            out = io.StringIO()
            with (
                redirect_stdout(out),
                mock.patch.object(hc, "collect_hc_subagent_version", return_value={"commit": "abc"}),
            ):
                rc = hc.main(
                    [
                        "init",
                        "--task",
                        "idx-demo",
                        "--workdir",
                        str(self.workdir),
                        "--parent",
                        "t0",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            idx = json.loads(self.index_file.read_text(encoding="utf-8"))
            self.assertEqual(idx["runs"][0]["status"], "running")
            self.assertEqual(idx["runs"][0]["root_terminal"], "t0")

            # 2. spawn -> backfills meta.json terminals & refreshes index.json
            out = io.StringIO()
            with (
                redirect_stdout(out),
                mock.patch.object(hc, "detect_herdr_space", return_value=("sp1", None)),
                mock.patch.object(hc, "match_template", return_value=(None, None)),
                mock.patch.object(
                    hc,
                    "run_json_cmd",
                    return_value={"address": "t-rev", "state": "live", "first_message": {"sent": True}},
                ),
                mock.patch.object(
                    hc,
                    "get_caller_info",
                    return_value={"address": "t-rev", "state": "live", "first_message": {"sent": True}},
                ),
            ):
                rc = hc.main(
                    [
                        "spawn",
                        "--role",
                        "review",
                        "--task",
                        "idx-demo",
                        "--cwd",
                        str(self.workdir),
                        "--cli",
                        "agy",
                        "--model",
                        "gemini-4-neon-high",
                        "--prompt",
                        "Review round 1",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            meta = json.loads((self.run_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(len(meta["terminals"]), 1)
            self.assertEqual(meta["terminals"][0]["terminal_id"], "t-rev")
            self.assertEqual(meta["terminals"][0]["role"], "review")
            self.assertEqual(meta["terminals"][0]["model"], "gemini-4-neon-high")
            self.assertTrue(meta["terminals"][0]["read_only"])

            idx = json.loads(self.index_file.read_text(encoding="utf-8"))
            self.assertEqual(len(idx["runs"]), 1)
            self.assertEqual(idx["runs"][0]["space_id"], "sp1")

            # 3. wait final -> status=done
            (self.run_dir / "final.md").write_text(
                "# Final\n- status: PASS\n- retro_recommended: no\nAll good and verified cleanly with passing tests.\n"
                + ("x" * 80),
                encoding="utf-8",
            )
            with (
                mock.patch.object(hc, "get_caller_info", return_value={"state": "live"}),
                mock.patch.object(
                    hc,
                    "run_cmd",
                    return_value=_cp(stdout=json.dumps({"state": "live", "status": {"state": "done"}})),
                ),
            ):
                rc, _, _ = _run_wait_cli(
                    [
                        "--terminal",
                        "tcoord",
                        "--task",
                        "idx-demo",
                        "--run-dir",
                        str(self.run_dir),
                        "--expect",
                        "final.md",
                        "--since",
                        "0",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            idx = json.loads(self.index_file.read_text(encoding="utf-8"))
            self.assertEqual(idx["runs"][0]["status"], "done")

            # 4. cleanup --clean-dir -> status=cleaned
            out = io.StringIO()
            with (
                redirect_stdout(out),
                mock.patch.object(hc, "list_task_terminals", return_value=[]),
            ):
                rc = hc.main(["cleanup", "--task", "idx-demo", "--clean-dir", "--json"])
            self.assertEqual(rc, 0)
            self.assertFalse(self.run_dir.exists())
            idx = json.loads(self.index_file.read_text(encoding="utf-8"))
            self.assertEqual(idx["runs"][0]["status"], "cleaned")

    def test_prune_marks_index_cleaned_and_corrupt_index_is_non_blocking(self) -> None:
        runs_root = self.root / "orphan-root"
        orphan = runs_root / "old-task"
        orphan.mkdir(parents=True)
        (orphan / "meta.json").write_text(
            json.dumps({"task_id": "old-task", "created_at": "2020-01-01T00:00:00Z"}),
            encoding="utf-8",
        )
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        self.index_file.write_text(
            json.dumps(
                {
                    "runs": [
                        {
                            "task_id": "old-task",
                            "repo": str(self.workdir),
                            "run_dir": str(orphan),
                            "status": "running",
                            "created_at": "2020-01-01T00:00:00Z",
                            "updated_at": "2020-01-01T00:00:00Z",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        with (
            mock.patch.dict(os.environ, {"HC_SUBAGENT_INDEX_PATH": str(self.index_file)}),
            mock.patch.object(hc, "list_all_hc_terminals", return_value=({}, None)),
            redirect_stdout(io.StringIO()),
        ):
            rc = hc.main(["prune", "--runs-root", str(runs_root), "--older-than", "1", "--json"])
        self.assertEqual(rc, 0)
        idx = json.loads(self.index_file.read_text(encoding="utf-8"))
        self.assertEqual(idx["runs"][0]["status"], "cleaned")

        # Corrupt index.json must warn and not block init
        self.index_file.write_text("{corrupt", encoding="utf-8")
        err = io.StringIO()
        with (
            mock.patch.dict(
                os.environ,
                {"HC_SUBAGENT_INDEX_PATH": str(self.index_file), "HC_SUBAGENT_NO_ARCHIVE": "1"},
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(err),
            mock.patch.object(hc, "collect_hc_subagent_version", return_value={}),
        ):
            rc = hc.main(
                ["init", "--task", "still-works", "--run-dir", str(self.root / "r2"), "--json"]
            )
        self.assertEqual(rc, 0)
        self.assertIn("warning:", err.getvalue())
        self.assertEqual(self.index_file.read_text(encoding="utf-8"), "{corrupt")


if __name__ == "__main__":
    unittest.main()
