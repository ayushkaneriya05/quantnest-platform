"""Shared historical reads and pure candle aggregation, including live observations."""
import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, cast

import numpy as np
import pandas as pd

from .contracts import OHLCV, CandleRequest, HistoryRequest, interval_minutes, source_timeframe


class ChartRow(Protocol):
    Index: pd.Timestamp
    open: float
    high: float
    low: float
    close: float
    volume: float
    source_end: int
    available_at: int
    is_final: bool


def candle_frame(rows: np.ndarray, *, start: datetime | None = None, end: datetime | None = None) -> pd.DataFrame:
    """Decode the shared OHLCV + epoch buffer once for charts and execution."""
    stamps = rows[:, 5]
    valid = (rows[:, 0] > 0) & (stamps > 0)
    if start is not None:
        valid &= stamps >= start.timestamp()
    if end is not None:
        valid &= stamps < end.timestamp()
    frame = pd.DataFrame(rows[valid], columns=[*OHLCV, "time"])
    frame.index = pd.to_datetime(frame.pop("time"), unit="s", utc=True)
    return frame.loc[~frame.index.duplicated(keep="last")].sort_index()


def available_frame(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.loc[:, list(OHLCV)].copy()
    result.index = pd.DatetimeIndex(pd.to_datetime(frame["available_at"], unit="s", utc=True), name="timestamp")
    return result


def observed_bucket_start(instant: datetime, timeframe: str, zone) -> datetime:
    local = instant.astimezone(zone)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    minutes = interval_minutes(timeframe)
    if minutes:
        slot = (local.hour * 60 + local.minute) // minutes
        return midnight + timedelta(minutes=slot * minutes)
    if timeframe == "1W":
        return midnight - timedelta(days=midnight.weekday())
    return midnight.replace(day=1) if timeframe == "1M" else midnight


def _local_days(index, zone):
    """Group by exchange wall date before applying timezone-aware bucket boundaries."""
    return index.tz_convert(zone).tz_localize(None).normalize()


def observed_candles(data: pd.DataFrame, timeframe: str, zone, as_of: datetime, *,
                     source: str = "1m", include_open: bool = False) -> pd.DataFrame:
    """Group stored observations by local date and fixed interval boundaries."""
    columns = [*OHLCV, "source_start", "source_end", "available_at", "is_final"]
    if data.empty:
        return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], tz="UTC"))
    index = cast(pd.DatetimeIndex, data.index)
    day = _local_days(index, zone)
    minutes = interval_minutes(timeframe)
    if minutes:
        step = pd.Timedelta(minutes=minutes)
        midnight = day.tz_localize(zone, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")
        next_midnight = (day + pd.Timedelta(days=1)).tz_localize(zone, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")
        dated_bucket = midnight + ((index - midnight) // step) * step
        dated_close = (dated_bucket + step).where(dated_bucket + step <= next_midnight, next_midnight)
    else:
        if timeframe == "1W":
            bucket = day - pd.to_timedelta(day.dayofweek, unit="D")
            close = bucket + pd.Timedelta(days=7)
        elif timeframe == "1M":
            bucket = day - pd.to_timedelta(day.day - 1, unit="D")
            close = bucket + pd.offsets.MonthBegin()
        else:
            bucket, close = day, day + pd.Timedelta(days=1)
        dated_bucket = bucket.tz_localize(zone, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")
        dated_close = close.tz_localize(zone, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")
    source_end = index + pd.Timedelta(minutes=1) if source == "1m" else (
        (day + pd.Timedelta(days=1)).tz_localize(zone).tz_convert("UTC"))
    visible = index <= as_of if include_open and source == "1D" else source_end <= as_of
    frame = data.loc[visible, list(OHLCV)].assign(
        source_start=index.as_unit("s").asi8[visible],
        source_end=index.as_unit("s").asi8[visible],
        available_at=dated_close.as_unit("s").asi8[visible],
    )
    grouped = frame.groupby(dated_bucket[visible])
    result = grouped.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                         close=("close", "last"), volume=("volume", "sum"), source_start=("source_start", "min"),
                         source_end=("source_end", "max"), available_at=("available_at", "max"))
    result.index.name = "time"
    result["is_final"] = result["available_at"] <= as_of.timestamp()
    return result if include_open else result.loc[result["is_final"]]


def aggregate_live_candles(data: pd.DataFrame, timeframe: str, calendar, as_of: datetime) -> pd.DataFrame:
    """Build the forming live session from its minute observations."""
    columns = [*OHLCV, "source_end", "available_at", "is_final"]
    if data.empty:
        return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], tz="UTC"))
    minutes = interval_minutes(timeframe)
    index = cast(pd.DatetimeIndex, data.index)
    seconds = np.asarray(index.as_unit("s"), dtype=np.int64)
    buckets, visible = np.zeros(len(data), dtype=np.int64), np.zeros(len(data), dtype=bool)
    first = calendar.session_bounds(index[0])[0].date()
    last = cast(datetime, index[-1]).astimezone(calendar.zone).date()
    # Assign integer buckets in place. Build one DataFrame, rather than slicing
    # and copying a DataFrame for every trading day and session break.
    for day in calendar._date_range(first, last):
        if not calendar.is_trading_day(day):
            continue
        for opening, closing in calendar.trading_periods(day):
            left, right = np.searchsorted(seconds, [int(opening.timestamp()), int(closing.timestamp())])
            if left == right:
                continue
            values = seconds[left:right]
            if minutes:
                step, anchor = minutes * 60, int(opening.timestamp())
                buckets[left:right] = anchor + ((values - anchor) // step) * step
            else:
                buckets[left:right] = int(calendar.bucket_start(opening, timeframe).timestamp())
            visible[left:right] = values <= as_of.timestamp()
    if not visible.any():
        return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], tz="UTC"))
    # Group by the bucket array itself: a previously aggregated source may have
    # an index named "bucket", which would clash with a temporary column.
    frame = data.loc[visible, list(OHLCV)].assign(source_end=seconds[visible]).groupby(buckets[visible]).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"), source_end=("source_end", "max"),
    )
    frame.index = pd.to_datetime(frame.index, unit="s", utc=True).rename("time")
    frame["available_at"] = [int(calendar.candle_close(stamp.to_pydatetime(), timeframe).timestamp())
                             for stamp in cast(pd.DatetimeIndex, frame.index)]
    frame["is_final"] = frame["available_at"] <= as_of.timestamp()
    return frame


