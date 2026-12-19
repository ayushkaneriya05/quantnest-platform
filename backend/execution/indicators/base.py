"""Base plugin contracts for single-source declarative indicators.

Adding a new indicator requires creating ONE class decorated with @register_indicator.
Its parameter schema automatically propagates to Strategy Studio metadata, strategy
validation, compiler warmup calculation, AI Research screening, Backtesting, Paper,
and Live execution.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from django.utils.functional import Promise

from execution.types import Candle


@dataclass(frozen=True, slots=True)
class ParamSpec:
    key: str
    label: str
    type: str  # "number" | "select" | "source" | "enum"
    default: Any
    min: int | float | None = None
    max: int | float | None = None
    step: int | float = 1
    options: tuple[dict[str, Any], ...] = ()
    enum_key: str | None = None

    def to_studio_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "default": self.default,
        }
        if self.type == "number":
            out["min"] = self.min
            out["max"] = self.max
            out["step"] = self.step
        elif self.type == "select":
            out["options"] = list(self.options)
        elif self.type == "enum" and self.enum_key:
            out["enumKey"] = self.enum_key
        return out


class IndicatorState(ABC):
    """Per-symbol/timeframe incremental runtime state updated once per completed bar."""

    @abstractmethod
    def update(self, bar: Candle, source_value: float) -> float: ...

    def rollover_value(self) -> float:
        return float("nan")


class BaseIndicatorPlugin(ABC):
    """Single-source declaration + runtime factory for a pluggable indicator."""

    key: str
    label: str | Promise
    group: str = "indicators"
    params_spec: tuple[ParamSpec, ...] = ()
    allow_as_source: bool = True
    allow_in_math: bool = True
    is_indicator: bool = True
    is_anchored: bool = False
    has_period_rollover: bool = False
    builtin: bool = False

    @classmethod
    def anchored_sessions(cls, params: Mapping[str, Any], trading_weekdays: int) -> int:
        return 0

    @classmethod
    def extra_validate(cls, normalized: dict[str, Any]) -> None:
        return None

    @classmethod
    def defaults(cls) -> dict[str, Any]:
        return {spec.key: spec.default for spec in cls.params_spec}

    @classmethod
    def studio_parameters(cls) -> list[dict[str, Any]]:
        return [spec.to_studio_dict() for spec in cls.params_spec]

    @classmethod
    @abstractmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int: ...

    @classmethod
    @abstractmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState: ...
