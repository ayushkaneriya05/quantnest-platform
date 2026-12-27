"""Incremental market features shared by independent strategy evaluations.

A node consumes one completed candle at a time. Indicator algorithms are provided
by single-source plugins in `execution.indicators` (IndicatorRegistry) using O(1)
incremental state. Every published value carries its candle completion timestamp so
a delayed evaluator cannot read future values from another session's faster path.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import deque
from datetime import datetime, timedelta
from math import fsum, isfinite, nan, sqrt

from common.enums import OperandType

from .indicators import IndicatorRegistry
from .types import Candle

PRICE_SOURCE_KINDS = frozenset(
    (
        OperandType.OPEN,
        OperandType.HIGH,
        OperandType.LOW,
        OperandType.CLOSE,
        OperandType.VOLUME,
        OperandType.HL2,
        OperandType.HLC3,
        OperandType.OHLC4,
    )
)


def price_source(kind: str, candle: Candle) -> float:
    if kind == OperandType.HL2:
        return (candle.high + candle.low) * 0.5
    if kind == OperandType.HLC3:
        return (candle.high + candle.low + candle.close) / 3.0
    if kind == OperandType.OHLC4:
        return (candle.open + candle.high + candle.low + candle.close) * 0.25
    return getattr(candle, kind.lower())


class PublishedFeature:
    """Timestamped outputs let every evaluator read only its causal history.

    Uses parallel timestamp and value deques for O(1) tail lookup (the 99.9% hot
    path) and O(log N) binary search for delayed or shifted lookups.
    """

    _times: deque[datetime]
    _values: deque[float]

    def _init_history(self, capacity: int) -> None:
        self._times = deque(maxlen=capacity)
        self._values = deque(maxlen=capacity)

    def _record(self, timestamp: datetime, value: float) -> None:
        self._times.append(timestamp)
        self._values.append(value)

    def _index_at_or_before(self, at: datetime) -> int:
        n = len(self._times)
        if n == 0:
            return -1
        if self._times[-1] <= at:
            return n - 1
        if self._times[0] > at:
            return -1
        return bisect_right(self._times, at) - 1

    def at(self, at: datetime, shift: int = 0) -> float:
        idx = self._index_at_or_before(at) - shift
        if idx < 0:
            return nan
        return self._values[idx]


class RollingMoments:
    """Shifted Welford updates avoid subtracting two large squared prices.

    Removal/addition is constant work per candle. The owning window periodically
    rebuilds from its bounded values to control accumulated floating-point drift.
    """

    __slots__ = ("count", "origin", "mean", "m2")

    def __init__(self):
        self.count, self.origin, self.mean, self.m2 = 0, 0.0, 0.0, 0.0

    def add(self, value: float) -> None:
        if self.count == 0:
            self.origin, self.mean, self.m2 = value, 0.0, 0.0
        self.count += 1
        delta = (value - self.origin) - self.mean
        self.mean += delta / self.count
        self.m2 += delta * ((value - self.origin) - self.mean)

    def remove(self, value: float) -> None:
        if self.count <= 1:
            self.count, self.mean, self.m2 = 0, 0.0, 0.0
            return
        self.count -= 1
        delta = (value - self.origin) - self.mean
        self.mean -= delta / self.count
        self.m2 -= delta * ((value - self.origin) - self.mean)

    def rebuild(self, values) -> None:
        self.count = len(values)
        self.origin = values[0]
        try:
            self.mean = fsum(value - self.origin for value in values) / self.count
            self.m2 = fsum(((value - self.origin) - self.mean) ** 2 for value in values)
        except (OverflowError, ValueError):
            self.mean, self.m2 = nan, nan


class RollingFeature(PublishedFeature):
    """One bounded window over a pure, single-clock candle formula.

    Lag excludes the newest N observations. Other windows include the newest
    completed candle; wrap them in lag(1) for a prior-window breakout. Missing
    values occupy their native bar and cannot shorten a window silently.
    """

    def __init__(self, operation: str, bars: int, ddof: int = 0, *, source, capacity: int):
        self.operation, self.bars, self.ddof, self.source = operation, bars, ddof, source
        self._init_history(capacity)
        self.values: deque[float] = deque()
        self.extrema: deque[tuple[int, float]] = deque()
        self.index, self.invalid = 0, 0
        self.total, self.compensation = 0.0, 0.0
        self.moments = RollingMoments() if operation in ("rolling_std", "zscore") else None
        self.value = nan

    def _add(self, value: float) -> None:
        # Compensated additions/removals keep small candle ranges accurate even
        # when the input formula contains large absolute prices.
        corrected = value - self.compensation
        total = self.total + corrected
        self.compensation = (total - self.total) - corrected
        self.total = total

    def update(self, candle: Candle) -> float:
        value = self.source(candle.closed_at)
        self.index += 1
        self.values.append(value)
        self.invalid += not isfinite(value)
        width = self.bars + 1 if self.operation in ("lag", "return_pct") else self.bars
        if isfinite(value):
            self._add(value)
            if self.moments is not None:
                self.moments.add(value)
        if len(self.values) > width:
            removed = self.values.popleft()
            self.invalid -= not isfinite(removed)
            if isfinite(removed):
                self._add(-removed)
                if self.moments is not None:
                    self.moments.remove(removed)
        if self.operation in ("highest", "lowest"):
            while self.extrema and self.extrema[0][0] <= self.index - width:
                self.extrema.popleft()
            if isfinite(value):
                while self.extrema and (
                    self.extrema[-1][1] <= value if self.operation == "highest" else self.extrema[-1][1] >= value
                ):
                    self.extrema.pop()
                self.extrema.append((self.index, value))
        result = nan
        if len(self.values) == width:
            if self.operation == "lag":
                result = self.values[0]
            elif self.operation == "return_pct":
                previous = self.values[0]
                if isfinite(previous) and previous > 0 and isfinite(value):
                    result = (value / previous - 1) * 100
            elif not self.invalid:
                if self.operation in ("highest", "lowest"):
                    result = self.extrema[0][1]
                elif self.moments is not None:
                    state = self.moments
                    if self.index % width == 0 or not isfinite(state.m2) or state.m2 < 0:
                        state.rebuild(self.values)
                    deviation = sqrt(state.m2 / (width - self.ddof))
                    result = (
                        deviation
                        if self.operation == "rolling_std"
                        else ((value - state.origin) - state.mean) / deviation
                        if deviation > 0
                        else nan
                    )
                else:
                    if self.index % width == 0 or not isfinite(self.total):
                        try:
                            self.total = fsum(self.values)
                        except OverflowError:
                            self.total = nan
                        self.compensation = 0.0
                    result = self.total / width if self.operation == "rolling_mean" else self.total
        self.value = result if isfinite(result) else nan
        self._record(candle.closed_at, self.value)
        return self.value


class Feature(PublishedFeature):
    """A resolved operand backed by either a raw price source or an IndicatorRegistry plugin."""

    def __init__(self, kind: str, parameters: dict, *, calendar, capacity: int, source=None):
        self.kind = kind
        self.parameters = parameters
        self.calendar = calendar
        self.source = source
        self._init_history(capacity)
        self.value = nan
        self._is_price_source = kind in PRICE_SOURCE_KINDS
        self._source_key = parameters.get("source", OperandType.CLOSE)
        plugin = None if self._is_price_source else IndicatorRegistry.get(kind)
        if not self._is_price_source and plugin is None:
            raise ValueError(f"No numerical implementation registered for {kind}.")
        self._plugin = plugin
        self._state = plugin.create_state(parameters, calendar=calendar) if plugin is not None else None
        self._is_anchored = bool(plugin is not None and plugin.is_anchored)
        self._has_rollover = bool(plugin is not None and plugin.has_period_rollover)
        self._rollover_values: deque[float] | None = deque(maxlen=capacity) if self._has_rollover else None

    def at(self, at: datetime, shift: int = 0) -> float:
        if not shift and not self._is_anchored and self._times and self._times[-1] <= at:
            return self._values[-1]
        if shift or not self._is_anchored:
            return super().at(at, shift)
        idx = self._index_at_or_before(at)
        if idx < 0:
            return nan
        timestamp = self._times[idx]
        value = self._values[idx]
        observed = self.calendar.session_day(timestamp - timedelta(microseconds=1))
        current = self.calendar.session_day(at)
        anchor = self.parameters.get(
            "anchor",
            "W" if self.kind in (OperandType.PREV_WEEK_HIGH, OperandType.PREV_WEEK_LOW) else "D",
        )
        if anchor == "W":
            observed -= timedelta(days=observed.weekday())
            current -= timedelta(days=current.weekday())
            if observed == current:
                return value
            if self._rollover_values is not None and current - observed == timedelta(days=7):
                return self._rollover_values[idx]
            return nan
        if anchor == "M":
            observed, current = observed.replace(day=1), current.replace(day=1)
            return value if observed == current else nan
        if observed == current:
            return value
        if self._rollover_values is not None and current > observed:
            return self._rollover_values[idx]
        return nan

    def update(self, candle: Candle) -> float:
        if self._times and candle.closed_at <= self._times[-1]:
            if candle.closed_at == self._times[-1]:
                return self.value
            raise ValueError("Completed feature candles must arrive in increasing order.")
        if self._is_price_source:
            value = price_source(self.kind, candle)
        else:
            src_val = self.source.update(candle) if self.source is not None else price_source(self._source_key, candle)
            if self._state is None:
                raise RuntimeError(f"Feature {self.kind} has no initialized indicator state.")
            value = self._state.update(candle, src_val)
        self.value = float(value)
        self._record(candle.closed_at, self.value)
        if self._rollover_values is not None and self._state is not None:
            self._rollover_values.append(float(self._state.rollover_value()))
        return self.value
