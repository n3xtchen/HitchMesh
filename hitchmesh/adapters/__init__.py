"""Registry of built-in agent adapters."""

from __future__ import annotations

from .agy import ADAPTER as AGY_ADAPTER
from .base import Adapter, InstallAsset
from .pi import ADAPTER as PI_ADAPTER

ADAPTERS: dict[str, Adapter] = {
    AGY_ADAPTER.name: AGY_ADAPTER,
    PI_ADAPTER.name: PI_ADAPTER,
}


def get_adapter(name: str) -> Adapter | None:
    """Return the registered adapter for *name*, or None if unknown."""
    return ADAPTERS.get(name)


def list_adapters() -> list[Adapter]:
    """Return all registered adapters in stable order."""
    return list(ADAPTERS.values())


__all__ = ["ADAPTERS", "Adapter", "InstallAsset", "get_adapter", "list_adapters"]
