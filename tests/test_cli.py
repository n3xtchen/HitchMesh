"""Smoke tests for top-level `hm` CLI routing and adapter registry."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import subprocess
import sys
import unittest

from hitchmesh import cli
from hitchmesh.adapters import get_adapter, list_adapters

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestCliAndAdapters(unittest.TestCase):
    def test_adapters_registered(self) -> None:
        names = [a.name for a in list_adapters()]
        self.assertIn("agy", names)
        self.assertIn("pi", names)
        self.assertIsNotNone(get_adapter("agy"))
        self.assertIsNotNone(get_adapter("pi"))
        self.assertIsNone(get_adapter("nonexistent"))

    def test_cli_version(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["version"])
        self.assertEqual(rc, 0)
        self.assertIn("hitchmesh", out.getvalue())

    def test_cli_help_lists_core_commands(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["--help"])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        for token in ("term", "session", "bundle", "case", "extract", "agy", "pi"):
            self.assertIn(token, text)

    def test_cli_unknown_command_returns_2(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            rc = cli.main(["does-not-exist"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown command", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_cli_extract_missing_agent_prints_usage_to_stderr(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            rc = cli.main(["extract"])
        self.assertEqual(rc, 2)
        self.assertIn("Usage: hm extract", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_cli_extract_unknown_agent_returns_2(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = cli.main(["extract", "unknown-agent"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown agent", err.getvalue())

    def test_cli_term_help_returns_0(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["term", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("hm term", out.getvalue())

    def test_bin_hm_entrypoint(self) -> None:
        bin_hm = REPO_ROOT / "bin" / "hm"
        proc = subprocess.run(
            [str(bin_hm), "version"],
            cwd="/tmp",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("hitchmesh", proc.stdout)

    def test_python_module_entrypoint(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "hitchmesh", "version"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("hitchmesh", proc.stdout)
