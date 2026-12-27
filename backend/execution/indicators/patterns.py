"""Built-in Candle Pattern & Body Size plugins using pre-allocated NumPy ring buffers."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from common.enums import CandlePatternType, OperandType

from execution.types import Candle

from .base import BaseIndicatorPlugin, IndicatorState, ParamSpec
from .moving_averages import MIN_WARMUP_BARS
from .primitives import OhlcRingBuffer, RollingWindowO1
from .registry import register_indicator

_TALIB_PATTERN_NAMES: dict[str, str] = {
    CandlePatternType.HAMMER: "CDLHAMMER",
    CandlePatternType.SHOOTING_STAR: "CDLSHOOTINGSTAR",
    CandlePatternType.ENGULFING_BULLISH: "CDLENGULFING",
    CandlePatternType.ENGULFING_BEARISH: "CDLENGULFING",
    CandlePatternType.HARAMI_BULLISH: "CDLHARAMI",
    CandlePatternType.HARAMI_BEARISH: "CDLHARAMI",
    CandlePatternType.MORNING_STAR: "CDLMORNINGSTAR",
    CandlePatternType.EVENING_STAR: "CDLEVENINGSTAR",
    CandlePatternType.MARUBOZU: "CDLMARUBOZU",
    CandlePatternType.PIERCING_LINE: "CDLPIERCING",
}


class _DojiState(IndicatorState):
    __slots__ = ("_ranges",)

    def __init__(self):
        self._ranges = RollingWindowO1(10)

    def update(self, bar: Candle, source_value: float) -> float:
        average = self._ranges.mean()
        self._ranges.update(bar.high - bar.low)
        return float(abs(bar.close - bar.open) <= average * 0.1)


class _TalibPatternState(IndicatorState):
    """Pre-allocated circular NumPy buffer for TA-Lib candle pattern recognition."""

    __slots__ = ("_ring", "_pattern_fn", "_pattern_name")

    def __init__(self, pattern_name: str):
        import talib

        talib_name = _TALIB_PATTERN_NAMES.get(pattern_name)
        if not talib_name:
            raise ValueError(f"Unsupported candle pattern: {pattern_name}")
        pattern_fn = getattr(talib, talib_name, None)
        if pattern_fn is None:
            raise RuntimeError(f"TA-Lib pattern function '{talib_name}' is unavailable.")
        self._ring = OhlcRingBuffer(64)
        self._pattern_fn = pattern_fn
        self._pattern_name = pattern_name

    def __getstate__(self) -> tuple[OhlcRingBuffer, str]:
        return (self._ring, self._pattern_name)

    def __setstate__(self, state: tuple[OhlcRingBuffer, str]) -> None:
        import talib

        ring, pattern_name = state
        talib_name = _TALIB_PATTERN_NAMES[pattern_name]
        pattern_fn = getattr(talib, talib_name, None)
        if pattern_fn is None:
            raise RuntimeError(f"TA-Lib pattern function '{talib_name}' is unavailable.")
        self._ring = ring
        self._pattern_name = pattern_name
        self._pattern_fn = pattern_fn

    def update(self, bar: Candle, source_value: float) -> float:
        self._ring.append(bar.open, bar.high, bar.low, bar.close)
        o, h, low, c = self._ring.arrays()
        result = int(self._pattern_fn(o, h, low, c)[-1])
        if self._pattern_name in (CandlePatternType.ENGULFING_BULLISH, CandlePatternType.HARAMI_BULLISH):
            return float(result == 100)
        if self._pattern_name in (CandlePatternType.ENGULFING_BEARISH, CandlePatternType.HARAMI_BEARISH):
            return float(result == -100)
        return float(result != 0)


@register_indicator
class CandlePatternIndicator(BaseIndicatorPlugin):
    key = OperandType.CANDLE_PATTERN.value
    label = OperandType.CANDLE_PATTERN.label
    group = "candles"
    builtin = True
    allow_as_source = False
    allow_in_math = False
    params_spec = (
        ParamSpec("pattern", "Pattern", "enum", CandlePatternType.DOJI, enum_key="CandlePatternType"),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        pattern = str(params["pattern"])
        if pattern == CandlePatternType.DOJI:
            return _DojiState()
        return _TalibPatternState(pattern)


class _CandleBodySizeState(IndicatorState):
    __slots__ = ("_percentage",)

    def __init__(self, mode: str):
        self._percentage = mode == "PERCENTAGE"

    def update(self, bar: Candle, source_value: float) -> float:
        body = abs(bar.close - bar.open)
        if not self._percentage:
            return body
        span = bar.high - bar.low
        return (body / span * 100.0) if span != 0.0 else 0.0


@register_indicator
class CandleBodySizeIndicator(BaseIndicatorPlugin):
    key = OperandType.CANDLE_BODY_SIZE.value
    label = OperandType.CANDLE_BODY_SIZE.label
    group = "candles"
    builtin = True
    is_indicator = False
    allow_as_source = False
    params_spec = (
        ParamSpec(
            "mode",
            "Mode",
            "select",
            "POINTS",
            options=({"value": "POINTS", "label": "Points"}, {"value": "PERCENTAGE", "label": "Percentage"}),
        ),
    )

    @classmethod
    def warmup_bars(cls, params: Mapping[str, Any]) -> int:
        return MIN_WARMUP_BARS

    @classmethod
    def create_state(cls, params: Mapping[str, Any], calendar: Any = None) -> IndicatorState:
        return _CandleBodySizeState(str(params.get("mode", "POINTS")))
