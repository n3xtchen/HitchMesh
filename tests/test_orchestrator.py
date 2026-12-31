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

from hitchmesh import adapters, herdr, orchestrator as hc, session, wiring


def setUpModule() -> None:
    wiring.configure_default_orchestrator()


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
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "dev"}}),
            mock.patch.object(herdr, "run_cmd", return_value=_cp(stdout=wait_resp)) as m_cmd,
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", return_value=_cp(stdout=wait_resp)),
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
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(herdr, "run_cmd", return_value=_cp(stdout=wait_resp)) as m_cmd,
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", return_value=_cp(stdout=wait_resp)),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=self._idle_cmd),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=self._idle_cmd),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=self._idle_cmd),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=self._idle_cmd),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=self._idle_cmd),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=self._idle_cmd),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=self._idle_cmd),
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
                    mock.patch.object(herdr, "get_caller_info", return_value={}),
                    mock.patch.object(herdr, "run_cmd", return_value=proc),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", side_effect=responses),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", return_value=auth_proc),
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
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(herdr, "run_cmd", side_effect=fake_run_cmd),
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
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(herdr, "run_cmd", side_effect=fake_run_cmd),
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
        with mock.patch.object(herdr, "list_task_terminals", return_value=fake_terms):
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
            mock.patch.object(herdr, "list_task_terminals", return_value=fake_terms),
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", return_value=wait_proc),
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
            "labels": {"hm.role": "dev"},
            "status": {"app": "agy", "msg": "ready", "state": "done", "title": "done"},
        }
        with (
            mock.patch.object(herdr, "get_caller_info", return_value=hc_get),
            mock.patch.object(herdr, "run_cmd", return_value=_cp(stdout=flat_wait)),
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
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "run_cmd", return_value=_cp(stdout=flat_exit)),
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
            mock.patch.object(herdr, "get_caller_info", side_effect=get_responses),
            mock.patch.object(herdr, "run_cmd", side_effect=wait_responses),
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
            mock.patch.object(herdr, "get_caller_info", side_effect=get_responses),
            mock.patch.object(herdr, "run_cmd", return_value=flat_blocked),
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
                herdr,
                "get_caller_info",
                return_value={"state": "live", "labels": {"hm.role": "review"}},
            ),
            mock.patch.object(
                herdr,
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
                herdr,
                "get_caller_info",
                return_value={"state": "live", "labels": {"hm.role": "review"}},
            ),
            mock.patch.object(
                herdr,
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
                herdr,
                "get_caller_info",
                return_value={"state": "live", "labels": {"hm.role": "review"}},
            ),
            mock.patch.object(
                herdr,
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
                herdr,
                "get_caller_info",
                side_effect=[
                    {"state": "live"},
                    {"state": "live", "status": {"state": "blocked", "msg": "OAuth login"}},
                ],
            ),
            mock.patch.object(
                herdr,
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
                mock.patch.dict(os.environ, {"HM_INDEX_PATH": str(index_file)}),
                mock.patch.object(wiring, "soft_register_task"),
                mock.patch.object(hc.workspace, "collect_hitchmesh_version", return_value={"commit": "abc"}),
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
            self.assertIn("hm term keys", task_md)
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
            "HM_INDEX_PATH": str(self.index_file),
            "HM_RUN_DIR": str(self.run_dir),
            "HM_NO_ARCHIVE": "1",
        }
        with mock.patch.dict(os.environ, env):
            # 1. init -> status=running
            out = io.StringIO()
            with (
                redirect_stdout(out),
                mock.patch.object(hc.workspace, "collect_hitchmesh_version", return_value={"commit": "abc"}),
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
                mock.patch.object(herdr, "detect_herdr_space", return_value=("sp1", None)),
                mock.patch.object(herdr, "match_template", return_value=(None, None)),
                mock.patch.object(
                    herdr,
                    "run_json_cmd",
                    return_value={"address": "t-rev", "state": "live", "first_message": {"sent": True}},
                ),
                mock.patch.object(
                    herdr,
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
                mock.patch.object(herdr, "get_caller_info", return_value={"state": "live"}),
                mock.patch.object(
                    herdr,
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
                mock.patch.object(herdr, "list_task_terminals", return_value=[]),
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
            mock.patch.dict(os.environ, {"HM_INDEX_PATH": str(self.index_file)}),
            mock.patch.object(herdr, "list_all_hc_terminals", return_value=({}, None)),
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
                {"HM_INDEX_PATH": str(self.index_file), "HM_NO_ARCHIVE": "1"},
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(err),
            mock.patch.object(hc.workspace, "collect_hitchmesh_version", return_value={}),
        ):
            rc = hc.main(
                ["init", "--task", "still-works", "--run-dir", str(self.root / "r2"), "--json"]
            )
        self.assertEqual(rc, 0)
        self.assertIn("warning:", err.getvalue())
        self.assertEqual(self.index_file.read_text(encoding="utf-8"), "{corrupt")


class TestReviewHookSpawnAndThreeTierWait(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="hm-review-hook-test-")
        self.root = Path(self.tmp.name).resolve()
        self.workdir = self.root / "repo"
        self.workdir.mkdir()
        self.run_dir = self.root / "runs" / "rev-demo"
        self.run_dir.mkdir(parents=True)
        self.cfg_path = self.root / "config.json"
        self.cfg_path.write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_spawn_dry(
        self,
        argv: list[str],
        *,
        hc_supports_env: bool = False,
        templates: list[str] | None = None,
        template_specs: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        specs = template_specs if template_specs is not None else {t: "" for t in (templates or [])}
        with (
            redirect_stdout(out),
            redirect_stderr(err),
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "list_hc_templates", return_value=(list(specs.keys()), None)),
            mock.patch.object(herdr, "list_hc_template_specs", return_value=(specs, None)),
            mock.patch.object(herdr, "_hc_run_supports_env", return_value=hc_supports_env),
        ):
            rc = hc.main(["spawn", "--config", str(self.cfg_path), "--dry-run", "--json", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_spawn_review_env_injection_and_role_isolation(self) -> None:
        # 1. review role with existing run_dir & hc run without --env -> env wrapper preserves --mode plan
        rc, out, _ = self._run_spawn_dry(
            [
                "--role",
                "review",
                "--task",
                "rev-demo",
                "--run-dir",
                str(self.run_dir),
                "--cwd",
                str(self.workdir),
                "--cli",
                "agy",
                "--prompt",
                "Review R1",
            ],
            hc_supports_env=False,
        )
        self.assertEqual(rc, 0)
        data = json.loads(out)
        cmd = data["command"]
        sep_idx = cmd.index("--")
        self.assertEqual(
            cmd[sep_idx + 1 : sep_idx + 5],
            ["env", "HM_ROLE=review", f"HM_RUN_DIR={self.run_dir}", "agy"],
        )
        self.assertIn("--mode", cmd)
        self.assertIn("plan", cmd)
        self.assertEqual(
            data["env"],
            {"HM_ROLE": "review", "HM_RUN_DIR": str(self.run_dir)},
        )

        # 2. review role with hc run supporting --env -> passes --env before --
        rc2, out2, _ = self._run_spawn_dry(
            [
                "--role",
                "review",
                "--task",
                "rev-demo",
                "--run-dir",
                str(self.run_dir),
                "--cwd",
                str(self.workdir),
                "--cli",
                "pi",
                "--prompt",
                "Review R1",
            ],
            hc_supports_env=True,
        )
        self.assertEqual(rc2, 0)
        data2 = json.loads(out2)
        cmd2 = data2["command"]
        sep_idx2 = cmd2.index("--")
        self.assertIn("--env", cmd2[:sep_idx2])
        self.assertIn("HM_ROLE=review", cmd2[:sep_idx2])
        self.assertIn(f"HM_RUN_DIR={self.run_dir}", cmd2[:sep_idx2])
        self.assertEqual(cmd2[sep_idx2 + 1], "pi")
        self.assertIn("--exclude-tools", cmd2)

        # 3a. Default template `reviewer` with expandable CLI command (no hc run --env):
        # expands template preserving --mode plan --model and wraps with `env HM_ROLE=review HM_RUN_DIR=...`
        rc_tmpl_exp, out_tmpl_exp, err_tmpl_exp = self._run_spawn_dry(
            [
                "--role",
                "review",
                "--task",
                "rev-demo",
                "--run-dir",
                str(self.run_dir),
                "--cwd",
                str(self.workdir),
                "--prompt",
                "Review R1",
            ],
            hc_supports_env=False,
            template_specs={"reviewer": "agy --mode plan --model gemini-4-neon-high"},
        )
        self.assertEqual(rc_tmpl_exp, 0, err_tmpl_exp)
        data_tmpl_exp = json.loads(out_tmpl_exp)
        sep_te = data_tmpl_exp["command"].index("--")
        self.assertEqual(
            data_tmpl_exp["command"][sep_te + 1 :],
            [
                "env",
                "HM_ROLE=review",
                f"HM_RUN_DIR={self.run_dir}",
                "agy",
                "--mode",
                "plan",
                "--model",
                "gemini-4-neon-high",
                "-i",
                "Review R1",
            ],
        )
        self.assertEqual(
            data_tmpl_exp["env"],
            {"HM_ROLE": "review", "HM_RUN_DIR": str(self.run_dir)},
        )

        # 3b. Auto-matched template with opaque command falls back to build_cli_command + env wrapper
        rc_tmpl_auto, out_tmpl_auto, _ = self._run_spawn_dry(
            [
                "--role",
                "review",
                "--task",
                "rev-demo",
                "--run-dir",
                str(self.run_dir),
                "--cwd",
                str(self.workdir),
                "--prompt",
                "Review R1",
            ],
            hc_supports_env=False,
            template_specs={"reviewer": "custom-wrapper --flag"},
        )
        self.assertEqual(rc_tmpl_auto, 0)
        data_tmpl_auto = json.loads(out_tmpl_auto)
        sep_ta = data_tmpl_auto["command"].index("--")
        self.assertEqual(
            data_tmpl_auto["command"][sep_ta + 1 : sep_ta + 4],
            ["env", "HM_ROLE=review", f"HM_RUN_DIR={self.run_dir}"],
        )
        self.assertEqual(
            data_tmpl_auto["env"],
            {"HM_ROLE": "review", "HM_RUN_DIR": str(self.run_dir)},
        )

        # 3c. Explicit --template with opaque command warns and does not prepend `env`
        rc_tmpl, out_tmpl, err_tmpl = self._run_spawn_dry(
            [
                "--role",
                "review",
                "--task",
                "rev-demo",
                "--run-dir",
                str(self.run_dir),
                "--cwd",
                str(self.workdir),
                "--template",
                "reviewer",
                "--prompt",
                "Review R1",
            ],
            hc_supports_env=False,
            template_specs={"reviewer": "custom-wrapper --flag"},
        )
        self.assertEqual(rc_tmpl, 0)
        data_tmpl = json.loads(out_tmpl)
        sep_t = data_tmpl["command"].index("--")
        self.assertEqual(data_tmpl["command"][sep_t + 1], "reviewer")
        self.assertIn("does not support --env", err_tmpl)

        # 4. Non-review roles (dev/fix/coord) NEVER inject HM_ROLE or HM_RUN_DIR
        for role in ("dev", "fix", "coord"):
            rc_nr, out_nr, _ = self._run_spawn_dry(
                [
                    "--role",
                    role,
                    "--task",
                    "rev-demo",
                    "--run-dir",
                    str(self.run_dir),
                    "--cwd",
                    str(self.workdir),
                    "--cli",
                    "agy",
                    "--prompt",
                    "Do work",
                ],
                hc_supports_env=False,
            )
            self.assertEqual(rc_nr, 0)
            data_nr = json.loads(out_nr)
            self.assertNotIn("env", data_nr)
            self.assertNotIn("HM_ROLE=review", data_nr["command"])
            self.assertNotIn(f"HM_RUN_DIR={self.run_dir}", data_nr["command"])

        # 5. review role when run_dir does not exist -> no injection
        missing_dir = self.root / "runs" / "does-not-exist"
        rc_miss, out_miss, _ = self._run_spawn_dry(
            [
                "--role",
                "review",
                "--run-dir",
                str(missing_dir),
                "--cwd",
                str(self.workdir),
                "--cli",
                "agy",
                "--prompt",
                "Review",
            ],
            hc_supports_env=False,
        )
        self.assertEqual(rc_miss, 0)
        data_miss = json.loads(out_miss)
        self.assertNotIn("env", data_miss)
        self.assertNotIn("HM_ROLE=review", data_miss["command"])

    def test_spawn_review_writes_terminal_pointer_and_hides_from_artifacts(self) -> None:
        prompt_file = self.run_dir / "review-prompt-r2.md"
        prompt_file.write_text("# Review prompt R2\n", encoding="utf-8")
        out = io.StringIO()
        with (
            redirect_stdout(out),
            mock.patch.object(herdr, "get_caller_info", return_value={}),
            mock.patch.object(herdr, "list_hc_templates", return_value=([], None)),
            mock.patch.object(herdr, "_hc_run_supports_env", return_value=False),
            mock.patch.object(
                herdr,
                "run_json_cmd",
                return_value={"address": "t-rev9", "state": "live", "first_message": {"sent": True}},
            ),
            mock.patch.object(hc.workspace, "upsert_run_index"),
            mock.patch.object(wiring, "soft_register_task"),
            mock.patch.object(wiring, "soft_bind_task"),
        ):
            rc = hc.main(
                [
                    "spawn",
                    "--config",
                    str(self.cfg_path),
                    "--role",
                    "review",
                    "--task",
                    "rev-demo",
                    "--run-dir",
                    str(self.run_dir),
                    "--cwd",
                    str(self.workdir),
                    "--cli",
                    "agy",
                    "--prompt-file",
                    str(prompt_file),
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        spawn_payload = json.loads(out.getvalue())
        self.assertEqual(
            spawn_payload["env"],
            {"HM_ROLE": "review", "HM_RUN_DIR": str(self.run_dir)},
        )
        ptr = self.run_dir / ".review-target.t-rev9"
        self.assertTrue(ptr.is_file())
        self.assertEqual(ptr.read_text(encoding="utf-8").strip(), "review-r2.md")
        self.assertNotIn(".review-target.t-rev9", hc.list_task_artifacts(self.run_dir))

    def test_hc_run_supports_env_probing(self) -> None:
        with mock.patch.object(
            herdr, "run_cmd", return_value=_cp(stdout="Usage: hc run [--env KEY=VAL] ...", returncode=0)
        ):
            self.assertTrue(herdr._hc_run_supports_env())
        with mock.patch.object(
            herdr, "run_cmd", return_value=_cp(stdout="Usage: hc run [--bg] [--label K=V]", returncode=0)
        ):
            self.assertFalse(herdr._hc_run_supports_env())
        # Non-zero exit code must return False even if stderr mentions --env
        with mock.patch.object(
            herdr, "run_cmd", return_value=_cp(stderr="error: unknown flag --env", returncode=2)
        ):
            self.assertFalse(herdr._hc_run_supports_env())

    def test_wait_canonical_tid_absolute_expect_pointer_cleanup_and_transcript_freshness(self) -> None:
        idle_resp = _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
        valid_r2 = (
            "# Review Report - Round 2\n\n"
            "- verdict: `PASS`\n"
            "- blocking_issues: `0`\n\n"
            "## Summary\n" + "Round 2 verified cleanly after rework. " * 4 + "\n"
        )
        abs_r2 = self.run_dir / "review-r2.md"

        # 1. Passing terminal alias `--terminal review-demo` and absolute `--expect` (without --task/--run-dir)
        # resolves canonical_tid="t18w", writes `.review-target.t18w` during wait, passes `t18w` & `min_mtime`
        # to Tier 2 session transcript, and cleans up `.review-target.t18w` on success.
        seen_pointer_during_wait: list[str] = []

        def fake_run_cmd(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
            ptr_file = self.run_dir / ".review-target.t18w"
            if ptr_file.is_file():
                seen_pointer_during_wait.append(ptr_file.read_text(encoding="utf-8").strip())
            return idle_resp

        with (
            mock.patch.object(
                herdr,
                "get_caller_info",
                return_value={"address": "t18w", "state": "live", "labels": {"hm.role": "review"}},
            ),
            mock.patch.object(herdr, "run_cmd", side_effect=fake_run_cmd),
            mock.patch.object(
                session,
                "validate_record",
                return_value=({"agent": "agy", "session_id": "conv-r2"}, ""),
            ) as m_val,
            mock.patch.object(
                adapters.get_adapter("agy"),
                "extract_last_assistant_text",
                return_value=valid_r2,
            ) as m_ext,
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "review-demo",
                    "--expect",
                    str(abs_r2),
                    "--since",
                    "1500",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["checks"]["capture_source"], "session_transcript")
        self.assertEqual(seen_pointer_during_wait, ["review-r2.md"])
        # Canonical ID passed to session.validate_record (not alias "review-demo")
        self.assertEqual(m_val.call_args.args[0], "t18w")
        # min_mtime=1500.0 passed to extract_last_assistant_text
        self.assertEqual(m_ext.call_args.kwargs.get("min_mtime"), 1500.0)
        # Pointer cleaned up after successful convergence
        self.assertFalse((self.run_dir / ".review-target.t18w").exists())
        self.assertFalse((self.run_dir / ".review-target.review-demo").exists())

    def test_wait_three_tier_priority_disk_transcript_terminal(self) -> None:
        idle_resp = _cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
        valid_report = (
            "# Review Report - Round 1\n\n"
            "- verdict: `PASS`\n"
            "- blocking_issues: `0`\n\n"
            "## Summary\n" + "Everything looks clean and well-tested. " * 4 + "\n"
        )

        # Tier 1: Disk hit (fresh valid file from Hook) -> capture_source == "disk", no transcript or hc read
        p1 = self.run_dir / "review-r1.md"
        p1.write_text(valid_report, encoding="utf-8")
        os.utime(p1, (2000.0, 2000.0))
        with (
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(herdr, "run_cmd", return_value=idle_resp) as m_cmd,
            mock.patch.object(session, "validate_record") as m_sess,
        ):
            rc, out, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev1",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--since",
                    "1000",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0)
        d1 = json.loads(out)
        self.assertEqual(d1["checks"]["capture_source"], "disk")
        self.assertFalse(d1["captured"])
        self.assertEqual(m_cmd.call_count, 1)
        m_sess.assert_not_called()

        # Tier 2 (agy): Missing disk file -> extracts from agy session transcript, hc read NOT called
        p1.unlink()
        with (
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(herdr, "run_cmd", return_value=idle_resp) as m_cmd2,
            mock.patch.object(
                session,
                "validate_record",
                return_value=({"agent": "agy", "session_id": "conv-123"}, ""),
            ),
            mock.patch.object(
                adapters.get_adapter("agy"),
                "extract_last_assistant_text",
                return_value=valid_report,
            ),
        ):
            rc2, out2, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev1",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--since",
                    "1000",
                    "--json",
                ]
            )
        self.assertEqual(rc2, 0)
        d2 = json.loads(out2)
        self.assertTrue(d2["captured"])
        self.assertEqual(d2["checks"]["capture_source"], "session_transcript")
        self.assertEqual(d2["checks"]["session_agent"], "agy")
        self.assertEqual(m_cmd2.call_count, 1)  # only hc wait; hc read skipped!
        self.assertIn("verdict: `PASS`", p1.read_text(encoding="utf-8"))

        # Tier 2 (pi): Missing disk file -> extracts from pi session transcript
        p1.unlink()
        with (
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(herdr, "run_cmd", return_value=idle_resp) as m_cmd_pi,
            mock.patch.object(
                session,
                "validate_record",
                return_value=({"agent": "pi", "session_id": "pi-sess-456"}, ""),
            ),
            mock.patch.object(
                adapters.get_adapter("pi"),
                "extract_last_assistant_text",
                return_value=valid_report,
            ),
        ):
            rc_pi, out_pi, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev-pi",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--since",
                    "1000",
                    "--json",
                ]
            )
        self.assertEqual(rc_pi, 0)
        d_pi = json.loads(out_pi)
        self.assertEqual(d_pi["checks"]["capture_source"], "session_transcript")
        self.assertEqual(d_pi["checks"]["session_agent"], "pi")
        self.assertEqual(m_cmd_pi.call_count, 1)

        # Tier 3 fallback: invalid transcript (missing verdict) does NOT write, falls back to hc read
        p1.unlink()
        with (
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(
                herdr,
                "run_cmd",
                side_effect=[idle_resp, _cp(stdout=valid_report)],
            ) as m_cmd3,
            mock.patch.object(
                session,
                "validate_record",
                return_value=({"agent": "agy", "session_id": "conv-bad"}, ""),
            ),
            mock.patch.object(
                adapters.get_adapter("agy"),
                "extract_last_assistant_text",
                return_value="Incomplete draft without verdict line " * 5,
            ),
        ):
            rc3, out3, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev1",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--since",
                    "1000",
                    "--json",
                ]
            )
        self.assertEqual(rc3, 0)
        d3 = json.loads(out3)
        self.assertTrue(d3["captured"])
        self.assertEqual(d3["checks"]["capture_source"], "terminal_read")
        self.assertEqual(m_cmd3.call_count, 2)  # hc wait + hc read
        self.assertIn("verdict: `PASS`", p1.read_text(encoding="utf-8"))

        # Both Tier 2 and Tier 3 fail validation -> refuses to overwrite existing stale file
        stale_content = "# Old Stale Content\n- verdict: `PASS`\n" + "old " * 30 + "\n"
        p1.write_text(stale_content, encoding="utf-8")
        os.utime(p1, (500.0, 500.0))
        with (
            mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
            mock.patch.object(
                herdr,
                "run_cmd",
                side_effect=[idle_resp, _cp(stdout="still invalid without verdict " * 5)],
            ),
            mock.patch.object(
                session,
                "validate_record",
                return_value=(None, "no session record"),
            ),
        ):
            rc4, out4, _ = _run_wait_cli(
                [
                    "--terminal",
                    "trev1",
                    "--run-dir",
                    str(self.run_dir),
                    "--expect",
                    "review-r1.md",
                    "--since",
                    "1000",
                    "--capture-review",
                    "--json",
                ]
            )
        self.assertEqual(rc4, 1)
        d4 = json.loads(out4)
        self.assertEqual(d4["reason"], "capture_validation_failed")
        self.assertEqual(p1.read_text(encoding="utf-8"), stale_content)


if __name__ == "__main__":
    unittest.main()
