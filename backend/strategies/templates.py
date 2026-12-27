"""Curated starter strategy templates so new traders never face a blank canvas."""
from __future__ import annotations

import uuid
from copy import deepcopy
from typing import Any

from common.enums import (
    CandleTimeframe,
    ComparisonOperator,
    Exchange,
    InstrumentType,
    MarketType,
    OperandType,
    RuleType,
    StrategyType,
)

from strategies.specification.configuration import new_document


def _inp(kind: str, params: dict[str, Any] | None = None, *, timeframe: str | None = None, source: str = "signal") -> dict[str, Any]:
    node: dict[str, Any] = {"op": "input", "type": kind, "params": params or {}, "source": source}
    if timeframe:
        node["timeframe"] = timeframe
    return node


def _cmp(left: dict[str, Any], comparison: str, right: dict[str, Any]) -> dict[str, Any]:
    return {"op": "compare", "left": left, "comparison": comparison, "right": right}


def _group(name: str, rule_type: str, condition: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "name": name,
        "rule_type": rule_type,
        "is_active": True,
        "condition": condition,
    }


STARTER_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "key": "ema_crossover",
        "name": "EMA 9 / 21 Momentum Crossover",
        "description": "Classic trend-following intraday strategy: buys when EMA(9) crosses above EMA(21) and exits on opposite cross, 1.5% stop-loss, or 3% target.",
        "category": "Trend",
        "difficulty": "Beginner",
        "strategy_type": StrategyType.INTRADAY.value,
        "market_type": MarketType.EQUITY.value,
        "exchange": Exchange.NSE.value,
        "instrument_type": InstrumentType.STOCK.value,
        "timeframe": CandleTimeframe.M5.value,
        "highlights": ["EMA(9) x EMA(21) entry", "1.5% Stop-Loss / 3% Target", "15:15 IST Intraday Square-off"],
    },
    {
        "key": "rsi_mean_reversion",
        "name": "RSI(14) Pullback Mean Reversion",
        "description": "Buys oversold pullbacks (RSI < 30) in an uptrend (Close > EMA 200) and exits when RSI recovers above 65 or on a 2% stop-loss.",
        "category": "Mean Reversion",
        "difficulty": "Beginner",
        "strategy_type": StrategyType.SWING.value,
        "market_type": MarketType.EQUITY.value,
        "exchange": Exchange.NSE.value,
        "instrument_type": InstrumentType.STOCK.value,
        "timeframe": CandleTimeframe.M15.value,
        "highlights": ["RSI(14) < 30 + EMA(200) trend filter", "RSI(14) > 65 exit", "2% Stop-Loss protection"],
    },
    {
        "key": "supertrend_adx",
        "name": "Supertrend + ADX Trend Filter",
        "description": "Captures strong directional moves: enters when price breaks above Supertrend(7, 3) with ADX(14) > 25, and exits on Supertrend flip.",
        "category": "Trend",
        "difficulty": "Intermediate",
        "strategy_type": StrategyType.INTRADAY.value,
        "market_type": MarketType.EQUITY.value,
        "exchange": Exchange.NSE.value,
        "instrument_type": InstrumentType.STOCK.value,
        "timeframe": CandleTimeframe.M5.value,
        "highlights": ["Supertrend(7, 3) breakout", "ADX(14) > 25 chop filter", "Dynamic Supertrend exit"],
    },
    {
        "key": "orb_breakout",
        "name": "Opening Range Momentum (ORB)",
        "description": "Enters intraday breakouts above Current Day Open confirmed by RSI(14) > 55, managed by 1% stop-loss and 2% profit target.",
        "category": "Breakout",
        "difficulty": "Beginner",
        "strategy_type": StrategyType.INTRADAY.value,
        "market_type": MarketType.EQUITY.value,
        "exchange": Exchange.NSE.value,
        "instrument_type": InstrumentType.STOCK.value,
        "timeframe": CandleTimeframe.M5.value,
        "highlights": ["Above Current Day Open", "RSI(14) > 55 momentum confirmation", "1:2 Risk-to-Reward exits"],
    },
    {
        "key": "vwap_reclaim",
        "name": "VWAP Intraday Reclaim",
        "description": "Institutional intraday setup: buys when Close crosses above Session VWAP while above EMA(20), exiting on VWAP breakdown or 1.5% stop.",
        "category": "Intraday",
        "difficulty": "Intermediate",
        "strategy_type": StrategyType.INTRADAY.value,
        "market_type": MarketType.EQUITY.value,
        "exchange": Exchange.NSE.value,
        "instrument_type": InstrumentType.STOCK.value,
        "timeframe": CandleTimeframe.M5.value,
        "highlights": ["Close crosses above Session VWAP", "EMA(20) bias confirmation", "VWAP breakdown + 1.5% SL exit"],
    },
)


