"""Shared fixtures and helpers for pure-pytest orchestrator test suite."""

from __future__ import annotations

import io
import json
import os
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from hitchmesh import orchestrator, wiring


@pytest.fixture(autouse=True)
def _configure_orchestrator_wiring() -> None:
    """Ensure default Herdr/Transcript/Archive wiring is active for each test."""
    wiring.configure_default_orchestrator()


def cp(
    stdout: str = "",
    stderr: str = "",
    returncode: int = 0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["hc"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def idle_cmd(*_args, **_kwargs) -> subprocess.CompletedProcess[str]:
    return cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))


def run_wait_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = orchestrator.main(["wait", *argv])
    return rc, out.getvalue(), err.getvalue()


def write_artifact(
    run_dir: Path,
    name: str,
    content: str,
    mtime: float | None = None,
) -> Path:
    path = run_dir / name
    path.write_text(content, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    d = tmp_path / "task-run"
    d.mkdir(parents=True)
    return d
