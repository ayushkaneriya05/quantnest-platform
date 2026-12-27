"""Built-in Momentum & Oscillator indicator plugins with O(1) incremental state."""
from __future__ import annotations

from collections.abc import Mapping
from math import isfinite, nan
from typing import Any

from common.enums import OperandType

from execution.types import Candle

from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .moving_averages import MAX_LOOKBACK_BARS, MIN_WARMUP_BARS, RECURSIVE_WARMUP_PERIODS, _period_source_specs
from .primitives import Average, RollingExtremaO1, RollingWindowO1
from .registry import register_indicator

_ADX_OPTIONS = (
    {"value": "ADX", "label": "ADX"},
    {"value": "PLUS_DI", "label": "+DI"},
    {"value": "MINUS_DI", "label": "-DI"},
)
_MACD_OPTIONS = (
    {"value": "MACD_LINE", "label": "MACD Line"},
    {"value": "MACD_SIGNAL", "label": "Signal"},
    {"value": "MACD_HISTOGRAM", "label": "Histogram"},
)
_STOCH_OPTIONS = (
    {"value": "K", "label": "%K"},
    {"value": "D", "label": "%D"},
)


class _RsiState(IndicatorState):
    __slots__ = ("_history", "_gain", "_loss")

    def __init__(self, period: int):
        self._history = RollingWindowO1(2)
        alpha = 1.0 / period
        self._gain = Average(period, alpha)
        self._loss = Average(period, alpha)

    def update(self, bar: Candle, source_value: float) -> float:
        self._history.update(source_value)
        diff = source_value - self._history.values[0] if self._history.ready() else nan
        gain = self._gain.update(max(diff, 0.0))
        loss = self._loss.update(max(-diff, 0.0))
        total = gain + loss
        if total > 0:
            return 100.0 * gain / total
        return 50.0 if total == 0 else nan


@register_indicator
class RsiIndicator(BaseIndicatorPlugin):
    key = OperandType.RSI.value
    label = OperandType.RSI.label
    builtin = True
    params_spec = _period_source_specs(14)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 14)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _RsiState(int(params.get("period", 14)))


class _RocState(IndicatorState):
    __slots__ = ("_history",)

    def __init__(self, period: int):
        self._history = RollingWindowO1(period + 1)

    def update(self, bar: Candle, source_value: float) -> float:
        self._history.update(source_value)
        if self._history.ready() and self._history.values[0]:
            return 100.0 * (source_value / self._history.values[0] - 1.0)
        return nan


@register_indicator
class RocIndicator(BaseIndicatorPlugin):
    key = OperandType.ROC.value
    label = OperandType.ROC.label
    builtin = True
    params_spec = _period_source_specs(9)

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 9)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _RocState(int(params.get("period", 9)))


class _MacdState(IndicatorState):
    __slots__ = ("_fast", "_slow", "_signal", "_output")

    def __init__(self, fast_period: int, slow_period: int, signal_period: int, output_line: str):
        self._fast = Average(fast_period, 2.0 / (fast_period + 1))
        self._slow = Average(slow_period, 2.0 / (slow_period + 1))
        self._signal = Average(signal_period, 2.0 / (signal_period + 1))
        self._output = output_line

    def update(self, bar: Candle, source_value: float) -> float:
        fast = self._fast.update(source_value)
        slow = self._slow.update(source_value)
        line = fast - slow
        signal = self._signal.update(line)
        if self._output == "MACD_LINE":
            return line
        if self._output == "MACD_SIGNAL":
            return signal
        return line - signal


