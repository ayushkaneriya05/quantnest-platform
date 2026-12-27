"""Built-in Moving Average indicator plugins with O(1) incremental state."""
from __future__ import annotations

from collections.abc import Mapping
from math import ceil, exp, floor, isfinite, nan, sqrt
from typing import Any

from common.enums import OperandType

from execution.types import Candle

from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .primitives import Average, RollingWindowO1
from .registry import register_indicator

MAX_LOOKBACK_BARS = 10000
MIN_WARMUP_BARS = 20
RECURSIVE_WARMUP_PERIODS = 5


def _period_source_specs(default_period: int = 14) -> tuple[ParamSpec, ...]:
    return (
        ParamSpec("period", "Period", "number", default_period, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("source", "Source", "source", OperandType.CLOSE.value),
    )


class _SmaState(IndicatorState):
    __slots__ = ("_window",)

    def __init__(self, period: int):
        self._window = RollingWindowO1(period)

    def update(self, bar: Candle, source_value: float) -> float:
        return self._window.update(source_value)


@register_indicator
class SmaIndicator(BaseIndicatorPlugin):
    key = OperandType.SMA.value
    label = OperandType.SMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 14)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _SmaState(int(params.get("period", 14)))


class _EmaState(IndicatorState):
    __slots__ = ("_avg",)

    def __init__(self, period: int):
        self._avg = Average(period, 2.0 / (period + 1))

    def update(self, bar: Candle, source_value: float) -> float:
        return self._avg.update(source_value)


@register_indicator
class EmaIndicator(BaseIndicatorPlugin):
    key = OperandType.EMA.value
    label = OperandType.EMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 14)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _EmaState(int(params.get("period", 14)))


class _WmaState(IndicatorState):
    __slots__ = ("_window",)

    def __init__(self, period: int):
        self._window = RollingWindowO1(period)

    def update(self, bar: Candle, source_value: float) -> float:
        self._window.update(source_value)
        return self._window.weighted()


@register_indicator
class WmaIndicator(BaseIndicatorPlugin):
    key = OperandType.WMA.value
    label = OperandType.WMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 14)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _WmaState(int(params.get("period", 14)))


class _HmaState(IndicatorState):
    __slots__ = ("_full", "_half", "_root")

    def __init__(self, period: int):
        self._full = RollingWindowO1(period)
        self._half = RollingWindowO1(max(period // 2, 1))
        self._root = RollingWindowO1(max(int(sqrt(period)), 1))

    def update(self, bar: Candle, source_value: float) -> float:
        self._full.update(source_value)
        self._half.update(source_value)
        raw = 2.0 * self._half.weighted() - self._full.weighted()
        self._root.update(raw)
        return self._root.weighted()


@register_indicator
class HmaIndicator(BaseIndicatorPlugin):
    key = OperandType.HMA.value
    label = OperandType.HMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        period = int(params.get("period", 14))
        return period + ceil(period ** 0.5)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _HmaState(int(params.get("period", 14)))


class _AlmaState(IndicatorState):
    __slots__ = ("_window", "_weights")

    def __init__(self, period: int):
        n = max(1, int(period))
        self._window = RollingWindowO1(n)
        weights = [exp(-((i - floor(0.85 * (n - 1))) ** 2) / (2 * (n / 6) ** 2)) for i in range(n)]
        total = sum(weights)
        self._weights = tuple(w / total for w in weights)

    def update(self, bar: Candle, source_value: float) -> float:
        self._window.update(source_value)
        if not self._window.ready():
            return nan
        return sum(v * w for v, w in zip(self._window.values, self._weights, strict=True))


@register_indicator
class AlmaIndicator(BaseIndicatorPlugin):
    key = OperandType.ALMA.value
    label = OperandType.ALMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 14)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _AlmaState(int(params.get("period", 14)))


class _KamaState(IndicatorState):
    """O(1) Kaufman Adaptive Moving Average using rolling absolute-diff sum."""

    __slots__ = ("_seed_window", "_history", "_volatility", "_prev_source", "_value")

    def __init__(self, period: int):
        n = max(1, int(period))
        self._seed_window = RollingWindowO1(n)
        self._history = RollingWindowO1(n + 1)
        self._volatility = RollingWindowO1(n)
        self._prev_source: float | None = None
        self._value = nan

    def update(self, bar: Candle, source_value: float) -> float:
        self._seed_window.update(source_value)
        self._history.update(source_value)
        if self._prev_source is not None:
            diff = abs(source_value - self._prev_source) if (isfinite(source_value) and isfinite(self._prev_source)) else nan
            self._volatility.update(diff)
        self._prev_source = source_value

        if not isfinite(self._value):
            self._value = self._seed_window.mean()
            return self._value
        if not self._history.ready() or not self._volatility.ready():
            self._value = nan
            return nan
        volatility = self._volatility.total()
        efficiency = abs(source_value - self._history.values[0]) / volatility if volatility else 0.0
        alpha = (efficiency * (2.0 / 3.0 - 2.0 / 31.0) + 2.0 / 31.0) ** 2
        self._value = self._value + alpha * (source_value - self._value)
        return self._value


@register_indicator
class KamaIndicator(BaseIndicatorPlugin):
    key = OperandType.KAMA.value
    label = OperandType.KAMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 14)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _KamaState(int(params.get("period", 14)))


class _DemaState(IndicatorState):
    __slots__ = ("_first", "_second")

    def __init__(self, period: int):
        alpha = 2.0 / (period + 1)
        self._first = Average(period, alpha)
        self._second = Average(period, alpha)

    def update(self, bar: Candle, source_value: float) -> float:
        first = self._first.update(source_value)
        second = self._second.update(first)
        return 2.0 * first - second


@register_indicator
class DemaIndicator(BaseIndicatorPlugin):
    key = OperandType.DEMA.value
    label = OperandType.DEMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 14)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _DemaState(int(params.get("period", 14)))


class _TemaState(IndicatorState):
    __slots__ = ("_first", "_second", "_third")

    def __init__(self, period: int):
        alpha = 2.0 / (period + 1)
        self._first = Average(period, alpha)
        self._second = Average(period, alpha)
        self._third = Average(period, alpha)

    def update(self, bar: Candle, source_value: float) -> float:
        first = self._first.update(source_value)
        second = self._second.update(first)
        third = self._third.update(second)
        return 3.0 * first - 3.0 * second + third


@register_indicator
class TemaIndicator(BaseIndicatorPlugin):
    key = OperandType.TEMA.value
    label = OperandType.TEMA.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 14)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _TemaState(int(params.get("period", 14)))