def build_frames(sources: dict[str, pd.DataFrame], timeframes: frozenset[str], calendar,
                 as_of: datetime) -> dict[str, pd.DataFrame]:
    """Pure calculation entry point; no database, provider or cache access."""
    return {tf: observed_candles(sources[source_timeframe(tf)], tf, calendar.zone, as_of,
                                source=source_timeframe(tf))
            for tf in sorted(timeframes) if source_timeframe(tf) in sources}


@dataclass
class CandleBatch:
    frame: pd.DataFrame
    quality: dict

    def records(self) -> list[dict]:
        return [
            {"time": int(row.Index.timestamp()), **{key: float(getattr(row, key)) for key in OHLCV[:4]},
             "volume": int(row.volume), "source_end": int(row.source_end),
             "available_at": int(row.available_at), "is_final": bool(row.is_final),
             "source": "provider", "revision": self.quality["updated_at"]}
            for row in cast(Iterator[ChartRow], self.frame.itertuples())
        ]


def read_source_data(request: HistoryRequest) -> tuple[pd.DataFrame, float]:
    """Read confirmed rows and their latest update time from a completed source range.

    Callers normalize the range with completed_request before reading. Coverage
    statistics are separate so live chart preparation does not calculate them.
    """
    from django.conf import settings

    from .models import Candle

    queryset = Candle.objects.filter(
        symbol=request.instrument.sym_ticker, provider=settings.MARKET_DATA_PROVIDER,
        timeframe=request.timeframe, provider_confirmed=True,
        time__gte=request.start, time__lt=request.end,
    ).order_by("time").values_list("time", *OHLCV, "updated_at")
    frame = pd.DataFrame.from_records(queryset.iterator(chunk_size=10000), columns=["time", *OHLCV, "updated_at"])
    updated_at = frame["updated_at"].max().timestamp() if not frame.empty else 0
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame.pop("time"), utc=True), name="time")
    if request.timeframe == "1D":
        local_dates = _local_days(frame.index, request.calendar.zone)
        frame = (frame.assign(local_date=local_dates).sort_values("updated_at", kind="stable")
                 .drop_duplicates("local_date", keep="last").drop(columns="local_date").sort_index())
    frame = frame.drop(columns="updated_at")
    frame = frame.astype({key: "float64" for key in OHLCV[:4]} | {"volume": "int64"})
    return frame, updated_at


