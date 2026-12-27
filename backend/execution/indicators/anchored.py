"""Built-in Session-Anchored & Pivot plugins (VWAP, Current Day Open, Prev Week High/Low, Pivot Point)."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from math import nan
from typing import Any

from common.enums import OperandType

from execution.types import Candle

from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .moving_averages import MIN_WARMUP_BARS
from .registry import register_indicator

_ANCHOR_OPTIONS = (
    {"value": "D", "label": "Daily"},
    {"value": "W", "label": "Weekly"},
    {"value": "M", "label": "Monthly"},
)


class _CurrentDayOpenState(IndicatorState):
    __slots__ = ("_calendar", "_group", "_value")

    def __init__(self, calendar: Any):
        self._calendar = calendar
        self._group: date | None = None
        self._value = nan

    def update(self, bar: Candle, source_value: float) -> float:
        day = self._calendar.session_day(bar.closed_at - timedelta(microseconds=1))
        if self._group != day:
            self._group = day
            self._value = bar.open
        return self._value


@register_indicator
class CurrentDayOpenIndicator(BaseIndicatorPlugin):
    key = OperandType.CURRENT_DAY_OPEN.value
    label = OperandType.CURRENT_DAY_OPEN.label
    group = "price_volume"
    builtin = True
    is_indicator = False
    is_anchored = True
    allow_as_source = False
    params_spec = ()

    @classmethod
    def anchored_sessions(cls, params: Mapping[str, Any], trading_weekdays: int) -> int:
        return 1

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _CurrentDayOpenState(calendar)


class _PrevWeekExtremaState(IndicatorState):
    __slots__ = ("_calendar", "_want_high", "_week", "_week_high", "_week_low", "_prev_high", "_prev_low")

    def __init__(self, calendar: Any, *, want_high: bool):
        self._calendar = calendar
        self._want_high = want_high
        self._week: date | None = None
        self._week_high = -float("inf")
        self._week_low = float("inf")
        self._prev_high = nan
        self._prev_low = nan

    def update(self, bar: Candle, source_value: float) -> float:
        day = self._calendar.session_day(bar.closed_at - timedelta(microseconds=1))
        week = day - timedelta(days=day.weekday())
        if week != self._week:
            adjacent = self._week is not None and week - self._week == timedelta(days=7)
            self._prev_high = self._week_high if adjacent else nan
            self._prev_low = self._week_low if adjacent else nan
            self._week = week
            self._week_high = bar.high
            self._week_low = bar.low
        else:
            if bar.high > self._week_high:
                self._week_high = bar.high
            if bar.low < self._week_low:
                self._week_low = bar.low
        return self._prev_high if self._want_high else self._prev_low

    def rollover_value(self) -> float:
        if self._week is None:
            return nan
        return self._week_high if self._want_high else self._week_low


@register_indicator
class PrevWeekHighIndicator(BaseIndicatorPlugin):
    key = OperandType.PREV_WEEK_HIGH.value
    label = OperandType.PREV_WEEK_HIGH.label
    group = "price_volume"
    builtin = True
    is_indicator = False
    is_anchored = True
    has_period_rollover = True
    allow_as_source = False
    params_spec = ()

    @classmethod
    def anchored_sessions(cls, params: Mapping[str, Any], trading_weekdays: int) -> int:
        return 2 * trading_weekdays

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _PrevWeekExtremaState(calendar, want_high=True)


@register_indicator
class PrevWeekLowIndicator(PrevWeekHighIndicator):
    key = OperandType.PREV_WEEK_LOW.value
    label = OperandType.PREV_WEEK_LOW.label
    builtin = True

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _PrevWeekExtremaState(calendar, want_high=False)


class _VwapState(IndicatorState):
    __slots__ = ("_calendar", "_anchor", "_group", "_total_price", "_total_volume")

    def __init__(self, calendar: Any, anchor: str):
        self._calendar = calendar
        self._anchor = anchor
        self._group: date | None = None
        self._total_price = 0.0
        self._total_volume = 0.0

    def update(self, bar: Candle, source_value: float) -> float:
        day = self._calendar.session_day(bar.closed_at - timedelta(microseconds=1))
        if self._anchor == "D":
            group = day
        elif self._anchor == "W":
            group = day - timedelta(days=day.weekday())
        else:
            group = day.replace(day=1)
        if self._group != group:
            self._group = group
            self._total_price = 0.0
            self._total_volume = 0.0
        self._total_price += ((bar.high + bar.low + bar.close) / 3.0) * bar.volume
        self._total_volume += bar.volume
        return self._total_price / self._total_volume if self._total_volume else nan


@register_indicator
class VwapIndicator(BaseIndicatorPlugin):
    key = OperandType.VWAP.value
    label = OperandType.VWAP.label
    group = "price_volume"
    builtin = True
    is_anchored = True
    params_spec = (
        ParamSpec("anchor", "Anchor", "select", "D", options=_ANCHOR_OPTIONS),
    )

    @classmethod
    def anchored_sessions(cls, params: Mapping[str, Any], trading_weekdays: int) -> int:
        anchor = str(params.get("anchor", "D"))
        return {"D": 1, "W": trading_weekdays, "M": 5 * trading_weekdays}[anchor]

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _VwapState(calendar, str(params.get("anchor", "D")))


class _PivotPointState(IndicatorState):
    """Standard Floor Pivot Point (P = (PrevSessionHigh + PrevSessionLow + PrevSessionClose) / 3).

    On intraday bars, tracks the completed prior trading session's H/L/C rather than
    only the immediately preceding intraday candle. On 1D/1W bars, each candle is its
    own session date, so prior session equals prior candle.
    """

    __slots__ = ("_calendar", "_day", "_day_high", "_day_low", "_day_close", "_prev_pivot")

    def __init__(self, calendar: Any):
        self._calendar = calendar
        self._day: date | None = None
        self._day_high = -float("inf")
        self._day_low = float("inf")
        self._day_close = nan
        self._prev_pivot = nan

    def update(self, bar: Candle, source_value: float) -> float:
        day = self._calendar.session_day(bar.closed_at - timedelta(microseconds=1))
        if day != self._day:
            if self._day is not None:
                self._prev_pivot = (self._day_high + self._day_low + self._day_close) / 3.0
            self._day = day
            self._day_high = bar.high
            self._day_low = bar.low
            self._day_close = bar.close
        else:
            if bar.high > self._day_high:
                self._day_high = bar.high
            if bar.low < self._day_low:
                self._day_low = bar.low
            self._day_close = bar.close
        return self._prev_pivot

    def rollover_value(self) -> float:
        if self._day is None:
            return nan
        return (self._day_high + self._day_low + self._day_close) / 3.0


@register_indicator
class PivotPointIndicator(BaseIndicatorPlugin):
    key = OperandType.PIVOT_POINT.value
    label = OperandType.PIVOT_POINT.label
    builtin = True
    is_anchored = True
    has_period_rollover = True
    params_spec = ()

    @classmethod
    def anchored_sessions(cls, params: Mapping[str, Any], trading_weekdays: int) -> int:
        return 2

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _PivotPointState(calendar)
