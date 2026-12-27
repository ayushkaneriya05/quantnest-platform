"""Prepare shared features once, then advance them with local market observations."""
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import cast

from common.enums import CandleTimeframe
from marketdata.calendar import day_start
from marketdata.candles import aggregate_live_candles, candle_frame, observed_bucket_start, observed_candles
from marketdata.contracts import OHLCV, source_timeframe
from marketdata.shared_memory import SharedMemoryManager

from .compiler import CandleHistoryConflict, FeatureGraph, Program
from .types import Candle, Tick


@dataclass(slots=True)
class PreparedSymbol:
    symbol: str
    graph: FeatureGraph
    forming: dict[str, Candle]
    cursor: int
    generation: int
    revisions: dict[str, int]


def required_depths(programs) -> dict[str, int]:
    depths = {}
    for program in programs:
        for source, count in program.sources.items():
            depths[source] = max(depths.get(source, 0), count)
    return depths


def prepare_symbol(symbol: str, programs: list[Program]) -> PreparedSymbol:
    """Keep ORM connections local to the controller's preparation thread."""
    from django.db import close_old_connections

    close_old_connections()
    try:
        return _prepare_symbol(symbol, programs)
    finally:
        close_old_connections()


def _warmup_candles(frame):
    for stamp, opening, high, low, close, volume, available in frame.loc[:, [*OHLCV, "available_at"]].itertuples(name=None):
        yield Candle(stamp.to_pydatetime(), datetime.fromtimestamp(available, UTC),
                     opening, high, low, close, volume)


def _prepare_symbol(symbol: str, programs: list[Program]) -> PreparedSymbol:
    """Background preparation only: batch frames are discarded after node warmup."""
    if not programs:
        raise ValueError('Feature preparation needs at least one strategy program.')
    # Different contract warmups share the compiled calendar. Holiday loading
    # and period caches belong to this graph, never to a concurrent warmup.
    calendar = deepcopy(programs[0].calendar)
    depths = required_depths(programs)
    timeframes = {timeframe for program in programs for timeframe in program.counts}
    from marketdata.live_feed import LiveMarketDataRegistry
    if not LiveMarketDataRegistry.is_ready(symbol, depths, LiveMarketDataRegistry.get_state()):
        raise ValueError('Waiting for confirmed subscriptions and prepared market history.')
    # A running daily/weekly candle also needs today's completed minute history.
    if CandleTimeframe.D1 in depths:
        depths[CandleTimeframe.M1] = max(depths.get(CandleTimeframe.M1, 0), calendar.session_minutes + 2)
    buffers = {}
    try:
        for source in depths or {CandleTimeframe.M1: 1}:
            buffers[source] = SharedMemoryManager(symbol, source)
        snapshots = {source: buffer.snapshot(depths.get(source, 1)) for source, buffer in buffers.items()}
        now = datetime.fromtimestamp(snapshots[CandleTimeframe.M1].captured_at, UTC)
        if not depths:
            # A newly listed/illiquid option can have no candles and still
            # supply valid ticks. Subscribe now; never invent warmup prices.
            calendar.load_holidays(now.date()-timedelta(days=7), now.date()+timedelta(days=31))
            graph = FeatureGraph(calendar, capacity=256)
            for program in programs:
                graph.register(program)
            minute = snapshots[CandleTimeframe.M1]
            return PreparedSymbol(symbol, graph, {}, minute.sequence, minute.generation,
                                  {CandleTimeframe.M1: minute.history_revision})
        sources = {source: candle_frame(snapshot.rows) for source, snapshot in snapshots.items()}
        dates = [cast(datetime, frame.index[0]).date() for frame in sources.values() if not frame.empty]
        if not dates:
            raise ValueError('Waiting for market history to populate the observation buffer.')
        calendar.load_holidays(min(dates), now.astimezone(calendar.zone).date() + timedelta(days=31))
        # The daily buffer can contain today's forming row. Today's minute
        # history below is its only source, so volume is not counted twice.
        if CandleTimeframe.D1 in sources:
            frame = sources[CandleTimeframe.D1]
            sources[CandleTimeframe.D1] = frame.loc[[calendar.candle_close(at, CandleTimeframe.D1) <= now for at in frame.index]]
        graph = FeatureGraph(calendar, capacity=max(max(program.counts.values()) for program in programs) + 256)
        for program in programs:
            graph.register(program)
        forming = {}
        today = calendar.session_bounds(now)[0]
        local_day = day_start(today, calendar.zone)
        for tf in timeframes:
            source = source_timeframe(tf)
            data = sources[source]
            history = observed_candles(data.loc[data.index < local_day], tf, calendar.zone, now,
                                       source=source, include_open=True)
            live_bucket = observed_bucket_start(today, tf, calendar.zone)
            prefix = None
            for item in _warmup_candles(history):
                if source == CandleTimeframe.D1 and item.opened_at == live_bucket:
                    prefix = item
                elif item.closed_at <= now:
                    graph.append(tf, item)
            minute_frame = sources[CandleTimeframe.M1]
            active = aggregate_live_candles(minute_frame.loc[minute_frame.index >= today], tf, calendar, now)
            for item in _warmup_candles(active):
                if prefix is not None:
                    item = replace(item, open=prefix.open, high=max(prefix.high, item.high),
                                   low=min(prefix.low, item.low), volume=prefix.volume + item.volume)
                    prefix = None
                if item.closed_at <= now:
                    graph.append(tf, item)
                else:
                    forming[tf] = item
            if prefix is not None:
                item = replace(prefix, closed_at=calendar.candle_close(prefix.opened_at, tf))
                if item.closed_at <= now:
                    graph.append(tf, item)
                else:
                    forming[tf] = item
        minute = snapshots[CandleTimeframe.M1]
        return PreparedSymbol(symbol, graph, forming, minute.sequence, minute.generation,
                              {tf: snapshot.history_revision for tf, snapshot in snapshots.items()})
    finally:
        for buffer in buffers.values():
            buffer.close()


