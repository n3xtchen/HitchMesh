"""Pure-pytest tests for ADR-0005 review hook env injection, pointers, and 3-tier wait."""

from __future__ import annotations

import io
import json
import os
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest

from hitchmesh import adapters, herdr, orchestrator, session, wiring
from hitchmesh.orchestrator import workspace

from .conftest import cp, run_wait_cli


@pytest.fixture
def review_env_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path.resolve()
    workdir = root / "repo"
    workdir.mkdir()
    run_dir = root / "runs" / "rev-demo"
    run_dir.mkdir(parents=True)
    cfg_path = root / "config.json"
    cfg_path.write_text("{}", encoding="utf-8")
    return workdir, run_dir, cfg_path


def _run_spawn_dry(
    cfg_path: Path,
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
        rc = orchestrator.main(["spawn", "--config", str(cfg_path), "--dry-run", "--json", *argv])
    return rc, out.getvalue(), err.getvalue()


def test_spawn_review_env_injection_and_role_isolation(
    review_env_fixture: tuple[Path, Path, Path],
) -> None:
    workdir, run_dir, cfg_path = review_env_fixture

    # 1. review role with existing run_dir & hc run without --env -> env wrapper preserves --mode plan
    rc, out, _ = _run_spawn_dry(
        cfg_path,
        [
            "--role",
            "review",
            "--task",
            "rev-demo",
            "--run-dir",
            str(run_dir),
            "--cwd",
            str(workdir),
            "--cli",
            "agy",
            "--prompt",
            "Review R1",
        ],
        hc_supports_env=False,
    )
    assert rc == 0
    data = json.loads(out)
    cmd = data["command"]
    sep_idx = cmd.index("--")
    assert cmd[sep_idx + 1 : sep_idx + 5] == [
        "env",
        "HM_ROLE=review",
        f"HM_RUN_DIR={run_dir}",
        "agy",
    ]
    assert "--mode" in cmd
    assert "plan" in cmd
    assert data["env"] == {"HM_ROLE": "review", "HM_RUN_DIR": str(run_dir)}

    # 2. review role with hc run supporting --env -> passes --env before --
    rc2, out2, _ = _run_spawn_dry(
        cfg_path,
        [
            "--role",
            "review",
            "--task",
            "rev-demo",
            "--run-dir",
            str(run_dir),
            "--cwd",
            str(workdir),
            "--cli",
            "pi",
            "--prompt",
            "Review R1",
        ],
        hc_supports_env=True,
    )
    assert rc2 == 0
    data2 = json.loads(out2)
    cmd2 = data2["command"]
    sep_idx2 = cmd2.index("--")
    assert "--env" in cmd2[:sep_idx2]
    assert "HM_ROLE=review" in cmd2[:sep_idx2]
    assert f"HM_RUN_DIR={run_dir}" in cmd2[:sep_idx2]
    assert cmd2[sep_idx2 + 1] == "pi"
    assert "--exclude-tools" in cmd2

    # 3a. Default template `reviewer` with expandable CLI command
    rc_tmpl_exp, out_tmpl_exp, err_tmpl_exp = _run_spawn_dry(
        cfg_path,
        [
            "--role",
            "review",
            "--task",
            "rev-demo",
            "--run-dir",
            str(run_dir),
            "--cwd",
            str(workdir),
            "--prompt",
            "Review R1",
        ],
        hc_supports_env=False,
        template_specs={"reviewer": "agy --mode plan --model gemini-4-neon-high"},
    )
    assert rc_tmpl_exp == 0, err_tmpl_exp
    data_tmpl_exp = json.loads(out_tmpl_exp)
    sep_te = data_tmpl_exp["command"].index("--")
    assert data_tmpl_exp["command"][sep_te + 1 :] == [
        "env",
        "HM_ROLE=review",
        f"HM_RUN_DIR={run_dir}",
        "agy",
        "--mode",
        "plan",
        "--model",
        "gemini-4-neon-high",
        "-i",
        "Review R1",
    ]
    assert data_tmpl_exp["env"] == {"HM_ROLE": "review", "HM_RUN_DIR": str(run_dir)}

    # 3b. Auto-matched template with opaque command falls back to build_cli_command + env wrapper
    rc_tmpl_auto, out_tmpl_auto, _ = _run_spawn_dry(
        cfg_path,
        [
            "--role",
            "review",
            "--task",
            "rev-demo",
            "--run-dir",
            str(run_dir),
            "--cwd",
            str(workdir),
            "--prompt",
            "Review R1",
        ],
        hc_supports_env=False,
        template_specs={"reviewer": "custom-wrapper --flag"},
    )
    assert rc_tmpl_auto == 0
    data_tmpl_auto = json.loads(out_tmpl_auto)
    sep_ta = data_tmpl_auto["command"].index("--")
    assert data_tmpl_auto["command"][sep_ta + 1 : sep_ta + 4] == [
        "env",
        "HM_ROLE=review",
        f"HM_RUN_DIR={run_dir}",
    ]
    assert data_tmpl_auto["env"] == {"HM_ROLE": "review", "HM_RUN_DIR": str(run_dir)}

    # 3c. Explicit --template with opaque command warns and does not prepend `env`
    rc_tmpl, out_tmpl, err_tmpl = _run_spawn_dry(
        cfg_path,
        [
            "--role",
            "review",
            "--task",
            "rev-demo",
            "--run-dir",
            str(run_dir),
            "--cwd",
            str(workdir),
            "--template",
            "reviewer",
            "--prompt",
            "Review R1",
        ],
        hc_supports_env=False,
        template_specs={"reviewer": "custom-wrapper --flag"},
    )
    assert rc_tmpl == 0
    data_tmpl = json.loads(out_tmpl)
    sep_t = data_tmpl["command"].index("--")
    assert data_tmpl["command"][sep_t + 1] == "reviewer"
    assert "does not support --env" in err_tmpl

    # 4. Non-review roles (dev/fix/coord) NEVER inject HM_ROLE or HM_RUN_DIR
    for role in ("dev", "fix", "coord"):
        rc_nr, out_nr, _ = _run_spawn_dry(
            cfg_path,
            [
                "--role",
                role,
                "--task",
                "rev-demo",
                "--run-dir",
                str(run_dir),
                "--cwd",
                str(workdir),
                "--cli",
                "agy",
                "--prompt",
                "Do work",
            ],
            hc_supports_env=False,
        )
        assert rc_nr == 0
        data_nr = json.loads(out_nr)
        assert "env" not in data_nr
        assert "HM_ROLE=review" not in data_nr["command"]
        assert f"HM_RUN_DIR={run_dir}" not in data_nr["command"]

    # 5. review role when run_dir does not exist -> no injection
    missing_dir = run_dir.parent / "does-not-exist"
    rc_miss, out_miss, _ = _run_spawn_dry(
        cfg_path,
        [
            "--role",
            "review",
            "--run-dir",
            str(missing_dir),
            "--cwd",
            str(workdir),
            "--cli",
            "agy",
            "--prompt",
            "Review",
        ],
        hc_supports_env=False,
    )
    assert rc_miss == 0
    data_miss = json.loads(out_miss)
    assert "env" not in data_miss
    assert "HM_ROLE=review" not in data_miss["command"]


def test_spawn_review_writes_terminal_pointer_and_hides_from_artifacts(
    review_env_fixture: tuple[Path, Path, Path],
) -> None:
    workdir, run_dir, cfg_path = review_env_fixture
    prompt_file = run_dir / "review-prompt-r2.md"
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
        mock.patch.object(workspace, "upsert_run_index"),
        mock.patch.object(wiring, "soft_register_task"),
        mock.patch.object(wiring, "soft_bind_task"),
    ):
        rc = orchestrator.main(
            [
                "spawn",
                "--config",
                str(cfg_path),
                "--role",
                "review",
                "--task",
                "rev-demo",
                "--run-dir",
                str(run_dir),
                "--cwd",
                str(workdir),
                "--cli",
                "agy",
                "--prompt-file",
                str(prompt_file),
                "--json",
            ]
        )
    assert rc == 0
    spawn_payload = json.loads(out.getvalue())
    assert spawn_payload["env"] == {"HM_ROLE": "review", "HM_RUN_DIR": str(run_dir)}
    ptr = run_dir / ".review-target.t-rev9"
    assert ptr.is_file()
    assert ptr.read_text(encoding="utf-8").strip() == "review-r2.md"
    assert ".review-target.t-rev9" not in workspace.list_task_artifacts(run_dir)


