"""Registry of built-in agent adapters with optional/fault-tolerant loading."""

from __future__ import annotations

import importlib
import os
from typing import Iterable

from .base import Adapter, InstallAsset

_BUILTIN_ADAPTER_MODULES: tuple[str, ...] = (".agy", ".pi")


def _load_optional_adapters(module_names: Iterable[str]) -> dict[str, Adapter]:
    loaded: dict[str, Adapter] = {}
    for mod_name in module_names:
        try:
            mod = importlib.import_module(mod_name, package=__name__)
        except ImportError:
            continue
        adapter = getattr(mod, "ADAPTER", None)
        if adapter is not None and getattr(adapter, "name", None):
            loaded[str(adapter.name)] = adapter
    return loaded


ADAPTERS: dict[str, Adapter] = _load_optional_adapters(_BUILTIN_ADAPTER_MODULES)


def _disabled_adapter_names() -> set[str]:
    raw = os.environ.get("HM_DISABLED_ADAPTERS", "")
    if not raw.strip():
        return set()
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def get_adapter(name: str, *, include_disabled: bool = False) -> Adapter | None:
    """Return the registered adapter for *name*, or None if unavailable or disabled."""
    key = (name or "").strip().lower()
    if not key:
        return None
    if not include_disabled and key in _disabled_adapter_names():
        return None
    return ADAPTERS.get(key)


def list_adapters(*, include_disabled: bool = False) -> list[Adapter]:
    """Return all registered (and enabled) adapters in stable order."""
    disabled = set() if include_disabled else _disabled_adapter_names()
    return [adapter for name, adapter in ADAPTERS.items() if name not in disabled]


__all__ = ["ADAPTERS", "Adapter", "InstallAsset", "get_adapter", "list_adapters"]
