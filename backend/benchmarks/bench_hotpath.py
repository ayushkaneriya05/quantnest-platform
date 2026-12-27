"""Micro-benchmarks for QuantNest hot paths (Seqlock SHM v5, O(1) Indicators, AccountOwner)."""
from __future__ import annotations

import os
import sys
import tempfile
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
    from common.enums import CandleTimeframe, ExecutionMode, InstrumentType, OperandType, OrderType, Side
    from execution.features import Feature
    from execution.owner import AccountOwner
    from execution.types import Account, Candle, Contract, Intent, Tick
    from execution.worker import partition
    from marketdata.calendar import MarketSessionCalendar
    from marketdata.shared_memory import SharedMemoryManager

    for mode in (ExecutionMode.TERMINAL, ExecutionMode.PAPER, ExecutionMode.LIVE):
        for suffix in ((1,), (1, "route", "leg")):
            assert partition((mode, *suffix), 8) == partition((mode.value, *suffix), 8)


    with tempfile.TemporaryDirectory() as tmp:
        os.environ["QUANTNEST_RUNTIME_DIR"] = tmp
        writer = SharedMemoryManager("NSE:NIFTY50-INDEX", CandleTimeframe.M1, max_size=2048, create=True)
        reader = SharedMemoryManager("NSE:NIFTY50-INDEX", CandleTimeframe.M1, create=False)
        # Keep synthetic timestamps in the past so this measures the normal
        # write path and avoids triggering the forward-clock-skew guard.
        now = time.time() - 10
        writer.update_current_candle(24500.0, 0.0, timestamp=now, received_time=now)

        # 1. Idle lock-free seqlock poll
        idle_us = []
        for _ in range(10_000):
            t0 = time.perf_counter_ns()
            reader.read_observations(1, 64)
            idle_us.append((time.perf_counter_ns() - t0) / 1000.0)

        # 2. Write + read tick round-trip
        rw_us = []
        seq = 1
        for i in range(5_000):
            t0 = time.perf_counter_ns()
            seq = writer.update_current_candle(24500.0 + (i % 50) * 0.05, 10.0, timestamp=now + i * 0.001, received_time=time.time())
            reader.read_observations(seq - 1, 64)
            rw_us.append((time.perf_counter_ns() - t0) / 1000.0)

        # Keep integrity checks outside the timed loops. A fast but stale
        # reader must not produce a successful benchmark.
        rows, lost, _, generation, gap = reader.read_observations(seq - 1, 64)
        assert not lost and rows.shape[0] == 1 and rows[0, 0] == seq and gap == 0
        writer.mark_gap()
        rows, lost, _, resumed, gap = reader.read_observations(seq, 64)
        assert not lost and not len(rows) and resumed > generation and gap == seq
        assert reader.latest_tick() is None
        reader.close()
        writer.close()

    # 3. 10 simultaneous O(1) incremental indicators per bar
    cal = MarketSessionCalendar("NSE", "Asia/Kolkata", dt_time(9, 15), dt_time(15, 30))
    feats = [
        Feature(OperandType.SMA, {"period": 50, "source": "CLOSE"}, calendar=cal, capacity=200),
        Feature(OperandType.EMA, {"period": 50, "source": "CLOSE"}, calendar=cal, capacity=200),
        Feature(OperandType.WMA, {"period": 50, "source": "CLOSE"}, calendar=cal, capacity=200),
        Feature(OperandType.HMA, {"period": 50, "source": "CLOSE"}, calendar=cal, capacity=200),
        Feature(OperandType.BOLLINGER_BANDS, {"period": 50, "std_dev": 2, "output_line": "UPPER"}, calendar=cal, capacity=200),
        Feature(OperandType.DONCHIAN_CHANNEL, {"period": 50, "output_line": "UPPER"}, calendar=cal, capacity=200),
        Feature(OperandType.STOCHASTIC, {"k_period": 14, "d_period": 3, "smooth": 3, "output_line": "D"}, calendar=cal, capacity=200),
        Feature(OperandType.ICHIMOKU_CLOUD, {"tenkan": 9, "kijun": 26, "senkou": 52, "output_line": "SENKOU_A"}, calendar=cal, capacity=200),
        Feature(OperandType.KAMA, {"period": 20, "source": "CLOSE"}, calendar=cal, capacity=200),
        Feature(OperandType.RSI, {"period": 14, "source": "CLOSE"}, calendar=cal, capacity=200),
    ]
    ist = ZoneInfo("Asia/Kolkata")
    t_start = datetime(2025, 1, 6, 9, 15, tzinfo=ist)
    ind_us = []
    for i in range(1000):
        c = 100.0 + (i % 15) * 0.5
        opened = t_start + timedelta(minutes=i)
        bar = Candle(opened, opened + timedelta(minutes=1), c, c + 1.0, c - 1.0, c + 0.2, 500.0)
        t0 = time.perf_counter_ns()
        for f in feats:
            f.update(bar)
        ind_us.append((time.perf_counter_ns() - t0) / 1000.0)

    # 4. AccountOwner.observe() with 50 open positions on distinct symbols
    acct = Account((ExecutionMode.PAPER, 1), Decimal("10000000"))
    owner = AccountOwner(acct)
    base_dt = datetime(2025, 1, 6, 10, 0, tzinfo=ist)
    for i in range(50):
        sym = f"NSE:SYM{i}-EQ"
        contract = Contract(i + 1, sym, sym, InstrumentType.STOCK, "NSE", 10, Decimal("0.05"), 1, Decimal("1"))
        owner.contracts[i + 1] = contract
        owner.calendars[sym] = cal
        unit = (ExecutionMode.PAPER, 1, f"r{i}", "l1")
        acct.versions[1] = 1
        acct.statuses[1] = "RUNNING"
        owner.accept(
            Intent(f"ord-{i}", acct.key, unit, 1, 0, 1, base_dt, Side.BUY, "BENCH", Decimal("100"),
                   order_type=OrderType.LIMIT, limit_price=Decimal("100"), quantity=1, manual=True, binding=(i + 1, i + 1)),
            contract,
        )
        owner.observe(Tick(sym, 2, base_dt + timedelta(seconds=1), 99.5, 10.0))

    obs_us = []
    for i in range(5_000):
        tick = Tick("NSE:SYM0-EQ", 10 + i, base_dt + timedelta(seconds=2 + i * 0.01), 100.5, 10.0)
        t0 = time.perf_counter_ns()
        owner.observe(tick)
        obs_us.append((time.perf_counter_ns() - t0) / 1000.0)

    print("QuantNest hot-path latency (microseconds)")
    for label, samples in (
        ("Shared memory idle poll", idle_us),
        ("Shared memory write + read", rw_us),
        ("10 indicators per bar", ind_us),
        ("AccountOwner.observe (50 positions)", obs_us),
    ):
        p50, p95, p99 = np.percentile(samples, [50, 95, 99])
        print(f"  {label:<36} p50={p50:.2f}  p95={p95:.2f}  p99={p99:.2f}")


if __name__ == "__main__":
    main()
