"""Kite Connect v3 authentication, trading and reconciliation."""
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from time import monotonic, perf_counter
from urllib.parse import urlencode

import requests
from common.enums import (
    BrokerName,
    InstrumentType,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
)
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from instruments.models import Instrument
from rest_framework import serializers

from ...catalog import IST, CatalogBrokerAdapter
from ...dto import BrokerCapabilities, BrokerPosition
from ...models import BrokerSession
from ...orders import (
    OrderRateLimit,
    OrderResponseUnavailable,
    as_decimal,
    as_integer,
    fill_state,
)
from ...transport import http
from .instruments import MARKETS, SEGMENTS, get_catalog, order_instrument, order_segment

ROOT = "https://api.kite.trade"
LOGIN = "https://kite.zerodha.com/connect/login"
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
ORDER_ID_RE = re.compile(r"[0-9]{1,32}")
ORDER_TYPES = {OrderType.MARKET: "MARKET", OrderType.LIMIT: "LIMIT", OrderType.STOP_MARKET: "SL-M", OrderType.STOP_LIMIT: "SL"}
PRODUCTS = {ProductType.CNC: "CNC", ProductType.INTRADAY: "MIS", ProductType.MARGIN: "NRML"}
LOCAL_PRODUCTS = {wire: local for local, wire in PRODUCTS.items()}
STATUSES = {"COMPLETE": OrderStatus.FILLED, "CANCELLED": OrderStatus.CANCELLED,
            "REJECTED": OrderStatus.REJECTED, "EXPIRED": OrderStatus.EXPIRED, "OPEN": OrderStatus.PLACED,
            "TRIGGER PENDING": OrderStatus.PLACED, "OPEN PENDING": OrderStatus.PLACED, "UPDATE": OrderStatus.PLACED}
DEFINITE_REJECTIONS = {"InputException", "OrderException", "MarginException", "HoldingException", "PermissionException"}


class ZerodhaConfigurationSerializer(serializers.Serializer):
    client_id = serializers.RegexField(r"\A[A-Za-z0-9_-]{1,120}\Z")
    api_secret = serializers.RegexField(r"\A[A-Za-z0-9_-]{1,512}\Z", required=False, allow_blank=True, write_only=True)


def _timestamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)).astimezone(UTC)


_order_rate = OrderRateLimit("Zerodha", ((1, 8, 10), (60, 380, 400)))


