"""Pi CLI adapter."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from ..base import InstallAsset

ADAPTER_DIR = Path(__file__).resolve().parent


def _load_extract_module() -> Any:
    return importlib.import_module(f"{__name__}.extract")


class PiAdapter:
    name = "pi"
    dir_flag = "--pi-dir"
    missing_status = "no_session_flag"
    missing_hint = "(pi may have been started with --no-session)"

    def extract_cli(self, argv: list[str]) -> int:
        return int(_load_extract_module().main(argv))

    def extract_last_assistant_text(
        self, session_id: str, *, min_mtime: float | None = None
    ) -> str | None:
        try:
            mod = _load_extract_module()
        except ImportError:
            return None
        return mod.extract_last_assistant_text(session_id, min_mtime=min_mtime)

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