def read_source(request: HistoryRequest) -> CandleBatch:
    """Read source rows with acquisition coverage for historical/analytical callers."""
    from .history import completed_request, data_revision, missing_history

    request = completed_request(request)
    frame, updated_at = read_source_data(request)
    gaps = missing_history(request)
    index = cast(pd.DatetimeIndex, frame.index)
    quality = {
        "source_timeframe": request.timeframe, "complete": not gaps,
        "available_count": len(frame),
        "observed_days": _local_days(index, request.calendar.zone).nunique(),
        "first_candle": cast(datetime, index[0]).isoformat() if len(index) else None,
        "last_candle": cast(datetime, index[-1]).isoformat() if len(index) else None,
        "pending_ranges": [[left.isoformat(), right.isoformat()] for left, right in gaps],
        "revision": data_revision(request.instrument.sym_ticker), "updated_at": updated_at, "empty": frame.empty,
    }
    return CandleBatch(frame, quality)


def read_candles(request: CandleRequest) -> CandleBatch:
    """Bounded read only. Call ensure_history explicitly to acquire missing data."""
    from django.conf import settings
    from django.core.cache import cache
    from django.utils import timezone as django_timezone

    from .history import data_revision

    calendar = request.calendar
    revision = data_revision(request.instrument.sym_ticker)
    # Historical reads only see completed source minutes. Active observations are
    # published separately, so repeated chart opens share a stable read window.
    source = source_timeframe(request.timeframe)
    as_of = min(request.end, django_timezone.now())
    end = max(request.start, as_of)
    identity = (settings.MARKET_DATA_PROVIDER, request.instrument.sym_ticker, request.timeframe, request.start.isoformat(),
                end.replace(second=0, microsecond=0).isoformat(), request.limit, request.include_open, revision, calendar.timezone_name)
    key = "marketdata:candles:observed:" + hashlib.sha256(repr(identity).encode()).hexdigest()
    stored = cache.get(key)
    if stored is not None:
        return stored
    batch = read_source(HistoryRequest(request.instrument, source, request.start, max(request.start, end), calendar))
    batch.frame = observed_candles(batch.frame, request.timeframe, calendar.zone, end, source=source,
                                   include_open=request.include_open)
    if request.limit:
        batch.frame = batch.frame.tail(request.limit)
    # Provider writes change the revision. Briefly cache pending/empty reads too.
    cache.set(key, batch, 30 if batch.quality["complete"] else 5)
    return batch


def prepare_frames(instrument, timeframes: frozenset[str], windows: dict, calendar, *,
                   on_progress: Callable[[float, str], None] | None = None,
                   skip_acquire: bool = False):
    """Prepare each source once; callers supply requirements rather than rule JSON."""
    from django.utils import timezone as django_timezone

    from .history import ensure_history

    sources, quality = {}, {}
    for index, (source, (start, end)) in enumerate(sorted(windows.items())):
        def report(fraction, message, *, index=index):
            if on_progress:
                on_progress((index + 0.8 * fraction) / len(windows), message)

        request = HistoryRequest(instrument, source, start, end, calendar)
        if skip_acquire:
            fetched, err, retryable, complete_flag = 0, "", False, True
        else:
            result = ensure_history(request, on_progress=report if on_progress else None)
            fetched, err, retryable, complete_flag = result.fetched, result.error, result.retryable, result.complete
        report(1, f'Reading confirmed {source} candles for {instrument.sym_ticker}...')
        batch = read_source(request)
        sources[source] = batch.frame
        quality[source] = {**batch.quality, "fetched": fetched, "error": err, "retryable": retryable,
                           "complete": complete_flag and batch.quality["complete"]}
    as_of = min(max(end for _, end in windows.values()), django_timezone.now())
    if on_progress:
        on_progress(1, f'Building strategy candle timeframes for {instrument.sym_ticker}...')
    frames = build_frames(sources, timeframes, calendar, as_of)
    return frames, {
        "instrument": instrument.sym_ticker, "complete": all(item["complete"] for item in quality.values()),
        "timeframes": {tf: quality[source_timeframe(tf)] for tf in timeframes},
    }
