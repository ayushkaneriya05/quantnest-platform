"""Instrument preparation for brokers that use their own order symbol catalog."""
from abc import abstractmethod
from zoneinfo import ZoneInfo

from common.enums import FyersSegment
from django.core.cache import cache
from django.utils import timezone
from instruments.models import Instrument

from .base import BaseBrokerAdapter

IST = ZoneInfo("Asia/Kolkata")
CATALOG_TTL = 86400


class DailyOrderCatalog:
    """Process-local instrument lookups backed by a dated shared snapshot."""

    def __init__(self, namespace, *, index_symbols=False):
        self.namespace = namespace
        self.index_symbols = index_symbols
        self.local = {}

    @staticmethod
    def today():
        return timezone.localdate(timezone=IST)

    def key(self, day, segment):
        return f"{self.namespace}:{day}:{segment}"

    def cached(self, day, segment):
        entry = self.local.get(segment)
        return entry[1] if entry and entry[0] == day else None

    def load(self, day, segment):
        entry = self.cached(day, segment)
        if entry is not None:
            return entry
        rows = cache.get(self.key(day, segment))
        return self.remember(day, segment, rows) if rows is not None else None

    def remember(self, day, segment, rows):
        symbols = {}
        if self.index_symbols:
            for token, scrip in rows.items():
                if scrip is not None:
                    symbols[scrip.symbol] = None if scrip.symbol in symbols else token
        entry = rows, symbols
        self.local[segment] = day, entry
        return entry

    def publish(self, day, catalogs):
        cache.set_many({self.key(day, segment): rows for segment, rows in catalogs.items() if rows}, CATALOG_TTL)


class CatalogBrokerAdapter(BaseBrokerAdapter):
    requires_order_catalog = True

    @staticmethod
    @abstractmethod
    def catalog_segment(exchange, segment, /) -> str:
        ...

    @abstractmethod
    def warm_catalog(self, segments, session):
        ...

    @abstractmethod
    def resolve_order_instrument(self, instrument, session) -> tuple[str, object]:
        ...

    def validate_strategy_markets(self, markets):
        for market in markets:
            self.catalog_segment(*market)

    def warm_order_routes(self, markets, session):
        segments = {self.catalog_segment(*market) for market in markets}
        if segments:
            self.warm_catalog(segments, session)

    def prepare_strategy(self, snapshot, session):
        watches = snapshot["watchlist_instruments"]
        instrument_ids = {watch["instrument_id"] for watch in watches}
        instruments = Instrument.objects.in_bulk(instrument_ids)
        if len(instruments) != len(instrument_ids):
            raise ValueError("A selected instrument is no longer available.")
        routes = [(instruments[watch["instrument_id"]], "contract_selection" in watch) for watch in watches]
        self.warm_order_routes(
            {(instrument.exchange, FyersSegment.EQUITY_DERIVATIVES if automatic else instrument.segment)
             for instrument, automatic in routes}, session,
        )
        for instrument, automatic in routes:
            if not automatic:
                self.resolve_order_instrument(instrument, session)
