"""Current exchange sessions and the timezone used to group market history."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from common.enums import FyersSegment

from .contracts import interval_minutes


def day_start(instant: datetime, zone) -> datetime:
    return datetime.combine(instant.astimezone(zone).date(), time.min, zone)


@dataclass(frozen=True, slots=True)
class ObservedSessions:
    """Historical bars share a session by local date. No trading hours are inferred."""

    zone: ZoneInfo

    def session_day(self, instant):
        return instant.astimezone(self.zone).date()


@dataclass(frozen=True, slots=True)
class HolidayRecord:
    is_partial: bool
    partial_open: time | None = None
    partial_close: time | None = None


class MarketSessionCalendar:
    def __init__(self, exchange, timezone_name, market_open, market_close, *,
                 segment: int = FyersSegment.CAPITAL_MARKET, config_id=None,
                 trading_weekdays=(0, 1, 2, 3, 4), session_breaks=()):
        self.exchange, self.segment, self.config_id = exchange, segment, config_id
        self.timezone_name, self.zone = timezone_name, ZoneInfo(timezone_name)
        self.market_open, self.market_close = market_open, market_close
        self.trading_weekdays = frozenset(trading_weekdays)
        self.session_breaks = tuple((time.fromisoformat(left), time.fromisoformat(right))
                                    for left, right in session_breaks)
        self._holidays, self._periods, self._loaded_holiday_ranges = {}, {}, []
        self._bounds_cache = {}
        self._period_epochs = {}

    @property
    def signature(self):
        return (self.timezone_name, self.market_open, self.market_close, tuple(sorted(self.trading_weekdays)),
                self.session_breaks, tuple((day, row.is_partial, row.partial_open, row.partial_close)
                                          for day, row in sorted(self._holidays.items())))

    @classmethod
    def for_instrument(cls, instrument):
        return cls.for_exchange(instrument.exchange, instrument.segment)

    @classmethod
    def for_exchange(cls, exchange, segment: int = FyersSegment.CAPITAL_MARKET):
        from common.models import ExchangeConfig
        config = ExchangeConfig.objects.filter(exchange=exchange, segment=segment, is_active=True).first()
        if config is None:
            raise ValueError(f"Configure an active calendar for {exchange} segment {segment}.")
        return cls.from_config(config)

    @classmethod
    def from_config(cls, config, holidays=()):
        calendar = cls(config.exchange, config.timezone, config.market_open, config.market_close,
                   segment=config.segment, config_id=config.pk, trading_weekdays=config.trading_weekdays,
                   session_breaks=config.session_breaks)
        calendar._holidays.update({
            row.date: HolidayRecord(bool(row.is_partial), row.partial_open, row.partial_close)
            for row in holidays
        })
        return calendar

    @classmethod
    def for_symbol(cls, symbol):
        from instruments.models import Instrument
        return cls.for_instrument(Instrument.objects.get(sym_ticker=symbol))

    def load_holidays(self, start_date, end_date):
        from common.models import MarketHoliday
        if any(start <= start_date and end_date <= end for start, end in self._loaded_holiday_ranges):
            return self._holidays
        rows = MarketHoliday.objects.filter(exchange_id=self.config_id, date__gte=start_date, date__lte=end_date).only(
            "date", "is_partial", "partial_open", "partial_close"
        )
        self._holidays.update({
            row.date: HolidayRecord(bool(row.is_partial), row.partial_open, row.partial_close)
            for row in rows
        })
        self._loaded_holiday_ranges.append((start_date, end_date))
        self._periods.clear()
        self._bounds_cache.clear()
        self._period_epochs.clear()
        return self._holidays

    def is_trading_day(self, day):
        holiday = self._holidays.get(day)
        return holiday.is_partial if holiday is not None else day.weekday() in self.trading_weekdays

    def session_open(self, day):
        holiday = self._holidays.get(day)
        opening = holiday.partial_open if holiday and holiday.is_partial and holiday.partial_open else self.market_open
        return datetime.combine(day, opening, self.zone)

    def session_close(self, day):
        holiday = self._holidays.get(day)
        clock = holiday.partial_close if holiday and holiday.is_partial and holiday.partial_close else self.market_close
        closing = datetime.combine(day, clock, self.zone)
        return closing + timedelta(days=1) if closing <= self.session_open(day) else closing

    def trading_periods(self, day):
        """Continuous trading periods; intraday buckets restart after each break."""
        if day not in self._periods:
            periods = []
            if self.is_trading_day(day):
                opening, closing = self.session_open(day), self.session_close(day)
                cursor = opening
                regular_open = datetime.combine(day, self.market_open, self.zone)
                for start, end in self.session_breaks:
                    left, right = datetime.combine(day, start, self.zone), datetime.combine(day, end, self.zone)
                    if left < regular_open:
                        left += timedelta(days=1)
                    if right <= left:
                        right += timedelta(days=1)
                    left, right = max(opening, left), min(closing, right)
                    if left >= right:
                        continue
                    if cursor < left:
                        periods.append((cursor, left))
                    cursor = max(cursor, right)
                if cursor < closing:
                    periods.append((cursor, closing))
            self._periods[day] = tuple(periods)
            self._period_epochs[day] = tuple((start.timestamp(), end.timestamp()) for start, end in periods)
        return self._periods[day]

    def _period_epoch_bounds(self, day):
        if day not in self._period_epochs:
            self.trading_periods(day)
        return self._period_epochs[day]

    @property
    def session_minutes(self):
        # Coarse sizing only; actual windows use dated session periods.
        opening = datetime.combine(date.min, self.market_open)
        closing = datetime.combine(date.min, self.market_close)
        minutes = int((closing - opening).total_seconds() // 60)
        return minutes if minutes > 0 else minutes + 1440

    def session_bounds(self, instant):
        local = instant.astimezone(self.zone)
        day = local.date()
        cached = self._bounds_cache.get(day)
        if cached is None:
            prev_close = self.session_close(day - timedelta(days=1))
            curr_bounds = (self.session_open(day), self.session_close(day))
            prev_bounds = (self.session_open(day - timedelta(days=1)), prev_close) if prev_close.date() == day else None
            cached = (prev_close if prev_bounds is not None else None, prev_bounds, curr_bounds)
            self._bounds_cache[day] = cached
        prev_close, prev_bounds, curr_bounds = cached
        if prev_bounds is not None and prev_close is not None and local < prev_close:
            return prev_bounds
        return curr_bounds

    def session_day(self, instant):
        return self.session_bounds(instant)[0].date()

    def is_open(self, instant):
        ts = instant.timestamp()
        day = self.session_bounds(instant)[0].date()
        for left_ts, right_ts in self._period_epoch_bounds(day):
            if left_ts <= ts < right_ts:
                return True
        return False

    def require_open(self, instant):
        day = instant.astimezone(self.zone).date()
        self.load_holidays(day - timedelta(days=1), day + timedelta(days=1))
        if not self.is_open(instant):
            raise ValueError(f"{self.exchange} {self.segment} is closed. Orders are accepted during its configured trading session.")

    def bucket_start(self, instant, timeframe):
        day = self.session_bounds(instant)[0].date()
        if timeframe == "1W":
            return datetime.combine(day - timedelta(days=day.weekday()), time.min, self.zone)
        if timeframe == "1M":
            return datetime.combine(day.replace(day=1), time.min, self.zone)
        if timeframe == "1D":
            return self.session_open(day)
        opening = next((left for left, right in self.trading_periods(day) if left <= instant < right),
                       self.session_open(day))
        minutes = interval_minutes(timeframe)
        if minutes is None:
            raise ValueError(f'Unsupported candle timeframe: {timeframe}')
        step = minutes * 60
        stamp = opening.timestamp() + ((instant.timestamp() - opening.timestamp()) // step) * step
        return datetime.fromtimestamp(stamp, self.zone)

    def candle_close(self, timestamp, timeframe):
        local = timestamp.astimezone(self.zone)
        minutes = interval_minutes(timeframe)
        if minutes is not None:
            day = self.session_bounds(local)[0].date()
            closing = next((right for left, right in self.trading_periods(day) if left <= local < right),
                           self.session_close(day))
            return min(datetime.fromtimestamp(local.timestamp() + minutes * 60, self.zone), closing)
        if timeframe == "1D":
            return self.session_close(local.date())
        first = local.date()
        end = (first - timedelta(days=first.weekday()) + timedelta(days=7) if timeframe == "1W" else
               (first.replace(day=28) + timedelta(days=4)).replace(day=1))
        day = end - timedelta(days=1)
        while day >= first and not self.is_trading_day(day):
            day -= timedelta(days=1)
        return self.session_close(day) if day >= first else timestamp

    def completed_horizon(self, timeframe, as_of):
        """Pure lookup against an already loaded calendar; safe in calculations."""
        day = self.session_bounds(as_of)[0].date()
        minutes = interval_minutes(timeframe)
        for _ in range(370):
            if self.is_trading_day(day):
                if minutes is not None:
                    for left, right in reversed(self.trading_periods(day)):
                        if right <= as_of:
                            return right.timestamp()
                        if left < as_of:
                            step = minutes * 60
                            return left.timestamp() + ((as_of.timestamp() - left.timestamp()) // step) * step
                else:
                    start = self.bucket_start(self.session_open(day), timeframe)
                    closing = self.candle_close(start, timeframe)
                    if closing <= as_of:
                        return closing.timestamp()
            day -= timedelta(days=1)
        raise ValueError("No completed session exists in the loaded calendar.")

    MAX_WARMUP_CALENDAR_DAYS = 365 * 15  # 15-year safety ceiling against pathological lookbacks / OverflowError

    def warmup_start(self, before, count, *, source="1m", include_weekly=False):
        """Count dated source slots, independently for minute and daily history.

        Preloads holidays in a single bounded range query and enforces a maximum
        15-year horizon so extreme lookback parameters cannot DoS PostgreSQL or
        overflow datetime.date.
        """
        start_day = self.session_bounds(before)[0].date() - timedelta(days=1)
        remaining = max(0, int(count))
        if remaining == 0:
            day = start_day
        else:
            # Conservative estimate of calendar days needed (~1.6x trading days for 1D, ~6 days/2000m for 1m)
            est_days = int(remaining * 1.65) + 30 if source == "1D" else int((remaining / 300.0) * 1.65) + 30
            horizon_days = min(max(est_days, 60), self.MAX_WARMUP_CALENDAR_DAYS)
            min_allowed_day = max(date(1970, 1, 1), start_day - timedelta(days=self.MAX_WARMUP_CALENDAR_DAYS))
            preload_start = max(min_allowed_day, start_day - timedelta(days=horizon_days))
            self.load_holidays(preload_start, start_day)
            day = start_day
            loaded_start = preload_start
            while remaining > 0 and day > min_allowed_day:
                if day < loaded_start:
                    next_start = max(min_allowed_day, day - timedelta(days=365))
                    self.load_holidays(next_start, day)
                    loaded_start = next_start
                if self.is_trading_day(day):
                    remaining -= (1 if source == "1D" else sum(
                        int((right.timestamp() - left.timestamp()) // 60) for left, right in self.trading_periods(day)))
                    if remaining <= 0:
                        break
                day -= timedelta(days=1)
        if include_weekly:
            day = max(date(1970, 1, 1), day - timedelta(days=day.weekday()))
        return datetime.combine(day, time.min, self.zone)

    @staticmethod
    def _date_range(start_date, end_date):
        while start_date <= end_date:
            yield start_date
            start_date += timedelta(days=1)
