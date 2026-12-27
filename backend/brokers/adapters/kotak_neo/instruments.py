"""Resolve Kotak's trading symbols by exchange segment and exchange token."""
import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
from threading import Lock
from typing import NamedTuple
from urllib.parse import urlsplit

from common.enums import FyersSegment
from django.core.cache import cache

from ...catalog import IST, DailyOrderCatalog

SEGMENTS = {
    ("NSE", FyersSegment.CAPITAL_MARKET): "nse_cm",
    ("BSE", FyersSegment.CAPITAL_MARKET): "bse_cm",
    ("NSE", FyersSegment.EQUITY_DERIVATIVES): "nse_fo",
    ("BSE", FyersSegment.EQUITY_DERIVATIVES): "bse_fo",
    ("NSE", FyersSegment.CURRENCY_DERIVATIVES): "cde_fo",
    ("NSE", FyersSegment.COMMODITY_DERIVATIVES): "nse_com",
    ("MCX", FyersSegment.COMMODITY_DERIVATIVES): "mcx_fo",
}
EXCHANGES = {value: key for key, value in SEGMENTS.items()}
_catalog = DailyOrderCatalog("kotak-neo:scrips:v4", index_symbols=True)
_LOCKS = {segment: Lock() for segment in EXCHANGES}
_MIN_REFRESH_GAP = 60


class Scrip(NamedTuple):
    symbol: str
    lot_size: int
    expiry: str
    isin: str
    unit_multiplier: Decimal = Decimal(1)


def vendor_url(value, *, schemes=("https",)):
    """Kotak returns data-center specific URLs after authenticating the session."""
    if not isinstance(value, str):
        raise ValueError("Kotak Neo returned an invalid service address.")
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if (url.scheme in schemes and host.endswith(".kotaksecurities.com")
                and not url.username and not url.password and url.port in (None, 443)
                and not url.fragment and not url.query and "\\" not in value
                and not any(char.isspace() for char in value)):
            return url
    except (TypeError, ValueError):
        pass
    raise ValueError("Kotak Neo returned an invalid service address.")


def order_segment(exchange, market):
    segment = SEGMENTS.get((exchange, market))
    if segment is None or segment == "cde_fo":
        raise ValueError("Kotak Neo does not support order placement in the selected exchange segment.")
    return segment


def _epoch(value):
    try:
        number = Decimal((value or "").strip())
        return int(number) if number.is_finite() and 0 < number < 4102444800 and number == number.to_integral_value() else 0
    except InvalidOperation:
        return 0


def _expiry(row, segment):
    exchange_expiry = _epoch(row.get("lExpiryDate"))
    sdk_expiry = _epoch(row.get("pExpiryDate"))
    if segment == "mcx_fo":
        # MCX CSV dates encode the calendar day in UTC, often at 23:59:59.
        readable = (row.get("readableExpiryDate") or "").strip()
        if readable:
            try:
                return datetime.strptime(readable, "%d-%b-%Y").date().isoformat()
            except ValueError:
                pass
        epoch = exchange_expiry or sdk_expiry
        return datetime.fromtimestamp(epoch, UTC).date().isoformat() if epoch else ""
    if segment == "nse_com" and sdk_expiry:
        epoch = sdk_expiry + 315511200  # SDK v3.0.13 NSE Commodity convention.
    elif exchange_expiry:
        epoch = exchange_expiry + (315511200 if segment in {"nse_fo", "cde_fo"} else 0)
    else:
        epoch = sdk_expiry
    if not epoch:
        return ""
    return datetime.fromtimestamp(epoch, IST).date().isoformat()


def _unit_multiplier(row):
    try:
        multiplier = Decimal(row.get("dGenNum") or 1) * Decimal(row.get("dPriceNum") or 1) / (
            Decimal(row.get("dGenDen") or 1) * Decimal(row.get("dPriceDen") or 1)
        )
    except ArithmeticError:
        return Decimal(0)
    return multiplier if multiplier.is_finite() and multiplier > 0 else Decimal(0)


def quantity_terms(lot_size, multiplier, scrip):
    """Prove that one local lot and one broker lot have the same value at a given price."""
    if lot_size < 1 or lot_size * multiplier != scrip.lot_size * scrip.unit_multiplier:
        raise ValueError("Kotak Neo contract quantities could not be verified against QuantNest's contract terms.")
    return lot_size, scrip.lot_size


