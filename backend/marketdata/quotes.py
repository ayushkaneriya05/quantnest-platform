"""Shared display/valuation prices. Execution uses the local observation buffer."""
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import TypedDict, cast

from django.conf import settings
from django.core.cache import caches

from .contracts import SOURCE_TIMEFRAMES, normalize_symbol
from .streaming import MarketDataStreamer

cache = caches["marketdata"]


class QuoteSnapshot(TypedDict):
    symbol: str
    price: float | None
    timestamp: str | None
    updated_at: str | None
    source: str
    available: bool
    change_percent: float | None


OBSERVED_QUOTE_CACHE_TTL_SECONDS = 300


def publish_quotes_batch(quotes: dict[str, dict]) -> dict[str, QuoteSnapshot]:
    """Pipeline all quote cache updates in one Redis round-trip via cache.set_many()."""
    if not quotes:
        return {}
    prefix = f"marketdata:quote:{settings.MARKET_DATA_PROVIDER}:"
    payloads: dict[str, QuoteSnapshot] = {}
    cache_entries: dict[str, QuoteSnapshot] = {}
    for symbol, quote in quotes.items():
        payload = cast(QuoteSnapshot, {**quote, "symbol": symbol, "source": "observed", "available": True})
        payloads[symbol] = payload
        cache_entries[f"{prefix}{symbol}"] = payload
    cache.set_many(cache_entries, OBSERVED_QUOTE_CACHE_TTL_SECONDS)
    return payloads


def _stored_quote(symbol: str) -> dict:
    from instruments.models import Instrument
    from .calendar import MarketSessionCalendar, day_start
    from .models import Candle
    now = datetime.now(timezone.utc)
    try:
        calendar = MarketSessionCalendar.for_symbol(symbol)
    except (ValueError, Instrument.DoesNotExist):
        return {}
    day = day_start(now, calendar.zone)
    candles = Candle.objects.filter(symbol=symbol, provider=settings.MARKET_DATA_PROVIDER,
                                    provider_confirmed=True, time__lte=now)
    candidates = []
    for source in SOURCE_TIMEFRAMES:
        series = candles.filter(timeframe=source, time__lt=day if source == "1D" else now.replace(second=0, microsecond=0))
        row = series.filter(time__gte=now - timedelta(days=7)).order_by("-time").first()
        if row is not None:
            candidates.append(row)
    if not candidates:
        # One older-price fallback, instead of an unbounded scan for each
        # missing source family (e.g. no daily series for a minute-only symbol).
        row = candles.filter(timeframe__in=SOURCE_TIMEFRAMES, time__lt=day).order_by("-time").first()
        if row is None:
            return {}
        candidates.append(row)
    newest = max(candidates, key=lambda row: row.time)
    opening = day_start(newest.time, calendar.zone)
    closing = opening + timedelta(days=1)
    if closing <= now and not any(row.timeframe == "1D" and row.time >= opening for row in candidates):
        daily = candles.filter(timeframe="1D", time__gte=opening, time__lt=closing).order_by("-time").first()
        if daily is not None:
            candidates.append(daily)
    # A confirmed daily close is newer than the opening of the last minute.
    # Compare when values became available, preferring the daily close on ties.
    def available_at(row):
        return day_start(row.time, calendar.zone) + timedelta(days=1) if row.timeframe == "1D" else row.time + timedelta(minutes=1)

    latest = max(candidates, key=lambda row: (available_at(row), row.timeframe == "1D"))
    opening = day_start(latest.time, calendar.zone)
    # A missing recent daily series must not scan years of compressed history
    # merely to display a change percentage. Leave it unknown when absent.
    previous = candles.filter(timeframe="1D", time__gte=opening - timedelta(days=31),
                              time__lt=opening).order_by("-time").first()
    price = float(latest.close)
    return {
        "symbol": symbol, "price": price, "source": "history", "available": True,
        "timestamp": available_at(latest).isoformat(),
        "updated_at": latest.updated_at.isoformat(),
        "change_percent": (price / float(previous.close) - 1) * 100 if previous else None,
    }


def read_quotes(symbols: list[str], *, include_history: bool = True) -> dict[str, QuoteSnapshot]:
    """Batch display reads. Portfolios already have persisted marks on a cache miss."""
    symbols = list(dict.fromkeys(normalize_symbol(symbol) for symbol in symbols))
    source = settings.MARKET_DATA_PROVIDER
    cached = cache.get_many([f'marketdata:{kind}:{source}:{symbol}' for symbol in symbols for kind in ('quote', 'rest-quote')])
    return {symbol: _read_quote(symbol, [cached.get(f'marketdata:{kind}:{source}:{symbol}') for kind in ('quote', 'rest-quote')], include_history) for symbol in symbols}


def read_quote(sym_ticker: str) -> QuoteSnapshot:
    return read_quotes([sym_ticker])[normalize_symbol(sym_ticker)]


def _read_quote(symbol: str, observations: list, include_history: bool) -> QuoteSnapshot:
    source = settings.MARKET_DATA_PROVIDER
    observations = [value for value in observations if value]
    if observations:
        # REST's `tt` can identify the quote date rather than an exact trade time.
        # Compare acquisition/receipt time across the two independent transports.
        return max(observations, key=lambda value: datetime.fromisoformat(value['updated_at']))
    if include_history:
        # History is cached by revision; a provider correction changes this key.
        from .history import data_revision
        key = f"marketdata:last-close:{source}:{symbol}:{data_revision(symbol)}"
        stored = cache.get(key)
        if stored is None:
            stored = _stored_quote(symbol)
            cache.set(key, stored, 30)
        if stored:
            return cast(QuoteSnapshot, stored)
    return {"symbol": symbol, "price": None, "timestamp": None, "updated_at": None,
            "source": "unavailable", "available": False, "change_percent": None}


def refresh_quotes(symbols: list[str]) -> dict[str, QuoteSnapshot]:
    """Load a display snapshot in batches, then let WebSocket ticks keep it current."""
    from .providers import provider
    symbols = list(dict.fromkeys(normalize_symbol(symbol) for symbol in symbols))
    keys = {symbol: f"marketdata:rest-quote:{settings.MARKET_DATA_PROVIDER}:{symbol}" for symbol in symbols}
    cached = cache.get_many(keys.values())
    # Reuse a short-lived REST snapshot across browsers; reserve only missing symbols.
    pending = [symbol for symbol, key in keys.items()
               if key not in cached and cache.add(f"{key}:loading", True, 5)]
    if pending:
        for symbol, value in provider().quotes(pending).items():
            if symbol in keys and isfinite(float(value["price"])) and value["price"] > 0:
                snapshot = {**value, "symbol": symbol, "available": True}
                cache.set(keys[symbol], snapshot, 60)
                # Other browsers may have reused the in-flight acquisition marker.
                MarketDataStreamer.publish(MarketDataStreamer.symbol_group(symbol), {"type": "tick", "data": snapshot})
    return read_quotes(symbols)
