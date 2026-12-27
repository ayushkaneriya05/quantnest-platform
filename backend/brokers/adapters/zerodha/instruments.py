"""Match QuantNest instruments to the current Kite Connect contract master."""
import csv
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import NamedTuple

from common.enums import FyersSegment, InstrumentType

from ...catalog import DailyOrderCatalog

SEGMENTS = {
    ("NSE", FyersSegment.CAPITAL_MARKET): "NSE",
    ("BSE", FyersSegment.CAPITAL_MARKET): "BSE",
    ("NSE", FyersSegment.EQUITY_DERIVATIVES): "NFO",
    ("BSE", FyersSegment.EQUITY_DERIVATIVES): "BFO",
    ("NSE", FyersSegment.CURRENCY_DERIVATIVES): "CDS",
    ("MCX", FyersSegment.COMMODITY_DERIVATIVES): "MCX",
}
MARKETS = {segment: market for market, segment in SEGMENTS.items()}
_catalog = DailyOrderCatalog("zerodha-instruments:v2", index_symbols=True)
_lock = Lock()


class KiteInstrument(NamedTuple):
    symbol: str
    root: str
    kite_token: int
    lot_size: int
    kind: str
    expiry: str
    strike: Decimal | None


def order_segment(exchange, segment):
    market = SEGMENTS.get((exchange, segment))
    if market is None:
        raise ValueError("Zerodha routing is unavailable for this exchange segment.")
    return market


def parse_master(lines):
    markets = {market: {} for market in MARKETS}
    reader = csv.DictReader(lines)
    required = {"exchange", "exchange_token", "instrument_token", "tradingsymbol", "name", "lot_size",
                "instrument_type", "expiry", "strike"}
    if not required.issubset(reader.fieldnames or []):
        raise ValueError("Zerodha returned an invalid instrument master.")
    for row in reader:
        market, kind = row["exchange"], row["instrument_type"]
        if market not in markets or kind not in {"EQ", "FUT", "CE", "PE"}:
            continue
        try:
            token, kite_token, lot = int(row["exchange_token"]), int(row["instrument_token"]), int(row["lot_size"])
            strike = Decimal(row["strike"]) if kind in {"CE", "PE"} else None
            if min(token, kite_token, lot) < 1 or not row["tradingsymbol"] or (strike is not None and not strike.is_finite()):
                continue
            entry = KiteInstrument(row["tradingsymbol"], row["name"], kite_token, lot, kind, row["expiry"], strike)
        except (TypeError, ValueError, InvalidOperation):
            continue
        entries = markets[market]
        if token in entries and entries[token] != entry:
            entries[token] = None
        else:
            entries[token] = entry
    return markets


def get_catalog(market, download=None):
    """Only preparation can fetch a fresh master. Dispatch can read the shared snapshot."""
    day = _catalog.today()
    entry = _catalog.load(day, market)
    if entry is None and download is not None:
        with _lock:
            entry = _catalog.load(day, market)
            if entry is None:
                catalogs = parse_master(download())
                _catalog.publish(day, catalogs)
                if catalogs[market]:
                    entry = _catalog.remember(day, market, catalogs[market])
    return entry or ({}, {})


def order_instrument(instrument):
    market = order_segment(instrument.exchange, instrument.segment)
    rows, _ = get_catalog(market)
    scrip = rows.get(instrument.exchange_token)
    canonical = instrument.sym_ticker.split(":", 1)[-1].upper()
    if not scrip:
        raise ValueError(f"{instrument.sym_ticker} is missing from today's Zerodha routing catalog.")
    if instrument.expiry_date:
        same_root = scrip.symbol == canonical or bool(scrip.root and canonical.startswith(scrip.root))
        matches = (same_root and instrument.expiry_date.isoformat() == scrip.expiry
                   and ((instrument.instrument_type == InstrumentType.FUTURE and scrip.kind == "FUT")
                        or (instrument.instrument_type == InstrumentType.OPTION and scrip.kind in {"CE", "PE"}
                            and instrument.option_type == scrip.kind and instrument.strike_price == scrip.strike)))
    else:
        # Kite omits the EQ suffix for NSE and the series group for BSE cash instruments.
        cash_symbol = canonical.rpartition("-")[0] if market == "BSE" and "-" in canonical else canonical.removesuffix("-EQ")
        matches = scrip.kind == "EQ" and scrip.symbol in {canonical, cash_symbol}
    if not matches or scrip.lot_size != instrument.lot_size:
        raise ValueError(f"{instrument.sym_ticker} does not match Zerodha's contract or lot size.")
    return market, scrip