def parse_scrips(lines, segment):
    by_token = {}
    duplicates = set()
    reader = csv.DictReader(lines, skipinitialspace=True)
    reader.fieldnames = [name.lstrip("\ufeff").strip() for name in reader.fieldnames or []]
    if not {"pSymbol", "pTrdSymbol", "lLotSize"} <= set(reader.fieldnames):
        raise ValueError("Kotak Neo returned an unrecognized instrument master.")
    for row in reader:
        symbol = (row["pTrdSymbol"] or "").strip().upper()
        published_segment = (row.get("pExchSeg") or "").strip().lower()
        if published_segment and published_segment != segment:
            continue
        try:
            token, lot = int(row["pSymbol"] or 0), int(row["lLotSize"] or 0)
        except ValueError:
            continue
        if token < 1 or lot < 1 or not symbol:
            continue
        multiplier = _unit_multiplier(row) if segment == "mcx_fo" else Decimal(1)
        scrip = Scrip(symbol, lot, _expiry(row, segment), (row.get("pISIN") or "").strip(), multiplier)
        if token in by_token and scrip != by_token[token]:
            duplicates.add(token)
        by_token[token] = scrip
    for token in duplicates:
        by_token.pop(token)
    if not by_token:
        raise ValueError("Kotak Neo returned an empty instrument master.")
    return by_token


def warm_catalog(adapter, session, segments):
    day = _catalog.today()
    missing = [segment for segment in segments if _catalog.load(day, segment) is None]
    if missing:
        urls = adapter.scrip_paths(session)
        with ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
            list(pool.map(lambda segment: master(adapter, session, segment, urls=urls), missing))


def master(adapter, session, segment, *, required_token=None, urls=None):
    day = _catalog.today()
    entry = _catalog.load(day, segment)
    if entry is not None and (required_token is None or required_token in entry[0]):
        return entry
    with _LOCKS[segment]:
        entry = _catalog.cached(day, segment)
        if entry is not None and (required_token is None or required_token in entry[0]):
            return entry
        key = _catalog.key(day, segment)
        refresh_key = f"{key}:fetch"
        if entry is not None:
            rows = cache.get(key)
            if rows is not None and required_token in rows:
                return _catalog.remember(day, segment, rows)
            if not cache.add(refresh_key, True, _MIN_REFRESH_GAP):
                return entry
        rows = _download(adapter, session, segment, urls)
        if not rows:
            raise ValueError("Kotak Neo returned an empty instrument master.")
        _catalog.publish(day, {segment: rows})
        cache.set(refresh_key, True, _MIN_REFRESH_GAP)
        return _catalog.remember(day, segment, rows)


def _download(adapter, session, segment, urls):
    if urls is None:
        urls = adapter.scrip_paths(session)
    filenames = {f"{segment}.csv", f"{segment}-v1.csv"}
    for url in urls:
        try:
            parsed = vendor_url(url)
        except ValueError:
            continue
        if PurePosixPath(parsed.path).name in filenames:
            try:
                return parse_scrips(adapter.scrip_lines(url), segment)
            except csv.Error as exc:
                raise ValueError("Kotak Neo returned a malformed instrument master.") from exc
    raise ValueError("Kotak Neo has no instrument master for the selected exchange segment.")


def order_scrip(adapter, session, instrument):
    segment = order_segment(instrument.exchange, instrument.segment)
    if not instrument.exchange_token:
        raise ValueError(f"{instrument.sym_ticker} has no supported Kotak Neo exchange token.")
    rows, _ = master(adapter, session, segment, required_token=instrument.exchange_token)
    scrip = rows.get(instrument.exchange_token)
    if (not scrip or (instrument.expiry_date and scrip.expiry != instrument.expiry_date.isoformat())
            or (instrument.isin and scrip.isin and instrument.isin != scrip.isin)):
        raise ValueError(f"{instrument.sym_ticker} could not be matched to Kotak Neo's instrument master.")
    if segment == "mcx_fo":
        quantity_terms(instrument.lot_size, instrument.qty_multiplier, scrip)
    elif instrument.lot_size != scrip.lot_size:
        raise ValueError(f"{instrument.sym_ticker} has different lot sizes in QuantNest and Kotak Neo.")
    return segment, scrip


def cached_symbol(segment, token):
    """The websocket may use the display symbol. Validate native symbols when available."""
    entry = _catalog.cached(_catalog.today(), segment)
    scrip = entry[0].get(token) if entry else None
    return scrip.symbol if scrip else None