class ZerodhaAdapter(CatalogBrokerAdapter):
    broker_name = BrokerName.ZERODHA
    display_name = "Zerodha"
    configuration_serializer = ZerodhaConfigurationSerializer
    credential_input_label = "Kite Connect API secret"
    capabilities = BrokerCapabilities(
        supported_order_types=frozenset(ORDER_TYPES),
        auth_type="OAUTH_REDIRECT", callback_code_param="request_token",
    )

    @classmethod
    def connection_details(cls):
        return cls.redirect_connection_details(settings.BROKER_ZERODHA_REDIRECT_URI)

    def generate_auth_url(self, state):
        self.connection_details()
        if not TOKEN_RE.fullmatch(self.credential.client_id) or not self.credential.api_secret:
            raise ValueError("Save your Kite Connect API key and secret before connecting.")
        return f"{LOGIN}?" + urlencode({"v": 3, "api_key": self.credential.client_id,
                                        "redirect_params": urlencode({"state": state})})

    def exchange_auth_callback(self, params):
        if params.get("status") != "success" or params.get("action", "login") != "login":
            raise ValueError("Zerodha sign-in was cancelled or did not complete. Start Connect again.")
        return super().exchange_auth_callback(params)

    def _headers(self, session=None):
        headers = {"X-Kite-Version": "3"}
        if session is not None:
            headers["Authorization"] = f"token {self.credential.client_id}:{session.access_token}"
        return headers

    @sensitive_variables()
    def _request(self, method, path, *, session=None, data=None, write=False):
        started, status, audit = perf_counter(), 0, {}
        try:
            response = http.request(method, ROOT + path, headers=self._headers(session), data=data,
                                       timeout=(3, 8), allow_redirects=False)
            status = response.status_code
            if status >= 500 or 300 <= status < 400 or status == 429:
                raise requests.RequestException
            try:
                body = response.json()
            except ValueError:
                raise requests.RequestException from None
            if not isinstance(body, dict):
                raise requests.RequestException
            error_type = body.get("error_type")
            if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z]{1,40}", error_type):
                audit["error_type"] = error_type
            if session is not None and (status == 401 or error_type == "TokenException"):
                self.invalidate_session(session)
                raise ValueError("Zerodha session expired. Reconnect the broker account.")
            if body.get("status") == "success" and 200 <= status < 300:
                return body["data"]
            if write and error_type not in DEFINITE_REJECTIONS:
                raise requests.RequestException
            if write:
                raise ValueError(f"Zerodha declined the request ({error_type}). Check the broker account or order details.")
            raise ValueError("Zerodha did not accept the request. Check the app credentials and reconnect if needed.")
        except (requests.RequestException, KeyError):
            if write:
                raise OrderResponseUnavailable("Zerodha order response unavailable. Await reconciliation before retrying.") from None
            raise ValueError("Zerodha is temporarily unavailable or rate limited.") from None
        finally:
            self._log(f"zerodha{path.split('/regular/')[0]}", {}, audit, started_at=started, status_code=status or 503)

    @sensitive_variables()
    def exchange_auth_code(self, auth_code):
        if not TOKEN_RE.fullmatch(auth_code):
            raise ValueError("Zerodha returned an invalid request token. Start Connect again.")
        api_key = self.credential.client_id
        checksum = sha256(f"{api_key}{auth_code}{self.credential.api_secret}".encode()).hexdigest()
        data = self._request("POST", "/session/token", data={"api_key": api_key, "request_token": auth_code, "checksum": checksum})
        if not isinstance(data, dict) or data.get("api_key") != api_key:
            raise ValueError("Zerodha returned a session for a different API app.")
        token, account = data.get("access_token"), data.get("user_id")
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token) or not isinstance(account, str) or not account:
            raise ValueError("Zerodha returned an incomplete session.")
        now = timezone.localtime(timezone=IST)
        expiry = now.replace(hour=6, minute=0, second=0, microsecond=0)
        if expiry <= now:
            expiry += timedelta(days=1)
        return BrokerSession(credential=self.credential, access_token=token, token_expiry=expiry,
                             connection_state={"user_id": account})

    def get_profile(self, *, session=None):
        session = session or self.get_session()
        row = self._request("GET", "/user/profile", session=session)
        if not isinstance(row, dict) or not row.get("user_id") or row["user_id"] != session.connection_state.get("user_id"):
            raise ValueError("Zerodha returned a different account for this session.")
        return {"account_reference": row["user_id"], "name": row.get("user_name") or row["user_id"],
                "email": row.get("email") or "", "mobile": ""}

    def get_funds(self):
        data = self._request("GET", "/user/margins", session=self.get_session())
        try:
            # Equity also funds commodities on the single ledger. Summing both can double-count buying power.
            segment = next((value for key in ("equity", "commodity")
                            if (value := data.get(key)) and value.get("enabled") is True), None)
            if segment is None:
                raise ValueError("Zerodha returned no enabled account balances.")
            available, utilised = segment["available"], segment["utilised"]
            free, used = as_decimal(segment["net"]), max(as_decimal(utilised["debits"]), Decimal(0))
            return {
                "cash_balance": as_decimal(available["cash"]), "available_margin": free, "used_margin": used,
                "net_equity": free + used, "collateral": as_decimal(available.get("collateral") or 0),
                "realized_pnl": as_decimal(utilised.get("m2m_realised") or 0),
                "unrealized_pnl": as_decimal(utilised.get("m2m_unrealised") or 0),
                "withdrawable_balance": None, "raw_payload": {},
            }
        except (KeyError, TypeError, AttributeError):
            raise ValueError("Zerodha returned incomplete margin balances.") from None

    def _instrument_csv(self, session):
        deadline = monotonic() + 45
        try:
            with http.get(ROOT + "/instruments", headers=self._headers(session), timeout=(3, 12),
                             allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    raise ValueError("Zerodha's instrument master is unavailable. Check the Kite app session.")
                data = bytearray()
                for chunk in response.iter_content(128 * 1024):
                    data.extend(chunk)
                    if len(data) > 40 * 1024 * 1024 or monotonic() > deadline:
                        raise ValueError("Zerodha's instrument master exceeded the download limit.")
                return data.decode("utf-8-sig").splitlines()
        except (requests.RequestException, UnicodeError):
            raise ValueError("Zerodha's instrument master is temporarily unavailable.") from None

    catalog_segment = staticmethod(order_segment)

    def warm_catalog(self, segments, session):
        for segment in segments:
            rows, _ = get_catalog(segment, lambda: self._instrument_csv(session))
            if not rows:
                raise ValueError(f"Zerodha has no current instruments for {segment}.")

    def resolve_order_instrument(self, instrument, session):
        return order_instrument(instrument)

    def place_order(self, payload, session):
        self.validate_order(payload)
        instrument, order_type = payload["instrument"], payload["order_type"]
        tag = payload["order_tag"]
        if not re.fullmatch(r"QN[0-9]{1,18}", tag):
            raise ValueError("Zerodha requires a valid QuantNest order tag.")
        market, scrip = self.resolve_order_instrument(instrument, session)
        if order_type == OrderType.STOP_MARKET and (market in {"BSE", "BFO"} or instrument.instrument_type == InstrumentType.OPTION):
            raise ValueError("Use a stop-limit order for this Zerodha instrument.")
        product, validity = PRODUCTS.get(payload["product_type"]), payload.get("validity", "DAY")
        cash = market in {"NSE", "BSE"}
        if product is None or (product == "CNC" and not cash) or (product == "NRML" and cash):
            raise ValueError("Zerodha does not support this product for the selected exchange segment.")
        if validity not in {"DAY", "IOC"} or (market == "MCX" and validity == "IOC"):
            raise ValueError("This Zerodha order requires DAY validity.")
        quantity = as_integer(payload["quantity"])
        if quantity <= 0 or quantity % scrip.lot_size:
            raise ValueError("Zerodha requires a positive order quantity in whole lots.")
        wire = {"exchange": market, "tradingsymbol": scrip.symbol, "transaction_type": payload["side"],
                "quantity": quantity, "product": product, "order_type": ORDER_TYPES[order_type], "validity": validity, "tag": tag}
        for field, source in (("price", "limit_price"), ("trigger_price", "trigger_price")):
            if payload.get(source) is not None:
                value = as_decimal(payload[source])
                if value <= 0:
                    raise ValueError("Zerodha limit and trigger prices must be positive.")
                wire[field] = format(value, "f")
        if order_type in {OrderType.MARKET, OrderType.STOP_MARKET}:
            wire["market_protection"] = -1
        _order_rate.reserve(session.connection_state["user_id"], urgent=payload.get("reduce_only", False))
        data = self._request("POST", "/orders/regular", session=session, data=wire, write=True)
        order_id = str(data.get("order_id") or "") if isinstance(data, dict) else ""
        if ORDER_ID_RE.fullmatch(order_id):
            return {"broker_order_id": order_id, "status": OrderStatus.PLACED}
        return {"status": "UNKNOWN", "message": "Zerodha did not confirm order placement. Await reconciliation."}

    def cancel_order(self, broker_order_id, *, order_type=OrderType.MARKET):
        if not ORDER_ID_RE.fullmatch(broker_order_id):
            raise ValueError("Zerodha requires a valid broker order ID.")
        session = self.get_session()
        _order_rate.reserve(session.connection_state["user_id"], urgent=True)
        data = self._request("DELETE", f"/orders/regular/{broker_order_id}", session=session, write=True)
        accepted = isinstance(data, dict) and str(data.get("order_id") or "") == broker_order_id
        return {"broker_order_id": broker_order_id, "accepted": accepted,
                "message": "Cancellation acknowledged." if accepted else "Zerodha did not confirm cancellation."}

    def normalize_order(self, row):
        broker_id = str(row.get("order_id") or "")
        side = row.get("transaction_type")
        qty, filled = as_integer(row["quantity"]), as_integer(row.get("filled_quantity") or 0)
        average = as_decimal(row.get("average_price") or 0)
        if not ORDER_ID_RE.fullmatch(broker_id) or side not in {Side.BUY, Side.SELL}:
            raise ValueError("Zerodha returned an incomplete order report.")
        status, pending = fill_state(STATUSES.get(row.get("status") or "", OrderStatus.UNKNOWN), qty, filled, average)
        exchange = str(row.get("exchange") or "")
        native = str(row.get("tradingsymbol") or "")
        ordered = _timestamp(row.get("order_timestamp"))
        updated = _timestamp(row.get("exchange_update_timestamp")) or _timestamp(row.get("exchange_timestamp"))
        return {"broker_order_id": broker_id, "exchange_order_id": str(row.get("exchange_order_id") or ""),
                "order_tag": str(row.get("tag") or ""), "side": side, "symbol": f"{exchange}:{native}",
                "instrument_match": {"market": exchange, "native": native, "kite_token": as_integer(row.get("instrument_token") or 0)},
                "product_type": LOCAL_PRODUCTS.get(row.get("product") or "", row.get("product") or ""),
                "quantity": qty, "filled_quantity": filled, "pending_quantity": pending, "avg_fill_price": average,
                "status": status, "broker_ordered_at": ordered.isoformat() if ordered else None,
                "broker_updated_at": updated.isoformat() if updated else None,
                "rejection_reason": "Zerodha rejected the order. See the Kite order book for details."
                                    if status == OrderStatus.REJECTED else ""}

    def matches_order_instrument(self, instrument, observation, *, known_order):
        identity = observation["instrument_match"]
        market = SEGMENTS.get((instrument.exchange, instrument.segment))
        if not market or market != identity["market"]:
            return False
        try:
            _, scrip = order_instrument(instrument)
        except ValueError:
            # An already-linked order remains reconcilable after the instrument expires or the catalog rolls.
            native = instrument.sym_ticker.split(":", 1)[-1]
            return known_order and identity["native"] == native
        return identity["native"] == scrip.symbol and identity["kite_token"] in {0, scrip.kite_token}

    def get_orderbook(self):
        return self.normalize_orderbook(self._request("GET", "/orders", session=self.get_session()))

    def _portfolio_instruments(self, rows, session):
        keys = [(row["exchange"], row["tradingsymbol"]) for row in rows]
        tokens = defaultdict(set)
        catalog = {market: get_catalog(market, lambda: self._instrument_csv(session))
                   for market in {venue for venue, _ in keys if venue in MARKETS}}
        for market, symbol in keys:
            if market in catalog and (exchange_token := catalog[market][1].get(symbol)):
                tokens[market].add(exchange_token)
        instruments = {}
        if tokens:
            query = Q()
            for market, ids in tokens.items():
                exchange, segment = MARKETS[market]
                query |= Q(exchange=exchange, segment=segment, exchange_token__in=ids)
            for instrument in Instrument.objects.filter(query, is_active=True):
                market = SEGMENTS[instrument.exchange, instrument.segment]
                key = market, instrument.exchange_token
                instruments[key] = None if key in instruments else instrument
        for market, symbol in keys:
            _, symbols = catalog.get(market, ({}, {}))
            exchange_token = symbols.get(symbol)
            instrument = instruments.get((market, exchange_token))
            if instrument is not None:
                try:
                    order_instrument(instrument)
                except ValueError:
                    instrument = None
            yield instrument

    def position_drift_symbol(self, instrument, product_type):
        if product_type == ProductType.CNC and instrument.isin:
            return f"ISIN:{instrument.isin}"
        return instrument.sym_ticker

    def get_positions(self):
        session = self.get_session()
        data = self._request("GET", "/portfolio/positions", session=session)
        holdings = self._request("GET", "/portfolio/holdings", session=session)
        if not isinstance(data, dict) or not isinstance(data.get("net"), list) or not isinstance(holdings, list):
            raise ValueError("Zerodha returned invalid positions or holdings.")
        rows = data["net"]
        positions = []
        used_holdings = defaultdict(int)
        net_holdings = defaultdict(int)
        for holding in holdings:
            if holding.get("isin"):
                symbol = f"ISIN:{holding['isin']}"
                net_holdings[symbol] += as_integer(holding["quantity"]) + as_integer(holding.get("t1_quantity") or 0)
                used_holdings[symbol] += as_integer(holding.get("used_quantity") or 0)
        intraday_delivery = defaultdict(int)
        for row, instrument in zip(rows, self._portfolio_instruments(rows, session), strict=True):
            product = LOCAL_PRODUCTS.get(row["product"]) or row["product"]
            quantity = as_integer(row["quantity"])
            if instrument is not None:
                symbol = self.position_drift_symbol(instrument, product)
            else:
                symbol = f"ZERODHA:{row['exchange']}:{row['tradingsymbol']}"
            if product == ProductType.CNC and symbol.startswith("ISIN:"):
                intraday_delivery[symbol] += quantity
            elif quantity:
                positions.append(BrokerPosition(symbol, product, quantity))
        # Kite deducts settled sales from holdings and also reports the sale in net positions.
        for symbol in net_holdings.keys() | intraday_delivery.keys():
            quantity = net_holdings[symbol] + max(intraday_delivery[symbol] + used_holdings[symbol], 0)
            if quantity:
                positions.append(BrokerPosition(symbol, ProductType.CNC, quantity))
        return positions

    def create_order_stream(self):
        from .order_stream import ZerodhaOrderWebSocket

        return ZerodhaOrderWebSocket(self)