@register_indicator
class MacdIndicator(BaseIndicatorPlugin):
    key = OperandType.MACD.value
    label = OperandType.MACD.label
    builtin = True
    params_spec = (
        ParamSpec("fast_period", "Fast", "number", 12, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("slow_period", "Slow", "number", 26, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("signal_period", "Signal", "number", 9, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("output_line", "Output", "select", "MACD_LINE", options=_MACD_OPTIONS),
        ParamSpec("source", "Source", "source", OperandType.CLOSE.value),
    )

    @classmethod
    def extra_validate(cls, normalized: dict[str, Any]) -> None:
        if normalized["fast_period"] >= normalized["slow_period"]:
            raise ValueError("MACD fast period must be smaller than its slow period.")

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return (int(params["slow_period"]) + int(params["signal_period"])) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _MacdState(
            int(params["fast_period"]),
            int(params["slow_period"]),
            int(params["signal_period"]),
            str(params["output_line"]),
        )


class _StochasticState(IndicatorState):
    __slots__ = ("_extrema", "_smooth_k", "_smooth_d", "_return_d")

    def __init__(self, k_period: int, d_period: int, smooth: int, output_line: str):
        self._extrema = RollingExtremaO1(k_period)
        self._smooth_k = RollingWindowO1(smooth)
        self._smooth_d = RollingWindowO1(d_period)
        self._return_d = output_line == "D"

    def update(self, bar: Candle, source_value: float) -> float:
        highest, lowest = self._extrema.update(bar.high, bar.low)
        if highest > lowest:
            raw = 100.0 * (bar.close - lowest) / (highest - lowest)
        elif isfinite(highest) and highest == lowest:
            raw = 50.0
        else:
            raw = nan
        k = self._smooth_k.update(raw)
        d = self._smooth_d.update(k)
        return d if self._return_d else k


@register_indicator
class StochasticIndicator(BaseIndicatorPlugin):
    key = OperandType.STOCHASTIC.value
    label = OperandType.STOCHASTIC.label
    builtin = True
    params_spec = (
        ParamSpec("k_period", "%K", "number", 14, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("d_period", "%D", "number", 3, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("smooth", "Smooth", "number", 3, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("output_line", "Output Line", "select", "K", options=_STOCH_OPTIONS),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params["k_period"]) + int(params["d_period"]) + int(params["smooth"])

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _StochasticState(
            int(params["k_period"]),
            int(params["d_period"]),
            int(params["smooth"]),
            str(params["output_line"]),
        )


class _WilliamsRState(IndicatorState):
    __slots__ = ("_extrema",)

    def __init__(self, period: int):
        self._extrema = RollingExtremaO1(period)

    def update(self, bar: Candle, source_value: float) -> float:
        highest, lowest = self._extrema.update(bar.high, bar.low)
        if highest > lowest:
            return -100.0 * (highest - bar.close) / (highest - lowest)
        return -50.0 if (isfinite(highest) and highest == lowest) else nan


@register_indicator
class WilliamsRIndicator(BaseIndicatorPlugin):
    key = OperandType.WILLIAMS_R.value
    label = OperandType.WILLIAMS_R.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 14, min=1, max=MAX_LOOKBACK_BARS, step=1),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 14)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _WilliamsRState(int(params.get("period", 14)))


class _CciState(IndicatorState):
    __slots__ = ("_window", "_period")

    def __init__(self, period: int):
        self._period = max(1, int(period))
        self._window = RollingWindowO1(self._period)

    def update(self, bar: Candle, source_value: float) -> float:
        typical = (bar.high + bar.low + bar.close) / 3.0
        mean = self._window.update(typical)
        if not self._window.ready():
            return nan
        deviation = sum(abs(v - mean) for v in self._window.values) / self._period
        if deviation > 0:
            return (typical - mean) / (0.015 * deviation)
        return 0.0 if deviation == 0 else nan


@register_indicator
class CciIndicator(BaseIndicatorPlugin):
    key = OperandType.CCI.value
    label = OperandType.CCI.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 20, min=1, max=MAX_LOOKBACK_BARS, step=1),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 20)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _CciState(int(params.get("period", 20)))


class _AdxDmiState(IndicatorState):
    __slots__ = ("_atr", "_plus", "_minus", "_adx", "_output", "_previous")

    def __init__(self, period: int, output_line: str):
        alpha = 1.0 / period
        self._atr = Average(period, alpha)
        self._plus = Average(period, alpha)
        self._minus = Average(period, alpha)
        self._adx = Average(period, alpha)
        self._output = output_line
        self._previous: Candle | None = None

    def update(self, bar: Candle, source_value: float) -> float:
        prev = self._previous
        self._previous = bar
        if prev is None:
            self._atr.update(nan)
            self._plus.update(nan)
            self._minus.update(nan)
            self._adx.update(nan)
            return nan
        true_range = max(bar.high - bar.low, abs(bar.high - prev.close), abs(bar.low - prev.close))
        atr = self._atr.update(true_range)
        up = bar.high - prev.high
        down = prev.low - bar.low
        plus = self._plus.update(up if up > max(down, 0.0) else 0.0)
        minus = self._minus.update(down if down > max(up, 0.0) else 0.0)
        if atr > 0:
            plus_di, minus_di = 100.0 * plus / atr, 100.0 * minus / atr
        elif atr == 0:
            plus_di, minus_di = 0.0, 0.0
        else:
            plus_di, minus_di = nan, nan
        total = plus_di + minus_di
        dx = 100.0 * abs(plus_di - minus_di) / total if total > 0 else (0.0 if total == 0 else nan)
        adx = self._adx.update(dx)
        if self._output == "ADX":
            return adx
        if self._output == "PLUS_DI":
            return plus_di
        return minus_di


@register_indicator
class AdxIndicator(BaseIndicatorPlugin):
    key = OperandType.ADX.value
    label = OperandType.ADX.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 14, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("output_line", "Output", "select", "ADX", options=_ADX_OPTIONS),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 14)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _AdxDmiState(int(params.get("period", 14)), str(params.get("output_line", "ADX")))


@register_indicator
class DmiIndicator(AdxIndicator):
    key = OperandType.DMI.value
    label = OperandType.DMI.label
    builtin = True
