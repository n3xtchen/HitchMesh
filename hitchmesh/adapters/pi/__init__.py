"""Pi CLI adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..base import InstallAsset
from . import extract as extract_mod

ADAPTER_DIR = Path(__file__).resolve().parent


class PiAdapter:
    name = "pi"
    dir_flag = "--pi-dir"
    missing_status = "no_session_flag"
    missing_hint = "(pi may have been started with --no-session)"

    def extract_cli(self, argv: list[str]) -> int:
        return int(extract_mod.main(argv))

    def collect_session(self, run_dir: Path, meta: dict[str, Any]) -> dict[str, Any] | None:
        return None

    def runtime_assets(self) -> list[InstallAsset]:
        return [
            InstallAsset(
                source=ADAPTER_DIR / "extension.ts",
                target_kind="pi-extension",
                target_name="hm-session.ts",
            )
        ]


ADAPTER = PiAdapter()
