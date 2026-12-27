"""Chart orchestration over the common reader; history acquisition is bounded."""
import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from datetime import time as clock_time
from typing import cast

import pandas as pd
from common.enums import ChartTimeframe
from common.redis import runtime_redis
from django.conf import settings
from django.utils import timezone as django_timezone
from instruments.models import Instrument

from .calendar import MarketSessionCalendar, day_start
from .candles import candle_frame, observed_bucket_start, observed_candles, read_candles, read_source_data
from .contracts import OHLCV, CandleRequest, HistoryRequest, interval_minutes, normalize_symbol, source_timeframe
from .history import completed_request, data_revision, ensure_history, missing_history
from .models import Candle

INTERVALS = ChartTimeframe.values
PREVIOUS_SESSION_LOOKBACK_DAYS = 7


def _recent_session_gaps(history: HistoryRequest, now, rows):
    """Check recent provider coverage without assigning today's hours to past dates."""
    calendar = history.calendar
    today = day_start(now, calendar.zone)
    yesterday = today.date() - timedelta(days=1)
    lookback_start = today - timedelta(days=PREVIOUS_SESSION_LOOKBACK_DAYS)
    if history.end <= lookback_start:
        # An expired contract can end before the entire recent-session window.
        # Its own historical page still uses normal range-based acquisition.
        return []
    last_observed = next((datetime.fromtimestamp(row["time"], UTC) for row in reversed(rows)
                          if row["time"] < today.timestamp()), None)
    if last_observed is None and rows:
        # A page of today's bars can push the last prior date out of the response.
        last_observed = Candle.objects.filter(
            symbol=history.instrument.sym_ticker, provider=settings.MARKET_DATA_PROVIDER, timeframe=history.timeframe,
            provider_confirmed=True, time__gte=lookback_start, time__lt=today,
        ).order_by("-time").values_list("time", flat=True).first()
    past_start = max(lookback_start, day_start(last_observed, calendar.zone)) if last_observed else lookback_start
    periods = [(past_start, today)]
    # If a configured session crosses midnight, check only its elapsed portion today.
    periods.extend((today, closes) for _, closes in calendar.trading_periods(yesterday) if closes > today)
    periods.extend(calendar.trading_periods(today.date()))
    window = completed_request(replace(history, start=past_start, end=min(history.end, periods[-1][1])))
    gaps = missing_history(window) if window.start < window.end else []
    return [(max(left, opens), min(right, closes)) for left, right in gaps for opens, closes in periods
            if left < closes and opens < right]


