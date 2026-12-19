"""The only historical acquisition/writing path, shared by all application features."""
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import cast

from django.conf import settings
from django.db import OperationalError, transaction
from django.db.models import Q
from django.utils import timezone as django_timezone
from redis.exceptions import LockError, RedisError

from common.redis import runtime_redis
from instruments.models import Instrument
from .calendar import day_start
from .contracts import HistoryRequest, HistoryResult, OHLCV, ProviderError, valid_candle
from .models import Candle, HistoryCoverage

logger = logging.getLogger(__name__)
RECHECK_DELAY = timedelta(minutes=5)
EMPTY_RECHECK_DELAY = timedelta(hours=6)


def revision_key(symbol: str) -> str:
    return f"quantnest:data-revision:{settings.MARKET_DATA_PROVIDER}:{symbol}"


def data_revision(symbol: str) -> int:
    return int(cast(str | None, runtime_redis().get(revision_key(symbol))) or 0)


def publish_revision(symbol: str):
    # Cache publication must not turn a committed ingestion into an API failure.
    # Readers also have bounded cache lifetimes and periodically reload their buffers.
    try:
        runtime_redis().incr(revision_key(symbol))
    except RedisError:
        logger.exception("Could not publish history revision symbol=%s", symbol)


def completed_request(request: HistoryRequest) -> HistoryRequest:
    """Bound stored history by elapsed time and the contract's actual expiry date."""
    end = min(request.end, django_timezone.now())
    start, zone = request.start, request.calendar.zone
    expiry = request.instrument.expiry_date
    if expiry is not None:
        end = min(end, datetime.combine(expiry + timedelta(days=1), time.min, zone))
    if request.timeframe == "1m":
        end = end.replace(second=0, microsecond=0)
    else:
        start, end = day_start(start, zone), day_start(end, zone)
    return replace(request, start=start.astimezone(timezone.utc), end=max(start, end).astimezone(timezone.utc))


def missing_history(request: HistoryRequest) -> list[tuple[datetime, datetime]]:
    """Acquisition coverage, independent of the number of returned candle rows."""
    now = django_timezone.now()
    rows = HistoryCoverage.objects.filter(
        instrument=request.instrument, provider=settings.MARKET_DATA_PROVIDER,
        timeframe=request.timeframe, end__gt=request.start, start__lt=request.end,
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).order_by("start")
    cursor, gaps = request.start, []
    for left, right in rows.values_list("start", "end"):
        if left > cursor:
            gaps.append((cursor, min(left, request.end)))
        cursor = max(cursor, right)
    if cursor < request.end:
        gaps.append((cursor, request.end))
    return gaps


def estimate_source_rows(request: HistoryRequest) -> int:
    """Bound uncached work and count actual rows for the portion already checked."""
    stored = Candle.objects.filter(symbol=request.instrument.sym_ticker, provider=settings.MARKET_DATA_PROVIDER,
        timeframe=request.timeframe, time__gte=request.start, time__lt=request.end, provider_confirmed=True)
    pending = missing_history(request)
    if len(pending) == 1 and pending[0] == (request.start, request.end):
        return _estimated_slots(request, request.start, request.end)
    for left, right in pending:
        stored = stored.exclude(time__gte=left, time__lt=right)
    return stored.count() + sum(_estimated_slots(request, left, right) for left, right in pending)


