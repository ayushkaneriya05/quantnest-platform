"""Built-in Volatility & Trend-Following indicator plugins (ATR, SuperTrend, Parabolic SAR)."""
from __future__ import annotations

from collections.abc import Mapping
from math import isfinite, nan
from typing import Any

from common.enums import OperandType

from execution.types import Candle

from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .moving_averages import MAX_LOOKBACK_BARS, MIN_WARMUP_BARS, RECURSIVE_WARMUP_PERIODS
from .primitives import Average
from .registry import register_indicator


class _AtrState(IndicatorState):
    __slots__ = ("_atr", "_previous")

    def __init__(self, period: int):
        self._atr = Average(period, 1.0 / period)
        self._previous: Candle | None = None

    def update(self, bar: Candle, source_value: float) -> float:
        prev = self._previous
        self._previous = bar
        tr = max(bar.high - bar.low, abs(bar.high - prev.close), abs(bar.low - prev.close)) if prev else nan
        return self._atr.update(tr)


@register_indicator
class AtrIndicator(BaseIndicatorPlugin):
    key = OperandType.ATR.value
    label = OperandType.ATR.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 14, min=1, max=MAX_LOOKBACK_BARS, step=1),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 14)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _AtrState(int(params.get("period", 14)))


class _SupertrendState(IndicatorState):
    __slots__ = ("_atr", "_multiplier", "_previous", "_direction", "_lower", "_upper")

    def __init__(self, period: int, multiplier: float):
        self._atr = Average(period, 1.0 / period)
        self._multiplier = float(multiplier)
        self._previous: Candle | None = None
        self._direction = 1
        self._lower = nan
        self._upper = nan

    def update(self, bar: Candle, source_value: float) -> float:
        prev = self._previous
        self._previous = bar
        tr = max(bar.high - bar.low, abs(bar.high - prev.close), abs(bar.low - prev.close)) if prev else nan
        atr = self._atr.update(tr)
        if not isfinite(atr):
            return nan
        hl2 = (bar.high + bar.low) * 0.5
        lower = hl2 - atr * self._multiplier
        upper = hl2 + atr * self._multiplier
        if not isfinite(self._lower) or not isfinite(self._upper):
            self._direction = 1 if (prev is None or bar.close >= prev.close) else -1
            self._lower, self._upper = lower, upper
            return lower if self._direction > 0 else upper
        if self._direction > 0:
            if bar.close < self._lower:
                self._direction = -1
            else:
                lower = max(lower, self._lower)
        else:
            if bar.close > self._upper:
                self._direction = 1
            else:
                upper = min(upper, self._upper)
        self._lower, self._upper = lower, upper
        return lower if self._direction > 0 else upper


@register_indicator
class SupertrendIndicator(BaseIndicatorPlugin):
    key = OperandType.SUPERTREND.value
    label = OperandType.SUPERTREND.label
    builtin = True
    params_spec = (
        ParamSpec("period", "Period", "number", 7, min=1, max=MAX_LOOKBACK_BARS, step=1),
        ParamSpec("multiplier", "Multiplier", "number", 3, min=0.1, max=50, step=0.1),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return int(params.get("period", 7)) * RECURSIVE_WARMUP_PERIODS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _SupertrendState(int(params.get("period", 7)), float(params.get("multiplier", 3)))


class _ParabolicSarState(IndicatorState):
    """Wilder Parabolic SAR with proper 2-bar clamping on bar 2 and reversals."""

    __slots__ = ("_step", "_maximum", "_previous", "_direction", "_acceleration", "_extreme", "_next_sar")

    def __init__(self, af: float, max_af: float):
        self._maximum = float(max_af)
        self._step = min(float(af), self._maximum)
        self._previous: Candle | None = None
        self._direction = 1
        self._acceleration = self._step
        self._extreme = nan
        self._next_sar = nan

    def update(self, bar: Candle, source_value: float) -> float:
        previous = self._previous
        self._previous = bar
        if previous is None:
            return nan
        if not isfinite(self._extreme):
            self._direction = -1 if previous.low - bar.low > max(bar.high - previous.high, 0.0) else 1
            self._extreme = bar.low if self._direction < 0 else bar.high
            self._next_sar = previous.high if self._direction < 0 else previous.low
            self._acceleration = self._step
            # Preserve `previous` (bar 1) so bar 2 clamps against both bar 1 and bar 2 per Wilder's formula.
        level = self._next_sar
        reverse = bar.high >= level if self._direction < 0 else bar.low <= level
        if reverse:
            level = (
                min(self._extreme, previous.low, bar.low)
                if self._direction < 0
                else max(self._extreme, previous.high, bar.high)
            )
            self._direction = -self._direction
            self._acceleration = self._step
            self._extreme = bar.low if self._direction < 0 else bar.high
        else:
            extreme = min(self._extreme, bar.low) if self._direction < 0 else max(self._extreme, bar.high)
            if extreme != self._extreme:
                self._extreme = extreme
                self._acceleration = min(self._acceleration + self._step, self._maximum)
        projected = level + self._acceleration * (self._extreme - level)
        self._next_sar = (
            max(projected, previous.high, bar.high)
            if self._direction < 0
            else min(projected, previous.low, bar.low)
        )
        return level


@register_indicator
class ParabolicSarIndicator(BaseIndicatorPlugin):
    key = OperandType.PARABOLIC_SAR.value
    label = OperandType.PARABOLIC_SAR.label
    builtin = True
    params_spec = (
        ParamSpec("af", "Acceleration Factor", "number", 0.02, min=0.001, max=1.0, step=0.001),
        ParamSpec("max_af", "Max AF", "number", 0.2, min=0.001, max=1.0, step=0.01),
    )

    @classmethod
    def extra_validate(cls, normalized: dict[str, Any]) -> None:
        if normalized["af"] > normalized["max_af"]:
            raise ValueError("Parabolic SAR acceleration factor (af) cannot exceed max_af.")

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _ParabolicSarState(float(params.get("af", 0.02)), float(params.get("max_af", 0.2)))