class ChartDataService:
    @classmethod
    def chart_window(cls, symbol, resolution=ChartTimeframe.M1, limit=300, before=None, *, fetch_missing=False):
        symbol = normalize_symbol(symbol)
        instrument = Instrument.objects.get(sym_ticker=symbol)
        calendar = MarketSessionCalendar.for_instrument(instrument)
        minutes = interval_minutes(resolution)
        limit = max(1, min(int(limit), 1000))
        now = django_timezone.now()
        day = now.astimezone(calendar.zone).date()
        calendar.load_holidays(day - timedelta(days=1), day + timedelta(days=15))
        opening, closing = calendar.session_bounds(now)
        end = datetime.fromtimestamp(float(before), UTC) if before is not None else now
        if instrument.expiry_date is not None:
            expiry_boundary = datetime.combine(instrument.expiry_date + timedelta(days=1), clock_time.min, calendar.zone)
            end = min(end, expiry_boundary)
        days = (max(7, int(limit * minutes / calendar.session_minutes * 2.2) + 7) if minutes else
                int(limit * {ChartTimeframe.D1: 1.6, ChartTimeframe.W1: 8, ChartTimeframe.MN1: 32}[resolution]) + 7)
        first = end - timedelta(days=days)
        start = day_start(first, calendar.zone) if minutes else observed_bucket_start(first, resolution, calendar.zone)
        request = CandleRequest(instrument, resolution, start, end, calendar, limit + 1, include_open=True)
        batch = read_candles(request)
        rows = batch.records()
        history_start = datetime.fromtimestamp(rows[-limit]["time"], UTC) if len(rows) >= limit else start
        history = completed_request(HistoryRequest(instrument, source_timeframe(resolution), history_start, end, calendar))
        # A full page can hide gaps in recently observed sessions.
        recent_gaps = _recent_session_gaps(history, now, rows) if before is None and minutes else []
        gaps = recent_gaps
        if recent_gaps:
            left, right = recent_gaps[-1]
            history = replace(history, start=left, end=right)
        elif fetch_missing or len(rows) < limit:
            gaps = missing_history(history)
        error, fetched, attempted = "", 0, False
        if fetch_missing and gaps:
            result = ensure_history(history, max_requests=1)
            error, fetched, attempted = result.error, result.fetched, result.requests > 0
            if result.changed:
                batch = read_candles(request)
                rows = batch.records()
            gaps = [*recent_gaps[:-1], *result.missing]
        more = len(rows) > limit or bool(gaps)
        if minutes:
            seen = set()
            for index, row in enumerate(rows):
                stamp = datetime.fromtimestamp(row["time"], UTC)
                session = int(day_start(stamp, calendar.zone).timestamp())
                row["session_open"] = session
                row["session_start"] = session not in seen and (index > 0 or len(rows) < limit + 1)
                seen.add(session)
        rows = rows[-limit:]
        if before is None:
            cached = cast(str | None, runtime_redis().get(f"quantnest:chart-live:{symbol}:{resolution}"))
            if cached:
                live = json.loads(cached)
                if live["data_revision"] == data_revision(symbol) and (
                        not rows or live["time"] > rows[-1]["time"]
                        or live["time"] == rows[-1]["time"] and live["revision"] >= rows[-1]["revision"]):
                    if rows and rows[-1]["time"] == live["time"] and rows[-1].get("session_start"):
                        live["session_start"] = True
                    rows = [row for row in rows if row["time"] < live["time"]] + [live]
                    rows = rows[-limit:]
        transitions = [boundary.timestamp() for offset in range(15)
                       for left, right in calendar.trading_periods(day + timedelta(days=offset))
                       for boundary in (left, right) if boundary > now]
        return {
            "symbol": symbol, "interval": resolution, "candles": rows,
            "pagination": {"has_more": more or len(rows) >= limit,
                           "next_before": rows[0]["time"] if rows else int(start.timestamp())},
            "source": {"database_count": len(batch.frame), "fetched_count": fetched, "fetch_attempted": attempted},
            "backfill_requested": bool(gaps) and not bool(error),
            "session_backfill_pending": bool(recent_gaps and gaps), "history_error": error,
            "data_revision": batch.quality["revision"],
            "session": {"timezone": calendar.timezone_name, "open": opening.timestamp(), "close": closing.timestamp(),
                        "is_open": calendar.is_open(now), "next_transition": min(transitions) if transitions else None},
            "active_bucket": int(observed_bucket_start(now, resolution, calendar.zone).timestamp()), "intervals": INTERVALS,
        }