def _estimated_slots(request: HistoryRequest, left: datetime, right: datetime) -> int:
    if request.timeframe == "1D":
        return ((right - timedelta(microseconds=1)).astimezone(request.calendar.zone).date()
                - left.astimezone(request.calendar.zone).date()).days + 1
    # Safeguard only. Unknown time may contain observations on any local date.
    return int(((right - left).total_seconds() + 59) // 60)


def _prepare_rows(request: HistoryRequest, candles: list[dict]) -> tuple[list[dict], set[int]]:
    unique, rejected = {}, set()
    for candle in candles:
        stamp = candle.get('time')
        if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
            raise ProviderError(f'Historical candle has no usable timestamp for {request.instrument.sym_ticker}.')
        if not request.start <= stamp < request.end:
            continue
        try:
            valid = valid_candle(candle)
        except (KeyError, TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            rejected.add(int(stamp.timestamp()))
            continue
        if request.timeframe != '1D' and (stamp.second or stamp.microsecond):
            rejected.add(int(stamp.timestamp()))
            continue
        try:
            prices = {key: Decimal(str(candle[key])).quantize(Decimal("0.000001")) for key in OHLCV[:4]}
            volume = int(candle["volume"])
            if any(price <= 0 or price >= 10**12 for price in prices.values()) or volume >= 2**63:
                raise ValueError("Candle value exceeds storage bounds.")
        except (InvalidOperation, TypeError, ValueError, OverflowError):
            rejected.add(int(stamp.timestamp()))
            continue
        normalized = {"time": stamp.astimezone(timezone.utc), **prices, "volume": volume}
        if stamp in unique and unique[stamp] != normalized:
            rejected.add(int(stamp.timestamp()))
        unique[stamp] = normalized
    # A contradictory duplicate at the same timestamp is excluded as a whole.
    rows = [unique[stamp] for stamp in sorted(unique) if int(stamp.timestamp()) not in rejected]
    if rejected:
        logger.warning('Excluded %s invalid provider candles symbol=%s source=%s',
            len(rejected), request.instrument.sym_ticker, request.timeframe)
    return rows, rejected


@transaction.atomic
def _save_history(request: HistoryRequest, candles: list[dict], rejected: set[int]) -> int:
    """Publish a successful range only with its data; unchanged rows keep their revision."""
    Instrument.objects.select_for_update().only("pk").get(pk=request.instrument.pk)
    source = dict(symbol=request.instrument.sym_ticker, provider=settings.MARKET_DATA_PROVIDER,
                  timeframe=request.timeframe)
    observed = [row["time"] for row in candles]
    left, right = request.start, request.end
    if request.timeframe == "1D":
        zone = request.calendar.zone
        left = day_start(left, zone)
        right = day_start(right - timedelta(microseconds=1), zone) + timedelta(days=1)
    existing = {
        row[0]: row[1:] for row in Candle.objects.filter(
            **source, time__gte=left, time__lt=right,
        ).values_list("time", *OHLCV, "provider_confirmed")
    }
    if request.timeframe == "1D":
        # Older daily rows were keyed by the configured session open. Update
        # that day's stored row instead of inserting a second OHLCV record.
        zone = request.calendar.zone
        daily_keys = {stamp.astimezone(zone).date(): stamp for stamp in sorted(existing)}
        day_rows = {row["time"].astimezone(zone).date(): row for row in candles}
        candles = [dict(row, time=daily_keys.get(day, row["time"])) for day, row in day_rows.items()]
    changed = [
        Candle(instrument=request.instrument, **source, provider_confirmed=True, **row)
        for row in candles if existing.get(row["time"]) != (*[row[key] for key in OHLCV], True)
    ]
    invalidated = Candle.objects.filter(**source,
        time__in=[datetime.fromtimestamp(stamp, timezone.utc) for stamp in rejected],
        provider_confirmed=True).update(provider_confirmed=False) if rejected else 0
    if changed:
        Candle.objects.bulk_create(
            changed, update_conflicts=True, unique_fields=["symbol", "provider", "timeframe", "time"],
            update_fields=[*OHLCV, "instrument", "provider_confirmed", "updated_at"], batch_size=2000,
        )
    if changed or invalidated:
        transaction.on_commit(lambda: publish_revision(request.instrument.sym_ticker))

    now = django_timezone.now()
    coverage = HistoryCoverage.objects.filter(
        instrument=request.instrument, provider=settings.MARKET_DATA_PROVIDER, timeframe=request.timeframe,
    )
    coverage.filter(expires_at__lte=now).delete()
    # Today's evolving history expires. Positive coverage recorded for earlier
    # dates can be reused after the chart checks the completed session.
    # Empty responses are temporary negative cache entries, even for old dates.
    cutoff = day_start(now, request.calendar.zone)
    for start, end, recent in (
        (request.start, min(request.end, cutoff), False),
        (max(request.start, cutoff), request.end, True),
    ):
        if start >= end:
            continue
        has_data = any(start <= stamp < end for stamp in observed)
        expires = now + (RECHECK_DELAY if recent else EMPTY_RECHECK_DELAY) if recent or not has_data else None
        overlaps = coverage.filter(start__lte=end, end__gte=start, has_data=has_data, expires_at__isnull=expires is None)
        for left, right, previous_expiry in overlaps.values_list("start", "end", "expires_at"):
            start, end = min(start, left), max(end, right)
            if expires is not None and previous_expiry is not None:
                expires = min(expires, previous_expiry)
        overlaps.delete()
        HistoryCoverage.objects.create(
            instrument=request.instrument, provider=settings.MARKET_DATA_PROVIDER,
            timeframe=request.timeframe, start=start, end=end, expires_at=expires, has_data=has_data,
        )
    return len(changed) + invalidated


def ensure_history(request: HistoryRequest, *, refresh: bool = False, max_requests: int = 0,
                   on_progress: Callable[[float, str], None] | None = None) -> HistoryResult:
    """Acquire missing source windows. A chart may bound the work to one request."""
    from .providers import provider

    request = completed_request(request)
    result = HistoryResult()
    if request.end <= request.start:
        return result
    pending = [(request.start, request.end)] if refresh else missing_history(request)
    if not pending:
        return result
    # Progress describes the remaining acquisition range, not simulated returns.
    total_seconds = sum((right - left).total_seconds() for left, right in pending)
    adapter, client = provider(), runtime_redis()
    lock_key = f"quantnest:history-lock:{settings.MARKET_DATA_PROVIDER}:{request.instrument.pk}:{request.timeframe}"
    try:
        while pending and (not max_requests or result.requests < max_requests):
            left, right = pending[-1]
            chunk_start = max(left, right - timedelta(days=adapter.history_window_days[request.timeframe]))
            if request.timeframe == "1D":
                midnight = day_start(chunk_start, request.calendar.zone)
                if midnight < chunk_start:
                    chunk_start = max(left, min(midnight + timedelta(days=1), right))
                    if chunk_start == right:
                        chunk_start = left
            chunk = replace(request, start=chunk_start, end=right)
            if on_progress:
                remaining = sum((end - start).total_seconds() for start, end in pending)
                on_progress(1 - remaining / total_seconds,
                    f'Fetching {request.timeframe} history for {request.instrument.sym_ticker}: '
                    f'{chunk.start.astimezone(request.calendar.zone):%d %b %Y} to '
                    f'{(chunk.end - timedelta(microseconds=1)).astimezone(request.calendar.zone):%d %b %Y}...')
            # Release after each bounded window. Overlapping callers recheck
            # coverage inside the same per-instrument/source lock.
            with client.lock(lock_key, timeout=180, blocking_timeout=3):
                gaps = [(chunk.start, chunk.end)] if refresh else missing_history(chunk)
                if gaps:
                    left_gap, right_gap = gaps[-1]
                    chunk = replace(chunk, start=left_gap, end=right_gap)
                    result.requests += 1
                    candles = adapter.history(chunk)
                    prepared, rejected = _prepare_rows(chunk, candles)
                    try:
                        result.changed += _save_history(chunk, prepared, rejected)
                    except OperationalError as exc:
                        if not str(exc).startswith("tuple decompression limit exceeded by operation"):
                            raise
                        raise ProviderError("History could not be saved within the database write limit.") from exc
                    result.fetched += len(prepared)
            if refresh:
                pending.pop()
                if left < chunk_start:
                    pending.append((left, chunk_start))
            else:
                next_pending = missing_history(request)
                if next_pending == pending:
                    raise ProviderError("History preparation did not advance; retry shortly.")
                pending = next_pending
    except (ProviderError, LockError, RedisError) as exc:
        result.error = str(exc) if isinstance(exc, ProviderError) else "History preparation is busy or unavailable; retry shortly."
        result.retryable = exc.retryable if isinstance(exc, ProviderError) else True
        logger.warning("History preparation failed symbol=%s source=%s: %s",
                       request.instrument.sym_ticker, request.timeframe, result.error)
    result.missing = pending if refresh else missing_history(request)
    if on_progress and result.complete:
        on_progress(1, f'History ready for {request.instrument.sym_ticker} ({request.timeframe}).')
    return result


