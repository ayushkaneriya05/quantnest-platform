"""Throughput benchmark for QuantNest backtesting Replay engine."""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from datetime import time as dt_time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

def main():
    from common.enums import InstrumentType, OrderType, ProductType, QuantityType, QuantityUnit, RuleType, Side
    from execution.preparation import PreparedMarket
    from execution.replay import Replay
    from execution.types import Candle, Contract
    from marketdata.calendar import MarketSessionCalendar


    ist = ZoneInfo("Asia/Kolkata")
    cal = MarketSessionCalendar("NSE", "Asia/Kolkata", dt_time(9, 15), dt_time(15, 30))
    n_bars = 50_000
    bars: list[Candle] = []
    cur = datetime(2024, 1, 1, 9, 15, tzinfo=ist)
    prices = 1000.0 + 50.0 * np.sin(np.arange(n_bars, dtype=np.float64) * 0.02)
    idx = 0
    while idx < n_bars:
        if cur.weekday() < 5:
            day_open = cur.replace(hour=9, minute=15)
            for m in range(375):
                if idx >= n_bars:
                    break
                c = float(prices[idx])
                o = c - 0.5
                opened = day_open + timedelta(minutes=m)
                bars.append(Candle(opened, opened + timedelta(minutes=1), o, c + 1.0, o - 1.0, c, 1000.0))
                idx += 1
        cur += timedelta(days=1)

    contract = Contract(1, "NSE:RELIANCE-EQ", "RELIANCE", InstrumentType.STOCK, "NSE", 10, Decimal("0.05"), 1, Decimal("1"))
    market = PreparedMarket(1, "NSE:RELIANCE-EQ", cal, {"1m": bars}, contract=contract)
    config = {
        "watchlist_instruments": [{"instrument_id": 1, "route_id": "r1", "leg_id": "l1"}],
        "time_rule": {"candle_timeframe": "1m", "timezone": "Asia/Kolkata", "trading_days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]},
        "entry_order_config": {"entry_side": Side.BUY, "entry_order_type": OrderType.MARKET, "product_type": ProductType.INTRADAY, "entry_group_operator": "OR"},
        "exit_order_config": {"exit_order_type": OrderType.MARKET, "stop_loss_group_operator": "OR", "target_group_operator": "OR", "exit_group_operator": "OR"},
        "position_sizing_rule": {"sizing_method": QuantityType.FIXED, "fixed_quantity": 10, "quantity_unit": QuantityUnit.UNITS},
        "rule_groups": [
            {
                "id": "e1", "name": "Entry", "rule_type": RuleType.ENTRY, "priority": 1, "is_active": True,
                "condition": {
                    "op": "compare",
                    "left": {"op": "input", "type": "EMA", "params": {"period": 9, "source": "CLOSE"}},
                    "comparison": "CROSSES_ABOVE",
                    "right": {"op": "input", "type": "EMA", "params": {"period": 21, "source": "CLOSE"}},
                },
            },
            {
                "id": "x1", "name": "Exit", "rule_type": RuleType.EXIT, "priority": 1, "is_active": True,
                "condition": {
                    "op": "compare",
                    "left": {"op": "input", "type": "EMA", "params": {"period": 9, "source": "CLOSE"}},
                    "comparison": "CROSSES_BELOW",
                    "right": {"op": "input", "type": "EMA", "params": {"period": 21, "source": "CLOSE"}},
                },
            },
        ],
    }

    t0 = time.perf_counter()
    replay = Replay(
        identity=99, version=1, config=config, markets=[market],
        start=bars[200].opened_at, end=bars[-1].closed_at,
        capital=Decimal("1000000"), profile={}, slippage=Decimal("0.01"),
    )
    for _ in replay.run():
        pass
    elapsed = time.perf_counter() - t0
    print(f"QuantNest Phase 3 Backtest Replay Benchmark ({n_bars:,} 1m bars):")
    print(f"  Elapsed        : {elapsed:.2f} s")
    print(f"  Throughput     : {n_bars / elapsed:,.0f} bars/sec")
    print(f"  Trades closed  : {len(replay.trades)}")
    print(f"  Retained orders: {len(replay.account.orders)} (pruned)")


if __name__ == "__main__":
    main()
