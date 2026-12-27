"""Built-in Channel & Cloud indicator plugins with O(1) incremental state."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from math import nan
from typing import Any

from common.enums import OperandType

from execution.types import Candle

from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .moving_averages import MAX_LOOKBACK_BARS, MIN_WARMUP_BARS, RECURSIVE_WARMUP_PERIODS
from .primitives import Average, RollingExtremaO1, RollingWindowO1
from .registry import register_indicator

_CHANNEL_OPTIONS = (
    {"value": "UPPER", "label": "Upper"},
    {"value": "MIDDLE", "label": "Middle"},
    {"value": "LOWER", "label": "Lower"},
)
_ICHIMOKU_OPTIONS = (
    {"value": "TENKAN", "label": "Tenkan"},
    {"value": "KIJUN", "label": "Kijun"},
    {"value": "SENKOU_A", "label": "Senkou A"},
    {"value": "SENKOU_B", "label": "Senkou B"},
    {"value": "CHIKOU", "label": "Historical close (Kijun candles ago)"},
)


class _BollingerState(IndicatorState):
    __slots__ = ("_window", "_std_dev", "_output")

    def __init__(self, period: int, std_dev: float, output_line: str):
        self._window = RollingWindowO1(period)
        self._std_dev = float(std_dev)
        self._output = output_line

    def update(self, bar: Candle, source_value: float) -> float:
        middle = self._window.update(source_value)
        if not self._window.ready():
            return nan
        if self._output == "MIDDLE":
            return middle
        distance = self._window.std() * self._std_dev
        return middle + distance if self._output == "UPPER" else middle - distance


@register_indicator
class BollingerBandsIndicator(BaseIndicatorPlugin):
    key = OperandType.BOLLINGER_BANDS.value
    label = OperandType.BOLLINGER_BANDS.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 20, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("std_dev", "StdDev", "number", 2, min=0.1, max=50, step=0.1),
        ParamSpec("output_line", "Output Line", "select", "UPPER", options=_CHANNEL_OPTIONS),
        ParamSpec("source", "Source", "source", OperandType.CLOSE.value),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 20)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _BollingerState(
            int(params.get("period", 20)),
            float(params.get("std_dev", 2)),
            str(params.get("output_line", "UPPER")),
        )


class _KeltnerState(IndicatorState):
    __slots__ = ("_center", "_range_ema", "_multiplier", "_output", "_previous")

    def __init__(self, period: int, multiplier: float, output_line: str):
        alpha = 2.0 / (period + 1)
        self._center = Average(period, alpha)
        self._range_ema = Average(period, alpha)
        self._multiplier = float(multiplier)
        self._output = output_line
        self._previous: Candle | None = None

    def update(self, bar: Candle, source_value: float) -> float:
        prev = self._previous
        self._previous = bar
        tr = max(bar.high - bar.low, abs(bar.high - prev.close), abs(bar.low - prev.close)) if prev else nan
        middle = self._center.update(source_value)
        spread = self._range_ema.update(tr) * self._multiplier
        if self._output == "MIDDLE":
            return middle
        return middle + spread if self._output == "UPPER" else middle - spread


@register_indicator
class KeltnerChannelIndicator(BaseIndicatorPlugin):
    key = OperandType.KELTNER_CHANNEL.value
    label = OperandType.KELTNER_CHANNEL.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 20, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("multiplier", "Multiplier", "number", 2, min=0.1, max=50, step=0.1),
        ParamSpec("output_line", "Output Line", "select", "UPPER", options=_CHANNEL_OPTIONS),
        ParamSpec("source", "Source", "source", OperandType.CLOSE.value),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 20)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _KeltnerState(
            int(params.get("period", 20)),
            float(params.get("multiplier", 2)),
            str(params.get("output_line", "UPPER")),
        )


class _DonchianState(IndicatorState):
    __slots__ = ("_extrema", "_output")

    def __init__(self, period: int, output_line: str):
        self._extrema = RollingExtremaO1(period)
        self._output = output_line

    def update(self, bar: Candle, source_value: float) -> float:
        highest, lowest = self._extrema.update(bar.high, bar.low)
        if self._output == "UPPER":
            return highest
        if self._output == "LOWER":
            return lowest
        return (highest + lowest) * 0.5


@register_indicator
class DonchianChannelIndicator(BaseIndicatorPlugin):
    key = OperandType.DONCHIAN_CHANNEL.value
    label = OperandType.DONCHIAN_CHANNEL.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 20, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("output_line", "Output Line", "select", "UPPER", options=_CHANNEL_OPTIONS),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params.get("period", 20)), MIN_WARMUP_BARS)

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _DonchianState(int(params.get("period", 20)), str(params.get("output_line", "UPPER")))


class _IchimokuState(IndicatorState):
    """O(1) amortized Ichimoku Cloud using 3 monotonic-deque extrema trackers."""

    __slots__ = ("_tenkan", "_kijun", "_senkou", "_line", "_delayed", "_is_delayed")

    def __init__(self, tenkan: int, kijun: int, senkou: int, output_line: str):
        self._tenkan = RollingExtremaO1(tenkan)
        self._kijun = RollingExtremaO1(kijun)
        self._senkou = RollingExtremaO1(senkou)
        self._line = output_line
        self._is_delayed = output_line in ("SENKOU_A", "SENKOU_B", "CHIKOU")
        self._delayed: deque[float] = deque(maxlen=kijun + 1)

    def update(self, bar: Candle, source_value: float) -> float:
        t_hi, t_lo = self._tenkan.update(bar.high, bar.low)
        k_hi, k_lo = self._kijun.update(bar.high, bar.low)
        s_hi, s_lo = self._senkou.update(bar.high, bar.low)
        conversion = (t_hi + t_lo) * 0.5
        base = (k_hi + k_lo) * 0.5
        if self._line == "TENKAN":
            value = conversion
        elif self._line == "KIJUN":
            value = base
        elif self._line == "SENKOU_A":
            value = (conversion + base) * 0.5
        elif self._line == "SENKOU_B":
            value = (s_hi + s_lo) * 0.5
        else:
            value = bar.close
        if not self._is_delayed:
            return value
        self._delayed.append(value)
        return self._delayed[0] if len(self._delayed) == self._delayed.maxlen else nan


@register_indicator
class IchimokuCloudIndicator(BaseIndicatorPlugin):
    key = OperandType.ICHIMOKU_CLOUD.value
    label = OperandType.ICHIMOKU_CLOUD.label
    builtin = True
    params_spec = (
        ParamSpec("tenkan", "Tenkan (Conversion)", "number", 9, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("kijun", "Kijun (Base)", "number", 26, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("senkou", "Senkou B", "number", 52, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("output_line", "Output Line", "select", "TENKAN", options=_ICHIMOKU_OPTIONS),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return max(int(params["tenkan"]), int(params["kijun"]), int(params["senkou"])) + int(params["kijun"])

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _IchimokuState(
            int(params["tenkan"]),
            int(params["kijun"]),
            int(params["senkou"]),
            str(params["output_line"]),
        )
