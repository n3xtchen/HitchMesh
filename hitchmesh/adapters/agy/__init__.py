"""Antigravity (agy) CLI adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..base import InstallAsset
from . import extract as extract_mod

ADAPTER_DIR = Path(__file__).resolve().parent


class AgyAdapter:
    name = "agy"
    dir_flag = "--gemini-dir"
    missing_status = "missing_session"
    missing_hint = ""

    def extract_cli(self, argv: list[str]) -> int:
        return int(extract_mod.main(argv))

    def collect_session(self, run_dir: Path, meta: dict[str, Any]) -> dict[str, Any] | None:
        return None

    def runtime_assets(self) -> list[InstallAsset]:
        return [
            InstallAsset(
                source=ADAPTER_DIR / "hook.sh",
                target_kind="agy-hook",
                target_name="hm-session-agy.sh",
            )
        ]


ADAPTER = AgyAdapter()
