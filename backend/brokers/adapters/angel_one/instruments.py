"""Angel One routing data. Network and shared-cache reads run during preparation."""
import json
from decimal import Decimal, InvalidOperation
from threading import Lock
from time import monotonic
from typing import NamedTuple

import requests
from common.enums import FyersSegment, InstrumentType

from ...catalog import DailyOrderCatalog
from ...transport import http

MASTER_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"
SEGMENTS = {
    ("NSE", FyersSegment.CAPITAL_MARKET): "NSE",
    ("BSE", FyersSegment.CAPITAL_MARKET): "BSE",
    ("NSE", FyersSegment.EQUITY_DERIVATIVES): "NFO",
    ("BSE", FyersSegment.EQUITY_DERIVATIVES): "BFO",
    ("MCX", FyersSegment.COMMODITY_DERIVATIVES): "MCX",
}
MARKETS = {segment: market for market, segment in SEGMENTS.items()}
_catalog = DailyOrderCatalog("angel-order-master:v2")
_lock = Lock()


class Scrip(NamedTuple):
    symbol: str
    root: str
    lot_size: int
    expiry: str
    strike: Decimal | None


def order_segment(exchange, market):
    segment = SEGMENTS.get((exchange, market))
    if not segment:
        raise ValueError("Angel One routing is unavailable for this exchange segment.")
    return segment


def parse_master(rows):
    segments = {segment: {} for segment in MARKETS}
    for row in rows:
        segment = row.get("exch_seg")
        if segment not in segments or row.get("instrumenttype") == "AMXIDX":
            continue
        try:
            token, lot = int(row["token"]), int(row["lotsize"])
            symbol, root = row["symbol"].strip().upper(), row["name"].strip().upper()
            strike = Decimal(row["strike"]) / 100 if row.get("instrumenttype", "").startswith("OPT") else None
            if token <= 0 or lot <= 0 or not symbol or not root or (strike is not None and not strike.is_finite()):
                continue
            scrip = Scrip(symbol, root, lot, row.get("expiry") or "", strike)
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
        entries = segments[segment]
        if token in entries and entries[token] != scrip:
            entries[token] = None
        else:
            entries[token] = scrip
    return segments


def _download():
    deadline = monotonic() + 45
    try:
        with http.get(MASTER_URL, timeout=(3, 15), stream=True, allow_redirects=False) as reply:
            if reply.status_code != 200:
                raise ValueError("Angel One instrument master is temporarily unavailable.")
            data = bytearray()
            for chunk in reply.iter_content(128 * 1024):
                data.extend(chunk)
                if len(data) > 100 * 1024 * 1024 or monotonic() > deadline:
                    raise ValueError("Angel One instrument master exceeded the download size or time limit.")
            rows = json.loads(data)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Angel One returned an invalid instrument master.")
        return parse_master(rows)
    except (requests.RequestException, UnicodeError, json.JSONDecodeError):
        raise ValueError("Angel One instrument master is temporarily unavailable.") from None


def warm_catalog(segments):
    day = _catalog.today()
    with _lock:
        missing = [segment for segment in segments if _catalog.load(day, segment) is None]
        if not missing:
            return
        catalogs = _download()
        _catalog.publish(day, catalogs)
        for segment in missing:
            rows = catalogs.get(segment)
            if not rows:
                raise ValueError(f"Angel One has no instruments for {segment} in today's master.")
            _catalog.remember(day, segment, rows)


def lookup_scrip(segment, token):
    entry = _catalog.cached(_catalog.today(), segment)
    return entry[0].get(token) if entry else None


def order_scrip(instrument):
    segment = order_segment(instrument.exchange, instrument.segment)
    rows, _ = _catalog.load(_catalog.today(), segment) or ({}, {})
    scrip = rows.get(instrument.exchange_token)
    canonical = instrument.sym_ticker.split(":", 1)[-1].upper()
    if scrip and instrument.expiry_date:
        match = (canonical.startswith(scrip.root)
                 and scrip.expiry == instrument.expiry_date.strftime("%d%b%Y").upper()
                 and ((scrip.strike is None and instrument.instrument_type == InstrumentType.FUTURE)
                      or (scrip.strike is not None and instrument.instrument_type == InstrumentType.OPTION
                          and instrument.option_type in {"CE", "PE"}
                          and instrument.strike_price == scrip.strike and scrip.symbol.endswith(instrument.option_type))))
    else:
        # FYERS includes the BSE series group in its ticker. Angel uses the security ID.
        native_cash = canonical.rpartition("-")[0] if segment == "BSE" and "-" in canonical else canonical
        match = bool(scrip and not scrip.expiry and (canonical == scrip.symbol or native_cash == scrip.symbol))
    if not match or scrip is None:
        raise ValueError(f"{instrument.sym_ticker} has no verified Angel One instrument mapping for today.")
    if instrument.lot_size <= 0 or (segment != "MCX" and scrip.lot_size != instrument.lot_size):
        raise ValueError(f"{instrument.sym_ticker} has incompatible lot sizes in QuantNest and Angel One.")
    return segment, scrip
