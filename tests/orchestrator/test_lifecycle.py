"""Pure-pytest tests for orchestrator init, global index, meta backfill, prune, and core helpers."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest

from hitchmesh import herdr, orchestrator, wiring
from hitchmesh.orchestrator import cli_builder, workspace

from .conftest import cp, run_wait_cli


def test_init_writes_adr004_task_md_and_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_dir = tmp_path / "run"
    index_file = tmp_path / "state" / "index.json"
    monkeypatch.setenv("HM_INDEX_PATH", str(index_file))
    out = io.StringIO()
    with (
        redirect_stdout(out),
        mock.patch.object(wiring, "soft_register_task"),
        mock.patch.object(workspace, "collect_hitchmesh_version", return_value={"commit": "abc"}),
    ):
        rc = orchestrator.main(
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
    assert rc == 0
    task_md = (run_dir / "task.md").read_text(encoding="utf-8")
    assert "ADR-004 单通道等待" in task_md
    assert "retro_recommended" in task_md
    assert "hm term keys" in task_md

    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["task_id"] == "demo-task"
    assert meta["terminals"] == []
    assert meta["updated_at"] == meta["created_at"]

    index_data = json.loads(index_file.read_text(encoding="utf-8"))
    assert len(index_data["runs"]) == 1
    assert index_data["runs"][0]["task_id"] == "demo-task"
    assert index_data["runs"][0]["status"] == "running"


def test_core_helpers() -> None:
    assert orchestrator.validate_task_id("adr-004-wait") == "adr-004-wait"
    with pytest.raises(orchestrator.LauncherError):
        orchestrator.validate_task_id("../bad")
    assert workspace.check_artifact_warnings(["dev-r1.md"]) == [
        "missing dev-prompt-r1.md for dev-r1.md"
    ]
    cmd = cli_builder.build_cli_command(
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
    assert "--mode" in cmd
    assert "plan" in cmd


def test_init_spawn_wait_final_cleanup_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workdir = tmp_path / "repo"
    workdir.mkdir()
    run_dir = tmp_path / "runs" / "idx-demo"
    index_file = tmp_path / "state" / "index.json"

    monkeypatch.setenv("HM_INDEX_PATH", str(index_file))
    monkeypatch.setenv("HM_RUN_DIR", str(run_dir))
    monkeypatch.setenv("HM_NO_ARCHIVE", "1")

    # 1. init -> status=running
    with (
        redirect_stdout(io.StringIO()),
        mock.patch.object(workspace, "collect_hitchmesh_version", return_value={"commit": "abc"}),
    ):
        rc = orchestrator.main(
            [
                "init",
                "--task",
                "idx-demo",
                "--workdir",
                str(workdir),
                "--parent",
                "t0",
                "--json",
            ]
        )
    assert rc == 0
    idx = json.loads(index_file.read_text(encoding="utf-8"))
    assert idx["runs"][0]["status"] == "running"
    assert idx["runs"][0]["root_terminal"] == "t0"

    # 2. spawn -> backfills meta.json terminals & refreshes index.json
    with (
        redirect_stdout(io.StringIO()),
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
        rc = orchestrator.main(
            [
                "spawn",
                "--role",
                "review",
                "--task",
                "idx-demo",
                "--cwd",
                str(workdir),
                "--cli",
                "agy",
                "--model",
                "gemini-4-neon-high",
                "--prompt",
                "Review round 1",
                "--json",
            ]
        )
    assert rc == 0
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert len(meta["terminals"]) == 1
    assert meta["terminals"][0]["terminal_id"] == "t-rev"
    assert meta["terminals"][0]["role"] == "review"
    assert meta["terminals"][0]["model"] == "gemini-4-neon-high"
    assert meta["terminals"][0]["read_only"] is True

    idx = json.loads(index_file.read_text(encoding="utf-8"))
    assert len(idx["runs"]) == 1
    assert idx["runs"][0]["space_id"] == "sp1"

    # 3. wait final -> status=done
    (run_dir / "final.md").write_text(
        "# Final\n- status: PASS\n- retro_recommended: no\nAll good and verified cleanly with passing tests.\n"
        + ("x" * 80),
        encoding="utf-8",
    )
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"state": "live"}),
        mock.patch.object(
            herdr,
            "run_cmd",
            return_value=cp(stdout=json.dumps({"state": "live", "status": {"state": "done"}})),
        ),
    ):
        rc, _, _ = run_wait_cli(
            [
                "--terminal",
                "tcoord",
                "--task",
                "idx-demo",
                "--run-dir",
                str(run_dir),
                "--expect",
                "final.md",
                "--since",
                "0",
                "--json",
            ]
        )
    assert rc == 0
    idx = json.loads(index_file.read_text(encoding="utf-8"))
    assert idx["runs"][0]["status"] == "done"

    # 4. cleanup --clean-dir -> status=cleaned
    with (
        redirect_stdout(io.StringIO()),
        mock.patch.object(herdr, "list_task_terminals", return_value=[]),
    ):
        rc = orchestrator.main(["cleanup", "--task", "idx-demo", "--clean-dir", "--json"])
    assert rc == 0
    assert not run_dir.exists()
    idx = json.loads(index_file.read_text(encoding="utf-8"))
    assert idx["runs"][0]["status"] == "cleaned"


def test_prune_marks_index_cleaned_and_corrupt_index_is_non_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workdir = tmp_path / "repo"
    workdir.mkdir()
    index_file = tmp_path / "state" / "index.json"
    runs_root = tmp_path / "orphan-root"
    orphan = runs_root / "old-task"
    orphan.mkdir(parents=True)
    (orphan / "meta.json").write_text(
        json.dumps({"task_id": "old-task", "created_at": "2020-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    index_file.parent.mkdir(parents=True, exist_ok=True)
    index_file.write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "task_id": "old-task",
                        "repo": str(workdir),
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
    monkeypatch.setenv("HM_INDEX_PATH", str(index_file))
    with (
        mock.patch.object(herdr, "list_all_hc_terminals", return_value=({}, None)),
        redirect_stdout(io.StringIO()),
    ):
        rc = orchestrator.main(["prune", "--runs-root", str(runs_root), "--older-than", "1", "--json"])
    assert rc == 0
    idx = json.loads(index_file.read_text(encoding="utf-8"))
    assert idx["runs"][0]["status"] == "cleaned"

    # Corrupt index.json must warn and not block init
    index_file.write_text("{corrupt", encoding="utf-8")
    monkeypatch.setenv("HM_NO_ARCHIVE", "1")
    err = io.StringIO()
    with (
        redirect_stdout(io.StringIO()),
        redirect_stderr(err),
        mock.patch.object(workspace, "collect_hitchmesh_version", return_value={}),
    ):
        rc = orchestrator.main(
            ["init", "--task", "still-works", "--run-dir", str(tmp_path / "r2"), "--json"]
        )
    assert rc == 0
    assert "warning:" in err.getvalue()
    assert index_file.read_text(encoding="utf-8") == "{corrupt"