def test_hc_run_supports_env_probing() -> None:
    with mock.patch.object(
        herdr, "run_cmd", return_value=cp(stdout="Usage: hc run [--env KEY=VAL] ...", returncode=0)
    ):
        assert herdr._hc_run_supports_env() is True
    with mock.patch.object(
        herdr, "run_cmd", return_value=cp(stdout="Usage: hc run [--bg] [--label K=V]", returncode=0)
    ):
        assert herdr._hc_run_supports_env() is False
    with mock.patch.object(
        herdr, "run_cmd", return_value=cp(stderr="error: unknown flag --env", returncode=2)
    ):
        assert herdr._hc_run_supports_env() is False


def test_wait_canonical_tid_absolute_expect_pointer_cleanup_and_transcript_freshness(
    review_env_fixture: tuple[Path, Path, Path],
) -> None:
    _, run_dir, _ = review_env_fixture
    idle_resp = cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
    valid_r2 = (
        "# Review Report - Round 2\n\n"
        "- verdict: `PASS`\n"
        "- blocking_issues: `0`\n\n"
        "## Summary\n" + "Round 2 verified cleanly after rework. " * 4 + "\n"
    )
    abs_r2 = run_dir / "review-r2.md"

    seen_pointer_during_wait: list[str] = []

    def fake_run_cmd(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        ptr_file = run_dir / ".review-target.t18w"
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
        rc, out, _ = run_wait_cli(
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
    assert rc == 0
    payload = json.loads(out)
    assert payload["checks"]["capture_source"] == "session_transcript"
    assert seen_pointer_during_wait == ["review-r2.md"]
    assert m_val.call_args.args[0] == "t18w"
    assert m_ext.call_args.kwargs.get("min_mtime") == 1500.0
    assert not (run_dir / ".review-target.t18w").exists()
    assert not (run_dir / ".review-target.review-demo").exists()


def test_wait_three_tier_priority_disk_transcript_terminal(
    review_env_fixture: tuple[Path, Path, Path],
) -> None:
    _, run_dir, _ = review_env_fixture
    idle_resp = cp(stdout=json.dumps({"state": "live", "status": {"state": "idle"}}))
    valid_report = (
        "# Review Report - Round 1\n\n"
        "- verdict: `PASS`\n"
        "- blocking_issues: `0`\n\n"
        "## Summary\n" + "Everything looks clean and well-tested. " * 4 + "\n"
    )

    # Tier 1: Disk hit
    p1 = run_dir / "review-r1.md"
    p1.write_text(valid_report, encoding="utf-8")
    os.utime(p1, (2000.0, 2000.0))
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
        mock.patch.object(herdr, "run_cmd", return_value=idle_resp) as m_cmd,
        mock.patch.object(session, "validate_record") as m_sess,
    ):
        rc, out, _ = run_wait_cli(
            [
                "--terminal",
                "trev1",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--since",
                "1000",
                "--json",
            ]
        )
    assert rc == 0
    d1 = json.loads(out)
    assert d1["checks"]["capture_source"] == "disk"
    assert d1["captured"] is False
    assert m_cmd.call_count == 1
    m_sess.assert_not_called()

    # Tier 2 (agy)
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
        rc2, out2, _ = run_wait_cli(
            [
                "--terminal",
                "trev1",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--since",
                "1000",
                "--json",
            ]
        )
    assert rc2 == 0
    d2 = json.loads(out2)
    assert d2["captured"] is True
    assert d2["checks"]["capture_source"] == "session_transcript"
    assert d2["checks"]["session_agent"] == "agy"
    assert m_cmd2.call_count == 1
    assert "verdict: `PASS`" in p1.read_text(encoding="utf-8")

    # Tier 2 (pi)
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
        rc_pi, out_pi, _ = run_wait_cli(
            [
                "--terminal",
                "trev-pi",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--since",
                "1000",
                "--json",
            ]
        )
    assert rc_pi == 0
    d_pi = json.loads(out_pi)
    assert d_pi["checks"]["capture_source"] == "session_transcript"
    assert d_pi["checks"]["session_agent"] == "pi"
    assert m_cmd_pi.call_count == 1

    # Tier 3 fallback: invalid transcript falls back to hc read
    p1.unlink()
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
        mock.patch.object(
            herdr,
            "run_cmd",
            side_effect=[idle_resp, cp(stdout=valid_report)],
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
        rc3, out3, _ = run_wait_cli(
            [
                "--terminal",
                "trev1",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--since",
                "1000",
                "--json",
            ]
        )
    assert rc3 == 0
    d3 = json.loads(out3)
    assert d3["captured"] is True
    assert d3["checks"]["capture_source"] == "terminal_read"
    assert m_cmd3.call_count == 2
    assert "verdict: `PASS`" in p1.read_text(encoding="utf-8")

    # Both Tier 2 and Tier 3 fail -> refuses to overwrite existing stale file
    stale_content = "# Old Stale Content\n- verdict: `PASS`\n" + "old " * 30 + "\n"
    p1.write_text(stale_content, encoding="utf-8")
    os.utime(p1, (500.0, 500.0))
    with (
        mock.patch.object(herdr, "get_caller_info", return_value={"labels": {"hm.role": "review"}}),
        mock.patch.object(
            herdr,
            "run_cmd",
            side_effect=[idle_resp, cp(stdout="still invalid without verdict " * 5)],
        ),
        mock.patch.object(
            session,
            "validate_record",
            return_value=(None, "no session record"),
        ),
    ):
        rc4, out4, _ = run_wait_cli(
            [
                "--terminal",
                "trev1",
                "--run-dir",
                str(run_dir),
                "--expect",
                "review-r1.md",
                "--since",
                "1000",
                "--capture-review",
                "--json",
            ]
        )
    assert rc4 == 1
    d4 = json.loads(out4)
    assert d4["reason"] == "capture_validation_failed"
    assert p1.read_text(encoding="utf-8") == stale_content
