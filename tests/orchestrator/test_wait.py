"""Pure-pytest tests for ADR-004 single-channel wait, profiles, auth grace, and capture."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

import pytest

from hitchmesh import herdr, orchestrator
from hitchmesh.orchestrator import artifacts
from hitchmesh.orchestrator.commands import wait as wait_cmd

from .conftest import cp, idle_cmd, run_wait_cli, write_artifact


def test_default_read_lines_in_adr_range() -> None:
    assert 600 <= orchestrator.DEFAULT_READ_LINES <= 800
    assert orchestrator.DEFAULT_READ_LINES == 700


def test_wait_dev_idle_with_prompt_mtime_auto_baseline(run_dir: Path) -> None:
    write_artifact(run_dir, "dev-prompt-r1.md", "# prompt\n", mtime=1000.0)
    write_artifact(
        run_dir,
        "dev-r1.md",
        "# Dev Report - Round 1\n\n## 改动文件清单\n- `a.py`: fix\n\n"
        "## 实际验证命令与输出\n- `pytest tests/ -q`: PASS\n  - 关键输出：`12 passed`\n",
        mtime=1050.0,
    )
    wait_resp = json.dumps({"state": "live", "status": {"state": "idle"}})
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "dev"}}),
        mock.patch.object(herdr, "run_cmd", return_value=cp(stdout=wait_resp)) as m_cmd,
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "t1a",
                "--run-dir",
                str(run_dir),
                "--expect",
                "dev-r1.md",
                "--json",
            ]
        )
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["reason"] == "ok"
    assert data["profile"] == "dev"
    assert data["since_source"] == "prompt_mtime:dev-prompt-r1.md"
    assert data["captured"] is False
    assert m_cmd.call_args.args[0][:5] == ["hc", "wait", "t1a", "--json", "--timeout"]


def test_wait_done_status_and_final_profile_pass(run_dir: Path) -> None:
    write_artifact(
        run_dir,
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
        mock.patch.object(herdr, "run_cmd", return_value=cp(stdout=wait_resp)),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "tcoord",
                "--run-dir",
                str(run_dir),
                "--expect",
                "final.md",
                "--since",
                "1900",
                "--json",
            ]
        )
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["profile"] == "final"
    assert data["checks"]["profile_ok"] is True


def test_wait_review_file_exists_fresh_valid_reused_without_overwrite(
    run_dir: Path,
) -> None:
    write_artifact(run_dir, "review-prompt-r1.md", "# review prompt\n", mtime=1000.0)
    original = (
        "# Review Report - Round 1\n\n"
        "- verdict: `PASS`\n"
        "- blocking_issues: `0`\n\n"
        "## P0 阻断项\n- 无阻断问题，改动范围合规，测试覆盖充分且通过。\n"
    )
    p = write_artifact(run_dir, "review-r1.md", original, mtime=1020.0)
    wait_resp = json.dumps({"state": "live", "status": {"state": "idle"}})
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
        mock.patch.object(herdr, "run_cmd", return_value=cp(stdout=wait_resp)) as m_cmd,
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "trev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--capture-review",
                "--json",
            ]
        )
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["captured"] is False
    # Only `hc wait` called; `hc read` not called because existing file is fresh and valid.
    assert m_cmd.call_count == 1
    assert p.read_text(encoding="utf-8") == original


def test_wait_profile_none_skips_content_checks(run_dir: Path) -> None:
    write_artifact(run_dir, "note.txt", "x" * 120, mtime=1500.0)
    wait_resp = json.dumps({"state": "live", "status": {"state": "idle"}})
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", return_value=cp(stdout=wait_resp)),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "t1",
                "--run-dir",
                str(run_dir),
                "--expect",
                "note.txt",
                "--profile",
                "none",
                "--since",
                "0",
                "--json",
            ]
        )
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["profile"] == "none"
    assert data["checks"]["fresh_ok"] is True


def test_missing_artifact_fails(run_dir: Path) -> None:
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", side_effect=idle_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "tdev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "dev-r1.md",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["ok"] is False
    assert data["checks"]["exists"] is False


def test_too_small_artifact_fails(run_dir: Path) -> None:
    write_artifact(run_dir, "dev-r1.md", "## 实际验证\n- pytest: PASS\n", mtime=2000.0)
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", side_effect=idle_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "tdev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "dev-r1.md",
                "--min-bytes",
                "100",
                "--since",
                "0",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["checks"]["size_ok"] is False


def test_stale_artifact_rejected_by_prompt_mtime(run_dir: Path) -> None:
    write_artifact(run_dir, "dev-prompt-r2.md", "# rework prompt\n", mtime=2000.0)
    write_artifact(
        run_dir,
        "dev-r2.md",
        "# Dev Report - Round 2\n\n## 实际验证命令与输出\n- `pytest`: PASS (all green, "
        + "detail " * 15
        + ")\n",
        mtime=1500.0,
    )
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", side_effect=idle_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "tdev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "dev-r2.md",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["checks"]["fresh_ok"] is False
    assert data["since_source"] == "prompt_mtime:dev-prompt-r2.md"


def test_dev_missing_verification_evidence_fails(run_dir: Path) -> None:
    write_artifact(
        run_dir,
        "dev-r1.md",
        "# Dev Report - Round 1\n\n## 改动文件清单\n- `foo.py`: edited some logic " * 5 + "\n",
        mtime=2000.0,
    )
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", side_effect=idle_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "tdev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "dev-r1.md",
                "--since",
                "0",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["checks"]["profile_ok"] is False
    assert len(data["checks"]["profile_issues"]) >= 1


@pytest.mark.parametrize(
    ("content", "expected_missing_field"),
    [
        (
            "# Final Delivery Report\n\n- status: `PASS`\n\n## 结论\n" + "ok " * 40 + "\n",
            "retro_recommended",
        ),
        (
            "# Final Delivery Report\n\n- retro_recommended: `yes`\n\n## 结论\n" + "ok " * 40 + "\n",
            "status",
        ),
    ],
)
def test_final_missing_retro_recommended_or_status_fails(
    run_dir: Path,
    content: str,
    expected_missing_field: str,
) -> None:
    write_artifact(run_dir, "final.md", content, mtime=2000.0)
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", side_effect=idle_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "tcoord",
                "--run-dir",
                str(run_dir),
                "--expect",
                "final.md",
                "--since",
                "0",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["checks"]["profile_ok"] is False
    assert expected_missing_field in " ".join(data["checks"]["profile_issues"])


def test_review_missing_verdict_fails(run_dir: Path) -> None:
    write_artifact(
        run_dir,
        "review-r1.md",
        "# Review Report - Round 1\n\nLooks like some code changed in foo.py. " * 4 + "\n",
        mtime=2000.0,
    )
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", side_effect=idle_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "trev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--since",
                "0",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["checks"]["profile_ok"] is False


@pytest.mark.parametrize(
    ("proc", "expected_reason"),
    [
        (
            cp(stdout=json.dumps({"state": "live", "status": {"state": "working"}})),
            "working",
        ),
        (
            cp(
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
            cp(
                stdout=json.dumps(
                    {"state": "live", "status": {"state": "error", "detail": "crash"}}
                )
            ),
            "error",
        ),
        (
            cp(stdout=json.dumps({"state": "exited", "status": {"state": "finished"}})),
            "exited",
        ),
        (
            cp(stdout=json.dumps({"reason": "timeout"}), returncode=124),
            "timeout",
        ),
    ],
    ids=["working", "blocked_permission", "error", "exited", "timeout"],
)
def test_non_idle_states_rejected(proc, expected_reason: str) -> None:
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", return_value=proc),
    ):
        rc, out, _ = run_wait_cli(["--terminal", "t1", "--json"])
    assert rc == 1
    data = json.loads(out)
    assert data["ok"] is False
    assert data["reason"] == expected_reason
    assert "hc read t1" in data["diagnostic"]


def test_blocked_auth_debounces_and_recovers_within_grace() -> None:
    responses = [
        cp(
            stdout=json.dumps(
                {
                    "state": "live",
                    "status": {
                        "state": "blocked",
                        "reason": "auth",
                        "detail": "OAuth login handshake",
                    },
                }
            )
        ),
        cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}})),
    ]
    mono_values = iter([100.0, 100.0, 102.0, 105.0, 105.0])
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", side_effect=responses),
        mock.patch.object(wait_cmd.time, "monotonic", side_effect=lambda: next(mono_values)),
        mock.patch.object(wait_cmd.time, "sleep") as m_sleep,
    ):
        rc, out, _ = run_wait_cli(["--terminal", "tauth", "--auth-grace", "15", "--json"])
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["auth_retries"] == 1
    m_sleep.assert_called_once()


def test_blocked_auth_fails_after_grace_expires() -> None:
    auth_proc = cp(
        stdout=json.dumps(
            {
                "state": "live",
                "status": {
                    "state": "blocked",
                    "reason": "auth",
                    "detail": "OAuth token required",
                },
            }
        )
    )
    mono_values = iter([100.0, 100.0, 120.0])
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", return_value=auth_proc),
        mock.patch.object(wait_cmd.time, "monotonic", side_effect=lambda: next(mono_values)),
    ):
        rc, out, _ = run_wait_cli(["--terminal", "tauth", "--auth-grace", "15", "--json"])
    assert rc == 1
    data = json.loads(out)
    assert data["ok"] is False
    assert data["reason"] == "blocked_auth_timeout"
    assert "OAuth token required" in data["diagnostic"]


def test_capture_review_extracts_last_report_and_writes_atomically(
    run_dir: Path,
) -> None:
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
    wait_proc = cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
    read_proc = cp(stdout=review_terminal_output)

    def fake_run_cmd(cmd, check=True):
        if cmd[:2] == ["hc", "wait"]:
            return wait_proc
        if cmd[:2] == ["hc", "read"]:
            assert cmd == ["hc", "read", "trev", "--lines", "700"]
            return read_proc
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
        mock.patch.object(herdr, "run_cmd", side_effect=fake_run_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "trev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--capture-review",
                "--json",
            ]
        )
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["captured"] is True
    assert data["reason"] == "ok_captured"
    written = (run_dir / "review-r1.md").read_text(encoding="utf-8")
    assert written.startswith("# Review Report - Round 1")
    assert "Earlier chat noise" not in written
    assert "\x1b[" not in written


def test_capture_review_invalid_output_refuses_to_write(run_dir: Path) -> None:
    target = run_dir / "review-r1.md"
    wait_proc = cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
    read_proc = cp(stdout="Some random terminal output without any verdict token. " * 4)

    def fake_run_cmd(cmd, check=True):
        return wait_proc if cmd[:2] == ["hc", "wait"] else read_proc

    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
        mock.patch.object(herdr, "run_cmd", side_effect=fake_run_cmd),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "trev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--capture-review",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["reason"] == "capture_validation_failed"
    assert not target.exists()


def test_resolve_terminal_by_task_ambiguous_raises(run_dir: Path) -> None:
    fake_terms = [
        {"address": "t1", "role": "dev", "state": "live"},
        {"address": "t2", "role": "review", "state": "live"},
    ]
    with mock.patch.object(herdr, "list_task_terminals", return_value=fake_terms):
        rc, _, err = run_wait_cli(["--task", "demo", "--run-dir", str(run_dir)])
    assert rc == 2
    assert "Multiple live terminals" in err


def test_resolve_terminal_by_task_and_role_succeeds(run_dir: Path) -> None:
    fake_terms = [
        {"address": "t1", "role": "dev", "state": "live"},
        {"address": "t2", "role": "review", "state": "live"},
    ]
    wait_proc = cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
    with (
        mock.patch.object(herdr, "list_task_terminals", return_value=fake_terms),
        mock.patch.object(herdr, "get_caller_info", return_value={}),
        mock.patch.object(herdr, "run_cmd", return_value=wait_proc),
    ):
        rc, out, _ = run_wait_cli(
            ["--task", "demo", "--role", "dev", "--run-dir", str(run_dir), "--json"]
        )
    assert rc == 0
    data = json.loads(out)
    assert data["terminal"] == "t1"
    assert data["role"] == "dev"


def test_real_flat_hc_wait_done_enriches_from_hc_get(run_dir: Path) -> None:
    p = run_dir / "dev-r1.md"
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
        mock.patch.object(herdr, "run_cmd", return_value=cp(stdout=flat_wait)),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "t16w",
                "--run-dir",
                str(run_dir),
                "--expect",
                "dev-r1.md",
                "--json",
            ]
        )
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["state"] == "live"
    assert data["status"] == "done"
    assert data["since_source"] == "terminal_created_ms"


def test_real_flat_hc_wait_exit_detected() -> None:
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
        mock.patch.object(herdr, "run_cmd", return_value=cp(stdout=flat_exit)),
    ):
        rc, out, _ = run_wait_cli(["--terminal", "t13g", "--json"])
    assert rc == 1
    data = json.loads(out)
    assert data["reason"] == "exited"
    assert "exit_code=0" in data["diagnostic"]


def test_real_flat_hc_wait_blocked_auth_via_status_msg_recovers() -> None:
    wait_responses = [
        cp(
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
        cp(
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
        {"state": "live", "status": {"state": "working"}},
        {
            "state": "live",
            "status": {"state": "blocked", "msg": "OAuth login handshake", "title": "Auth"},
        },
        {"state": "live", "status": {"state": "idle"}},
    ]
    mono_values = iter([100.0, 100.0, 102.0, 104.0, 104.0])
    with (
        mock.patch.object(herdr, "get_caller_info", side_effect=get_responses),
        mock.patch.object(herdr, "run_cmd", side_effect=wait_responses),
        mock.patch.object(wait_cmd.time, "monotonic", side_effect=lambda: next(mono_values)),
        mock.patch.object(wait_cmd.time, "sleep") as m_sleep,
    ):
        rc, out, _ = run_wait_cli(["--terminal", "tauth", "--auth-grace", "15", "--json"])
    assert rc == 0
    data = json.loads(out)
    assert data["ok"] is True
    assert data["auth_retries"] == 1
    m_sleep.assert_called_once()


def test_real_flat_hc_wait_blocked_permission_via_status_msg_fails() -> None:
    flat_blocked = cp(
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
        rc, out, _ = run_wait_cli(["--terminal", "tperm", "--json"])
    assert rc == 1
    data = json.loads(out)
    assert data["reason"] == "blocked"
    assert "permission required" in data["diagnostic"]


def test_review_prompt_echo_multi_choice_rejected(run_dir: Path) -> None:
    echoed = (
        "────────────────────────────────────\n"
        "> /plan Review with an explicit PASS or CHANGES_REQUESTED verdict.\n"
        "• verdict: PASS / CHANGES_REQUESTED\n"
        "Some incomplete output without a final decision. " * 4
    )
    target = run_dir / "review-r1.md"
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
                cp(stdout=json.dumps({"reason": "status", "status": "done"})),
                cp(stdout=echoed),
            ],
        ),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "trev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--capture-review",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["reason"] == "capture_validation_failed"
    assert not target.exists()


def test_review_r2_rejects_stale_r1_heading(run_dir: Path) -> None:
    multi_turn = (
        "# Review Report - Round 1\n"
        "- verdict: `PASS`\n"
        "- blocking_issues: `0`\n\n"
        "All checks passed in round 1. " * 4
        + "\n────────────────────────────────────\n"
        "> Round 2 re-review: Read review-prompt-r2.md\n"
        "Unexpected error before generating round 2 report.\n"
    )
    target = run_dir / "review-r2.md"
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
                cp(stdout=json.dumps({"reason": "status", "status": "done"})),
                cp(stdout=multi_turn),
            ],
        ),
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "trev",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r2.md",
                "--capture-review",
                "--json",
            ]
        )
    assert rc == 1
    data = json.loads(out)
    assert data["reason"] == "capture_validation_failed"
    assert not target.exists()

    _, round_err = artifacts._extract_review_report(
        "   Review Report — Round 1\n  • verdict: PASS\n", expected_round=2
    )
    assert round_err is not None
    assert "Round 1" in round_err


def test_tui_indented_heading_without_hash_extracted_and_chrome_stripped() -> None:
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
    extracted, round_err = artifacts._extract_review_report(raw, expected_round=1)
    assert round_err is None
    assert extracted.startswith("Review Report — Round 1")
    assert "How's the CLI experience" not in extracted
    assert "[hc] incomplete" not in extracted
    ok, issues = artifacts.validate_artifact_content(extracted, "review")
    assert ok is True, issues


def test_final_profile_bold_keys_accepted() -> None:
    text = "- **status**: `PASS`\n- **retro_recommended**: `no`\n"
    ok, issues = artifacts.validate_artifact_content(text, "final")
    assert ok is True, issues


def test_capture_without_expect_does_not_mark_captured_on_failure() -> None:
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
                cp(stdout=json.dumps({"reason": "status", "status": "idle"})),
                cp(stdout="short"),
            ],
        ),
    ):
        rc, out, _ = run_wait_cli(["--terminal", "trev", "--capture-review", "--json"])
    assert rc == 1
    data = json.loads(out)
    assert data["captured"] is False
    assert data["reason"] == "capture_validation_failed"


def test_deadline_stops_loop_and_non_finite_args_rejected() -> None:
    with pytest.raises(orchestrator.LauncherError):
        artifacts._parse_since_value("nan")
    with pytest.raises(orchestrator.LauncherError):
        artifacts._parse_since_value("inf")

    rc_inf, _, err_inf = run_wait_cli(["--terminal", "t1", "--timeout", "inf"])
    assert rc_inf == 2
    assert "finite" in err_inf

    rc_nan, _, err_nan = run_wait_cli(["--terminal", "t1", "--auth-grace", "nan"])
    assert rc_nan == 2
    assert "finite" in err_nan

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
            return_value=cp(stdout=json.dumps({"reason": "status", "status": "blocked"})),
        ) as m_cmd,
        mock.patch.object(wait_cmd.time, "monotonic", side_effect=lambda: next(mono_values)),
        mock.patch.object(wait_cmd.time, "sleep") as m_sleep,
    ):
        rc, out, _ = run_wait_cli(
            ["--terminal", "tauth", "--timeout", "2", "--auth-grace", "15", "--json"]
        )
    assert rc == 1
    assert json.loads(out)["reason"] == "timeout"
    assert m_cmd.call_count == 1
    m_sleep.assert_called_once_with(1.0)
