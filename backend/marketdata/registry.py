"""Central registry for market-data adapters."""
from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from django.conf import settings
from django.utils.module_loading import import_string

from .interfaces import BaseMarketDataProvider

_PROVIDERS: dict[str, type[BaseMarketDataProvider]] = {}
_INSTANCES: dict[str, BaseMarketDataProvider] = {}
_BOOTSTRAPPED = False


_P = TypeVar("_P", bound=BaseMarketDataProvider)


def register_market_data_provider(name: str) -> Callable[[type[_P]], type[_P]]:
    """Class decorator registering a BaseMarketDataProvider plugin."""
    canonical = name.strip().lower()
    if not canonical:
        raise ValueError("Market-data provider name must be non-empty.")

    def decorator(cls: type[_P]) -> type[_P]:
        cls.name = canonical
        _PROVIDERS[canonical] = cls
        _INSTANCES.pop(canonical, None)
        return cls

    return decorator


def _ensure_builtin_providers() -> None:
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    from .fyers import FyersProvider

    if "fyers" not in _PROVIDERS:
        _PROVIDERS["fyers"] = FyersProvider
    _BOOTSTRAPPED = True


def list_market_data_providers() -> dict[str, type[BaseMarketDataProvider]]:
    _ensure_builtin_providers()
    return dict(_PROVIDERS)


def get_market_data_provider(name: str | None = None) -> BaseMarketDataProvider:
    """Resolve a registered provider by short name or dotted import path."""
    _ensure_builtin_providers()
    key = (name or getattr(settings, "MARKET_DATA_PROVIDER", "fyers")).strip()
    lowered = key.lower()
    if lowered in _INSTANCES:
        return _INSTANCES[lowered]
    cls = _PROVIDERS.get(lowered)
    if cls is None:
        if "." in key:
            cls = import_string(key)
        else:
            raise ValueError(f"Unknown market-data provider '{key}'. Registered: {sorted(_PROVIDERS)}")
    instance = cls()
    _INSTANCES[lowered] = instance
    return instance