class LiveChartPublisher:
    """Prepare shared history once per source minute; publish the active bar cheaply."""
    def __init__(self):
        self.subscriptions, self.calendars, self.prefixes = {}, {}, {}
        self.last_refresh = 0

    def _refresh_subscriptions(self):
        """Drop expired browser demand and release caches for closed charts."""
        now = time.monotonic()
        if now - self.last_refresh < 1:
            return
        redis = runtime_redis()
        redis.zremrangebyscore("quantnest:chart-subscriptions", "-inf", time.time() - 75)
        self.subscriptions = {}
        for value in cast(list[str], redis.zrange("quantnest:chart-subscriptions", 0, -1)):
            symbol, interval, _ = json.loads(value)
            self.subscriptions.setdefault(symbol, set()).add(interval)
        self.calendars = {symbol: value for symbol, value in self.calendars.items() if symbol in self.subscriptions}
        self.prefixes = {symbol: value for symbol, value in self.prefixes.items() if symbol in self.subscriptions}
        self.last_refresh = now

    @staticmethod
    def _prepare_prefixes(instrument, calendar, starts, instant, observations):
        """Share one minute read and at most one daily read across all chart intervals."""
        daily_intervals = {interval for interval in starts if source_timeframe(interval) == ChartTimeframe.D1}
        session_open = day_start(instant, calendar.zone)
        first = min(session_open if interval in daily_intervals else start for interval, start in starts.items())
        minutes, _ = read_source_data(completed_request(
            HistoryRequest(instrument, ChartTimeframe.M1, first, instant, calendar)))
        observed = candle_frame(observations, start=first, end=instant)
        # Provider corrections win over observations at the same source timestamp.
        sources = {ChartTimeframe.M1: minutes.combine_first(observed).sort_index()}
        if daily_intervals:
            days = observed_candles(sources[ChartTimeframe.M1], ChartTimeframe.D1, calendar.zone,
                                    instant, include_open=True).loc[:, list(OHLCV)]
            first_day = min(starts[interval] for interval in daily_intervals)
            if first_day < session_open:
                stored, _ = read_source_data(completed_request(
                    HistoryRequest(instrument, ChartTimeframe.D1, first_day, session_open, calendar)))
                stored = observed_candles(stored, ChartTimeframe.D1, calendar.zone, instant, source="1D")
                days = stored.loc[:, list(OHLCV)].combine_first(days).sort_index()
            sources[ChartTimeframe.D1] = days
        prefixes = {}
        for interval, start in starts.items():
            source = source_timeframe(interval)
            frame = observed_candles(sources[ChartTimeframe(source)], interval, calendar.zone, instant,
                                     source=source, include_open=True)
            rows = frame.loc[frame.index == pd.Timestamp(start)]
            prefixes[interval] = rows.iloc[-1].to_dict() if not rows.empty else None
        return prefixes

    def publish(self, symbol, read_observations):
        from .streaming import MarketDataStreamer
        self._refresh_subscriptions()
        if symbol not in self.subscriptions:
            return
        latest = read_observations(symbol, 1)
        if not len(latest) or latest[-1][5] <= 0:
            return
        raw = latest[-1]
        instant = datetime.fromtimestamp(raw[5], UTC)
        if symbol not in self.calendars or time.monotonic() - self.calendars[symbol][0] >= 60:
            instrument = Instrument.objects.get(sym_ticker=symbol)
            calendar = MarketSessionCalendar.for_instrument(instrument)
            calendar.load_holidays(instant.astimezone(calendar.zone).date() - timedelta(days=40),
                                   instant.astimezone(calendar.zone).date() + timedelta(days=31))
            self.calendars[symbol] = time.monotonic(), instrument, calendar
        _, instrument, calendar = self.calendars[symbol]
        if not calendar.is_open(instant):
            return
        revision = data_revision(symbol)
        starts = {interval: observed_bucket_start(instant, interval, calendar.zone) for interval in self.subscriptions[symbol]}
        marker = int(raw[5]), revision, calendar.signature, tuple(sorted(starts))
        if symbol not in self.prefixes or self.prefixes[symbol][0] != marker:
            # Read only the bounded session window (<=1440 minute bars) instead of copying all 10k SHM rows.
            self.prefixes[symbol] = marker, self._prepare_prefixes(
                instrument, calendar, starts, instant, read_observations(symbol, 1440))
        redis = runtime_redis()
        session_open = int(day_start(instant, calendar.zone).timestamp())
        for interval, start in starts.items():
            prefix = self.prefixes[symbol][1][interval]
            candle = {
                "time": int(start.timestamp()), "open": float(prefix["open"]) if prefix else float(raw[0]),
                "session_open": session_open,
                "high": max(float(prefix["high"]), float(raw[1])) if prefix else float(raw[1]),
                "low": min(float(prefix["low"]), float(raw[2])) if prefix else float(raw[2]),
                "close": float(raw[3]), "volume": int(prefix["volume"] if prefix else 0) + int(raw[4]),
                "revision": time.time(), "data_revision": revision, "source": "observed", "is_final": False,
                "source_end": int(raw[5]),
            }
            MarketDataStreamer.publish(MarketDataStreamer.chart_group(symbol, interval), {
                "type": "chart.candle", "symbol": symbol, "interval": interval,
                "candle": {key: candle[key] for key in ("time", *OHLCV, "revision", "session_open")}})
            redis.set(f"quantnest:chart-live:{symbol}:{interval}", json.dumps(candle), ex=90)
