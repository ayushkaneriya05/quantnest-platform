"""Built-in Volume indicator plugins (OBV, MFI) with O(1) incremental state."""
from __future__ import annotations

from collections.abc import Mapping
from math import isfinite, nan
from typing import Any

from common.enums import OperandType

from execution.types import Candle

from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .moving_averages import MAX_LOOKBACK_BARS, MIN_WARMUP_BARS
from .primitives import RollingWindowO1
from .registry import register_indicator


class _ObvState(IndicatorState):
    __slots__ = ("_previous", "_value")

    def __init__(self):
        self._previous: Candle | None = None
        self._value = nan

    def update(self, bar: Candle, source_value: float) -> float:
        prev = self._previous
        self._previous = bar
        direction = 1 if prev is None or bar.close > prev.close else (-1 if bar.close < prev.close else 0)
        base = self._value if isfinite(self._value) else 0.0
        self._value = base + direction * bar.volume
        return self._value


@register_indicator
class ObvIndicator(BaseIndicatorPlugin):
    key = OperandType.OBV.value
    label = OperandType.OBV.label
    builtin = True
    params_spec = ()

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _ObvState()


class _MfiState(IndicatorState):
    __slots__ = ("_positive", "_negative", "_previous")

    def __init__(self, period: int):
        self._positive = RollingWindowO1(period)
        self._negative = RollingWindowO1(period)
        self._previous: Candle | None = None

    def update(self, bar: Candle, source_value: float) -> float:
        prev = self._previous
        self._previous = bar
        if prev is None:
            return nan
        typical = (bar.high + bar.low + bar.close) / 3.0
        prior = (prev.high + prev.low + prev.close) / 3.0
        pos = self._positive.update(typical * bar.volume if typical > prior else 0.0)
        neg = self._negative.update(typical * bar.volume if typical < prior else 0.0)
        if not self._positive.ready():
            return nan
        total = pos + neg
        if total > 0:
            return 100.0 * pos / total
        return 50.0 if total == 0 else nan


@register_indicator
class MfiIndicator(BaseIndicatorPlugin):
    key = OperandType.MFI.value
    label = OperandType.MFI.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 14, min=1, max=MAX_LOOKBACK_BARS, step=1),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 14)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _MfiState(int(params.get("period", 14)))
