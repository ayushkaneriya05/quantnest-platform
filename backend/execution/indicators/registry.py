"""Central single-source registry for pluggable indicators."""
from __future__ import annotations

from .base import BaseIndicatorPlugin


class IndicatorRegistry:
    """Stores all registered BaseIndicatorPlugin classes by uppercase key."""

    _plugins: dict[str, type[BaseIndicatorPlugin]] = {}

    @classmethod
    def register(cls, plugin_cls: type[BaseIndicatorPlugin]) -> type[BaseIndicatorPlugin]:
        key = plugin_cls.key.strip().upper()
        if not key:
            raise ValueError("Indicator plugin key must be non-empty.")
        plugin_cls.key = key
        cls._plugins[key] = plugin_cls
        return plugin_cls

    @classmethod
    def get(cls, key: str) -> type[BaseIndicatorPlugin] | None:
        return cls._plugins.get(str(key).strip().upper())

    @classmethod
    def all(cls) -> dict[str, type[BaseIndicatorPlugin]]:
        return dict(cls._plugins)

    @classmethod
    def has(cls, key: str) -> bool:
        return str(key).strip().upper() in cls._plugins


def register_indicator(plugin_cls: type[BaseIndicatorPlugin]) -> type[BaseIndicatorPlugin]:
    """Decorator registering a custom or built-in indicator plugin."""
    return IndicatorRegistry.register(plugin_cls)
