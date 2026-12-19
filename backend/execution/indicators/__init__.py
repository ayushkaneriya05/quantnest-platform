"""Single-source declarative indicator plugins & O(1) incremental primitives."""
from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .primitives import Average, OhlcRingBuffer, RollingExtremaO1, RollingWindowO1
from .registry import IndicatorRegistry, register_indicator

# Import all built-in plugin groups to register them in IndicatorRegistry.
from . import anchored, channels, momentum, moving_averages, patterns, volatility, volume  # noqa: F401

__all__ = [
    "Average",
    "BaseIndicatorPlugin",
    "IndicatorRegistry",
    "IndicatorState",
    "OhlcRingBuffer",
    "ParamSpec",
    "RollingExtremaO1",
    "RollingWindowO1",
    "register_indicator",
]