def complete(symbol: PreparedSymbol, at: datetime) -> bool:
    """Close observed buckets on the clock even when the next tick is quiet."""
    changed = False
    for tf, candle in tuple(symbol.forming.items()):
        if candle.closed_at <= at:
            symbol.graph.append(tf, candle)
            del symbol.forming[tf]
            changed = True
    return changed


def observe(symbol: PreparedSymbol, tick: Tick) -> None:
    calendar = symbol.graph.calendar
    if not calendar.is_open(tick.event_time):
        complete(symbol, tick.event_time)
        return
    # The clock (or startup snapshot) can close a bucket before its final tick
    # reaches us. Never reopen it or update recursive indicators twice. SHM
    # already contains this tick; background preparation rebuilds its features.
    candles = {}
    for tf in symbol.graph.counts:
        previous = symbol.forming.get(tf)
        if previous is not None and previous.opened_at <= tick.event_time < previous.closed_at:
            # Reuse the exchange boundaries until this bucket closes.
            candles[tf] = replace(previous, high=max(previous.high, tick.price),
                                  low=min(previous.low, tick.price), close=tick.price,
                                  volume=previous.volume + tick.volume)
            continue
        if previous is not None and tick.event_time < previous.opened_at:
            raise CandleHistoryConflict(f'Late tick precedes the forming {tf} candle for {symbol.symbol}.')
        opened = calendar.bucket_start(tick.event_time, tf)
        closed = calendar.candle_close(opened, tf)
        completed = symbol.graph.completed.get(tf)
        if completed is not None and closed <= completed:
            raise CandleHistoryConflict(f'Late tick changed completed {tf} history for {symbol.symbol}.')
        candles[tf] = Candle(opened, closed, tick.price, tick.price, tick.price, tick.price, tick.volume)
    # Validate all timeframes before modifying any of their forming candles.
    complete(symbol, tick.event_time)
    symbol.forming.update(candles)