def list_starter_templates() -> list[dict[str, Any]]:
    return [deepcopy(item) for item in STARTER_TEMPLATES]


def build_template_payload(template_key: str, *, custom_name: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    meta = next((item for item in STARTER_TEMPLATES if item["key"] == template_key), None)
    if meta is None:
        raise ValueError(f"Unknown strategy template: {template_key}")

    doc = new_document()
    tf = meta["timeframe"]
    doc["time_rule"]["candle_timeframe"] = tf
    if meta["strategy_type"] == StrategyType.INTRADAY.value:
        doc["time_rule"]["start_time"] = "09:20:00"
        doc["time_rule"]["end_time"] = "14:45:00"
        doc["time_rule"]["square_off_time"] = "15:15:00"
    else:
        doc["time_rule"]["square_off_time"] = None

    if template_key == "ema_crossover":
        doc["rule_groups"] = [
            _group(
                "EMA 9 crosses above EMA 21",
                RuleType.ENTRY.value,
                _cmp(
                    _inp(OperandType.EMA.value, {"period": 9, "source": OperandType.CLOSE.value}),
                    ComparisonOperator.CROSSES_ABOVE.value,
                    _inp(OperandType.EMA.value, {"period": 21, "source": OperandType.CLOSE.value}),
                ),
            ),
            _group(
                "EMA 9 crosses below EMA 21",
                RuleType.EXIT.value,
                _cmp(
                    _inp(OperandType.EMA.value, {"period": 9, "source": OperandType.CLOSE.value}),
                    ComparisonOperator.CROSSES_BELOW.value,
                    _inp(OperandType.EMA.value, {"period": 21, "source": OperandType.CLOSE.value}),
                ),
            ),
            _group(
                "1.5% Stop-Loss",
                RuleType.STOP_LOSS.value,
                _cmp(
                    _inp(OperandType.POSITION_PNL_PERCENTAGE.value, {}, source="trade"),
                    ComparisonOperator.LESS_EQUAL.value,
                    _inp(OperandType.CONSTANT.value, {"value": -1.5}),
                ),
            ),
            _group(
                "3% Profit Target",
                RuleType.TARGET.value,
                _cmp(
                    _inp(OperandType.POSITION_PNL_PERCENTAGE.value, {}, source="trade"),
                    ComparisonOperator.GREATER_EQUAL.value,
                    _inp(OperandType.CONSTANT.value, {"value": 3.0}),
                ),
            ),
        ]
    elif template_key == "rsi_mean_reversion":
        doc["rule_groups"] = [
            _group(
                "Oversold pullback in uptrend",
                RuleType.ENTRY.value,
                {
                    "op": "all",
                    "args": [
                        _cmp(
                            _inp(OperandType.RSI.value, {"period": 14, "source": OperandType.CLOSE.value}),
                            ComparisonOperator.LESS.value,
                            _inp(OperandType.CONSTANT.value, {"value": 30}),
                        ),
                        _cmp(
                            _inp(OperandType.CLOSE.value, {}),
                            ComparisonOperator.GREATER.value,
                            _inp(OperandType.EMA.value, {"period": 200, "source": OperandType.CLOSE.value}),
                        ),
                    ],
                },
            ),
            _group(
                "RSI mean-reversion exit",
                RuleType.EXIT.value,
                _cmp(
                    _inp(OperandType.RSI.value, {"period": 14, "source": OperandType.CLOSE.value}),
                    ComparisonOperator.GREATER.value,
                    _inp(OperandType.CONSTANT.value, {"value": 65}),
                ),
            ),
            _group(
                "2% Stop-Loss",
                RuleType.STOP_LOSS.value,
                _cmp(
                    _inp(OperandType.POSITION_PNL_PERCENTAGE.value, {}, source="trade"),
                    ComparisonOperator.LESS_EQUAL.value,
                    _inp(OperandType.CONSTANT.value, {"value": -2.0}),
                ),
            ),
        ]
    elif template_key == "supertrend_adx":
        doc["rule_groups"] = [
            _group(
                "Supertrend bullish + strong ADX",
                RuleType.ENTRY.value,
                {
                    "op": "all",
                    "args": [
                        _cmp(
                            _inp(OperandType.CLOSE.value, {}),
                            ComparisonOperator.CROSSES_ABOVE.value,
                            _inp(OperandType.SUPERTREND.value, {"period": 7, "multiplier": 3}),
                        ),
                        _cmp(
                            _inp(OperandType.ADX.value, {"period": 14, "output_line": "ADX"}),
                            ComparisonOperator.GREATER.value,
                            _inp(OperandType.CONSTANT.value, {"value": 25}),
                        ),
                    ],
                },
            ),
            _group(
                "Supertrend breakdown exit",
                RuleType.EXIT.value,
                _cmp(
                    _inp(OperandType.CLOSE.value, {}),
                    ComparisonOperator.LESS.value,
                    _inp(OperandType.SUPERTREND.value, {"period": 7, "multiplier": 3}),
                ),
            ),
        ]
    elif template_key == "orb_breakout":
        doc["rule_groups"] = [
            _group(
                "Above Day Open with RSI strength",
                RuleType.ENTRY.value,
                {
                    "op": "all",
                    "args": [
                        _cmp(
                            _inp(OperandType.CLOSE.value, {}),
                            ComparisonOperator.CROSSES_ABOVE.value,
                            _inp(OperandType.CURRENT_DAY_OPEN.value, {}),
                        ),
                        _cmp(
                            _inp(OperandType.RSI.value, {"period": 14, "source": OperandType.CLOSE.value}),
                            ComparisonOperator.GREATER.value,
                            _inp(OperandType.CONSTANT.value, {"value": 55}),
                        ),
                    ],
                },
            ),
            _group(
                "1% Stop-Loss",
                RuleType.STOP_LOSS.value,
                _cmp(
                    _inp(OperandType.POSITION_PNL_PERCENTAGE.value, {}, source="trade"),
                    ComparisonOperator.LESS_EQUAL.value,
                    _inp(OperandType.CONSTANT.value, {"value": -1.0}),
                ),
            ),
            _group(
                "2% Profit Target",
                RuleType.TARGET.value,
                _cmp(
                    _inp(OperandType.POSITION_PNL_PERCENTAGE.value, {}, source="trade"),
                    ComparisonOperator.GREATER_EQUAL.value,
                    _inp(OperandType.CONSTANT.value, {"value": 2.0}),
                ),
            ),
        ]
    elif template_key == "vwap_reclaim":
        doc["rule_groups"] = [
            _group(
                "VWAP reclaim above EMA 20",
                RuleType.ENTRY.value,
                {
                    "op": "all",
                    "args": [
                        _cmp(
                            _inp(OperandType.CLOSE.value, {}),
                            ComparisonOperator.CROSSES_ABOVE.value,
                            _inp(OperandType.VWAP.value, {"anchor": "D"}),
                        ),
                        _cmp(
                            _inp(OperandType.CLOSE.value, {}),
                            ComparisonOperator.GREATER.value,
                            _inp(OperandType.EMA.value, {"period": 20, "source": OperandType.CLOSE.value}),
                        ),
                    ],
                },
            ),
            _group(
                "Close below VWAP",
                RuleType.EXIT.value,
                _cmp(
                    _inp(OperandType.CLOSE.value, {}),
                    ComparisonOperator.LESS.value,
                    _inp(OperandType.VWAP.value, {"anchor": "D"}),
                ),
            ),
            _group(
                "1.5% Stop-Loss",
                RuleType.STOP_LOSS.value,
                _cmp(
                    _inp(OperandType.POSITION_PNL_PERCENTAGE.value, {}, source="trade"),
                    ComparisonOperator.LESS_EQUAL.value,
                    _inp(OperandType.CONSTANT.value, {"value": -1.5}),
                ),
            ),
        ]

    details = {
        "name": (custom_name or meta["name"]).strip()[:255],
        "description": meta["description"],
        "strategy_type": meta["strategy_type"],
        "market_type": meta["market_type"],
        "exchange": meta["exchange"],
        "instrument_type": meta["instrument_type"],
        "paper_trading_enabled": True,
        "live_trading_enabled": False,
    }
    return details, doc
