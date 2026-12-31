"""Adapter protocol definitions for external agent CLIs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class InstallAsset:
    """Runtime hook or extension asset installed by `hm install hooks`."""

    source: Path
    target_kind: str
    target_name: str


class Adapter(Protocol):
    """Protocol implemented by each agent adapter under `hitchmesh/adapters/<name>`."""

    name: str
    dir_flag: str
    missing_status: str
    missing_hint: str

    def extract_cli(self, argv: list[str]) -> int: ...

    def extract_last_assistant_text(
        self, session_id: str, *, min_mtime: float | None = None
    ) -> str | None: ...

    def collect_session(self, run_dir: Path, meta: dict[str, Any]) -> dict[str, Any] | None: ...

    def runtime_assets(self) -> list[InstallAsset]: ...
