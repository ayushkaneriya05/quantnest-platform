"""Angel One SmartAPI trading adapter. All transport I/O is outside evaluation workers."""
import re
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from http.client import HTTPException
from threading import Lock
from time import monotonic, perf_counter
from urllib.request import urlopen
from uuid import getnode

import jwt
import requests
from common.enums import BrokerName, OrderStatus, OrderType, ProductType, Side
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from instruments.models import Instrument
from rest_framework import serializers

from ...catalog import IST, CatalogBrokerAdapter
from ...dto import BrokerCapabilities, BrokerPosition
from ...models import BrokerSession, validate_public_ipv4
from ...orders import (
    OrderRateLimit,
    OrderResponseUnavailable,
    as_decimal,
    as_integer,
    convert_quantity,
    fill_state,
)
from ...transport import http
from .instruments import (
    MARKETS,
    SEGMENTS,
    lookup_scrip,
    order_scrip,
    order_segment,
    warm_catalog,
)

ROOT = "https://apiconnect.angelone.in"
IP_LOOKUP_URL = "https://api.ipify.org"
IP_CACHE_SECONDS = 900
LOGIN = "/rest/auth/angelbroking/user/v1/loginByPassword"
ORDER = "/rest/secure/angelbroking/order/v1/"
USER = "/rest/secure/angelbroking/user/v1/"
ORDER_TYPES = {OrderType.MARKET: "MARKET", OrderType.LIMIT: "LIMIT",
               OrderType.STOP_MARKET: "STOPLOSS_MARKET", OrderType.STOP_LIMIT: "STOPLOSS_LIMIT"}
STOP_TYPES = {OrderType.STOP_MARKET, OrderType.STOP_LIMIT}
PRODUCTS = {ProductType.CNC: "DELIVERY", ProductType.MARGIN: "CARRYFORWARD", ProductType.INTRADAY: "INTRADAY"}
LOCAL_PRODUCTS = {wire: local for local, wire in PRODUCTS.items()}
AUTH_ERRORS = {"AG8001", "AG8002", "AG8003", "AB1010", "AB1011"}
ORDER_REJECTIONS = {"AB1006", "AB1008", "AB1009", "AB1012", "AB4008", "AB4014"}
TOKEN = re.compile(r"[A-Za-z0-9._~-]+")
ORDER_ID = re.compile(r"[0-9]{1,30}")
STATUSES = {
    "open": OrderStatus.PLACED, "open pending": OrderStatus.PLACED, "trigger pending": OrderStatus.PLACED,
    "modify pending": OrderStatus.PLACED, "modified": OrderStatus.PLACED, "pending": OrderStatus.PLACED,
    "after market order req received": OrderStatus.PLACED, "modify after market order req received": OrderStatus.PLACED,
    "complete": OrderStatus.FILLED, "cancelled": OrderStatus.CANCELLED, "canceled": OrderStatus.CANCELLED,
    "cancelled after market order": OrderStatus.CANCELLED, "rejected": OrderStatus.REJECTED, "expired": OrderStatus.EXPIRED,
}
STREAM_STATUSES = dict(zip((f"AB{i:02d}" for i in range(1, 12)), (
    "open", "cancelled", "rejected", "modified", "complete", "after market order req received",
    "cancelled after market order", "modify after market order req received", "open pending", "trigger pending", "modify pending",
), strict=True))


class AngelConfigurationSerializer(serializers.Serializer):
    client_id = serializers.RegexField(r"\A[A-Za-z0-9]{3,24}\Z")
    api_secret = serializers.RegexField(r"\A[A-Za-z0-9_-]{1,256}\Z", required=False, allow_blank=True, write_only=True)

    def validate_client_id(self, value):
        return value.upper()


class AngelOTPSerializer(serializers.Serializer):
    mpin = serializers.RegexField(r"\A[0-9]{4,6}\Z", write_only=True)
    totp = serializers.RegexField(r"\A[0-9]{6}\Z", write_only=True)


@lru_cache(maxsize=1)
def _mac_address():
    return ":".join(re.findall("..", f"{getnode():012x}"))


_ip_cache = ("", 0.0)
_ip_lock = Lock()


def _outbound_ipv4():
    """Cache discovery per process because the API and worker can have different egress."""
    global _ip_cache
    address, expires_at = _ip_cache
    if monotonic() < expires_at:
        return address

    with _ip_lock:
        address, expires_at = _ip_cache
        if monotonic() < expires_at:
            return address
        try:
            with urlopen(IP_LOOKUP_URL, timeout=3) as response:
                address = response.read(64).decode("ascii").strip()
            validate_public_ipv4(address)
        except (OSError, HTTPException, UnicodeError, ValidationError):
            raise ValueError("Could not detect the server's public IPv4 address for Angel One. Check server access to api.ipify.org and retry.") from None

        _ip_cache = address, monotonic() + IP_CACHE_SECONDS
        return address


def broker_time(value):
    if not value:
        return None
    for pattern in ("%d-%b-%Y %H:%M:%S", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, pattern).replace(tzinfo=IST).astimezone(UTC)
        except (TypeError, ValueError):
            continue
    return None


_order_rate = OrderRateLimit("Angel One", ((1, 7, 9), (60, 480, 500), (3600, 950, 1000)))


class AngelOneAdapter(CatalogBrokerAdapter):
    broker_name = BrokerName.ANGEL
    display_name = "Angel One"
    configuration_serializer = AngelConfigurationSerializer
    otp_serializer = AngelOTPSerializer
    credential_input_label = "SmartAPI API key"
    capabilities = BrokerCapabilities(supported_order_types=frozenset(ORDER_TYPES), auth_type="TOTP_MPIN")

    @classmethod
    def connection_details(cls):
        return {"static_ip_required": True}

    @sensitive_variables()
    def _request(self, method, path, *, session=None, data=None, write=False):
        public_ipv4 = _outbound_ipv4()
        headers = {"Accept": "application/json", "Content-Type": "application/json", "X-UserType": "USER",
                   "X-SourceID": "WEB", "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": public_ipv4,
                   "X-MACAddress": _mac_address(), "X-PrivateKey": self.credential.api_secret}
        if session is not None:
            headers["Authorization"] = f"Bearer {session.access_token}"
        started = perf_counter()
        status, audit = 0, {}
        try:
            reply = http.request(method, ROOT + path, json=data, headers=headers, timeout=(3, 8), allow_redirects=False)
            status = reply.status_code
            if status == 401 and session is not None:
                self.invalidate_session(session)
                raise ValueError("Angel One session expired. Reconnect your broker account.")
            if status >= 500 or 300 <= status < 400 or status == 429:
                raise requests.RequestException
            try:
                body = reply.json()
            except ValueError:
                raise requests.RequestException from None
            if not isinstance(body, dict) or not isinstance(body.get("status"), bool):
                raise requests.RequestException
            code = str(body.get("errorcode") or "")
            if re.fullmatch(r"[A-Z0-9]{2,12}", code):
                audit["errorcode"] = code
            if session is not None and code in AUTH_ERRORS:
                self.invalidate_session(session)
                raise ValueError("Angel One session expired. Reconnect your broker account.")
            if status == 403:
                if write:
                    raise OrderResponseUnavailable("Angel One denied the order request. Verify the registered IP and reconcile the order.")
                raise ValueError("Angel One denied access. Verify the SmartAPI key, static IP and rate limits.")
            if write and not 200 <= status < 300 and code not in ORDER_REJECTIONS:
                raise requests.RequestException
            if body["status"] and not 200 <= status < 300:
                raise requests.RequestException
            return body
        except requests.RequestException:
            if write:
                raise OrderResponseUnavailable("Angel One order response unavailable. Reconcile before retrying.") from None
            raise ValueError("Angel One is temporarily unavailable or rate limited.") from None
        finally:
            self._log(f"angel{path}", {}, audit, started_at=started, status_code=status or 503)

    @staticmethod
    def _data[T: (dict, list)](body, expected: type[T], *, empty_code=None) -> T:
        data = body.get("data")
        if expected is list and ((empty_code and body.get("errorcode") == empty_code)
                                 or (body.get("status") and data is None)):
            return expected()
        if not body.get("status") or not isinstance(data, expected):
            raise ValueError("Angel One did not return the requested account data.")
        return data

    @sensitive_variables()
    def exchange_otp(self, params):
        body = self._request("POST", LOGIN, data={"clientcode": self.credential.client_id,
                                                 "password": params["mpin"], "totp": params["totp"]})
        if not body["status"]:
            raise ValueError("Angel One sign-in failed. Check your client code, API key, PIN and current authenticator code.")
        data = self._data(body, dict)
        token = str(data.get("jwtToken") or "").removeprefix("Bearer ")
        feed = str(data.get("feedToken") or "")
        if not TOKEN.fullmatch(token) or not TOKEN.fullmatch(feed):
            raise ValueError("Angel One did not return valid session tokens.")
        now = timezone.localtime(timezone=IST)
        expiry = datetime.combine(now.date() + timedelta(days=1), time(), tzinfo=IST)
        try:
            claimed_expiry = jwt.decode(token, options={"verify_signature": False}).get("exp")
            if claimed_expiry is not None:
                expiry = min(expiry, datetime.fromtimestamp(int(claimed_expiry), UTC))
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, OSError):
            raise ValueError("Angel One returned an invalid token expiry.") from None
        return BrokerSession(credential=self.credential, access_token=token, token_expiry=expiry,
                             connection_state={"feed_token": feed})

    def get_profile(self, *, session=None):
        row = self._data(self._request("GET", USER + "getProfile", session=session or self.get_session()), dict)
        code = str(row.get("clientcode") or "").upper()
        if code != self.credential.client_id:
            raise ValueError("Angel One returned a different client code for this session.")
        return {"account_reference": code, "name": row.get("name") or code,
                "email": row.get("email") or "", "mobile": row.get("mobileno") or ""}

    def get_funds(self):
        row = self._data(self._request("GET", USER + "getRMS", session=self.get_session()), dict)
        try:
            net, cash = as_decimal(row["net"]), as_decimal(row["availablecash"])
            return {"net_equity": net, "cash_balance": cash, "available_margin": min(net, cash),
                    "used_margin": abs(as_decimal(row.get("utiliseddebits") or 0)),
                    "collateral": as_decimal(row.get("collateral") or 0), "withdrawable_balance": None,
                    "realized_pnl": as_decimal(row.get("m2mrealized") or 0),
                    "unrealized_pnl": as_decimal(row["m2munrealized"]) if row.get("m2munrealized") not in (None, "") else None,
                    "raw_payload": {}}
        except (KeyError, InvalidOperation, ValueError):
            raise ValueError("Angel One returned invalid RMS balances.") from None

    catalog_segment = staticmethod(order_segment)

    def warm_catalog(self, segments, session):
        warm_catalog(segments)
        _outbound_ipv4()

    def resolve_order_instrument(self, instrument, session):
        return order_scrip(instrument)

    def place_order(self, payload, session):
        self.validate_order(payload)
        instrument, order_type = payload["instrument"], payload["order_type"]
        if not re.fullmatch(r"QN[0-9]{1,17}", payload["order_tag"]):
            raise ValueError("Angel One requires a valid QuantNest order tag.")
        segment, scrip = self.resolve_order_instrument(instrument, session)
        product = PRODUCTS.get(payload["product_type"])
        cash_market = segment in {"NSE", "BSE"}
        if product is None or (product == "DELIVERY" and not cash_market) or (product == "CARRYFORWARD" and cash_market):
            raise ValueError("Angel One does not support this product for the selected exchange segment.")
        if order_type == OrderType.STOP_MARKET and not cash_market:
            raise ValueError("Use a stop-limit order for Angel One derivatives.")
        qty = as_integer(payload["quantity"])
        if qty <= 0 or qty % instrument.lot_size:
            raise ValueError("Angel One requires a positive quantity in whole lots.")
        wire_qty = convert_quantity(qty, instrument.lot_size, scrip.lot_size)
        price = as_decimal(payload["limit_price"]) if order_type in {OrderType.LIMIT, OrderType.STOP_LIMIT} else Decimal(0)
        trigger = as_decimal(payload["trigger_price"]) if order_type in STOP_TYPES else Decimal(0)
        if (order_type in {OrderType.LIMIT, OrderType.STOP_LIMIT} and price <= 0) or (order_type in STOP_TYPES and trigger <= 0):
            raise ValueError("Angel One limit and trigger prices must be positive.")
        validity = payload.get("validity", "DAY")
        if validity != "DAY" and (validity != "IOC" or segment == "MCX" or order_type in STOP_TYPES):
            raise ValueError("This Angel One order requires DAY validity.")
        wire = {"variety": "STOPLOSS" if order_type in STOP_TYPES else "NORMAL", "tradingsymbol": scrip.symbol,
                "symboltoken": str(instrument.exchange_token), "exchange": segment, "transactiontype": payload["side"],
                "ordertype": ORDER_TYPES[order_type], "producttype": product, "duration": validity,
                "price": format(price, "f"), "triggerprice": format(trigger, "f"), "quantity": str(wire_qty),
                "ordertag": payload["order_tag"]}
        _order_rate.reserve(self.credential.client_id, urgent=payload.get("reduce_only", False))
        self.record_broker_quantity(payload, wire_qty)
        body = self._request("POST", ORDER + "placeOrder", session=session, data=wire, write=True)
        data = body.get("data")
        order_id = str(data.get("orderid") or "") if isinstance(data, dict) else ""
        if body["status"] and ORDER_ID.fullmatch(order_id):
            return {"status": OrderStatus.PLACED, "broker_order_id": order_id}
        if not order_id and not body["status"] and body.get("errorcode") in ORDER_REJECTIONS:
            return {"status": OrderStatus.REJECTED, "message": f"Angel One rejected the order ({body['errorcode']})."}
        return {"status": "UNKNOWN", "message": "Angel One did not confirm placement. Await reconciliation."}

    def cancel_order(self, broker_order_id, *, order_type=OrderType.MARKET):
        if not ORDER_ID.fullmatch(broker_order_id):
            raise ValueError("Angel One requires a valid broker order ID.")
        session = self.get_session()
        _order_rate.reserve(self.credential.client_id, urgent=True)
        body = self._request("POST", ORDER + "cancelOrder", session=session, write=True,
                             data={"orderid": broker_order_id, "variety": "STOPLOSS" if order_type in STOP_TYPES else "NORMAL"})
        return {"broker_order_id": broker_order_id, "accepted": body["status"],
                "message": "Cancellation acknowledged." if body["status"] else "Angel One did not accept the cancellation."}

    def normalize_order(self, row, *, stream_status=""):
        order_id = str(row.get("orderid") or "")
        exchange = str(row.get("exchange") or "").upper()
        token = as_integer(row.get("symboltoken") or 0)
        product = LOCAL_PRODUCTS.get(row.get("producttype"))
        side = row.get("transactiontype")
        qty = as_integer(row.get("quantity") or 0)
        filled = as_integer(row.get("filledshares") or 0)
        price = as_decimal(row.get("averageprice") or 0)
        if not ORDER_ID.fullmatch(order_id) or side not in {Side.BUY, Side.SELL}:
            raise ValueError("Incomplete Angel One order report.")
        label = str(row.get("orderstatus") or row.get("status") or "").strip().lower()
        status = STATUSES.get(label) or STATUSES.get(STREAM_STATUSES.get(stream_status, ""), OrderStatus.UNKNOWN)
        status, pending = fill_state(status, qty, filled, price)
        updated = broker_time(row.get("updatetime")) or broker_time(row.get("exchorderupdatetime"))
        ordered = broker_time(row.get("exchtime"))
        symbol = str(row.get("tradingsymbol") or "").upper()
        return {"broker_order_id": order_id, "exchange_order_id": str(row.get("exchorderid") or ""),
                "order_tag": str(row.get("ordertag") or "").strip(), "symbol": f"{exchange}:{symbol}",
                "instrument_match": {"segment": exchange, "token": token, "native_symbol": symbol},
                "product_type": product or str(row.get("producttype") or ""), "side": side, "quantity": qty,
                "filled_quantity": filled, "pending_quantity": pending, "avg_fill_price": price, "status": status,
                "broker_ordered_at": ordered.isoformat() if ordered else None,
                "broker_updated_at": updated.isoformat() if updated else None,
                "rejection_reason": "Angel One rejected the order. See the broker order book for details."
                                    if status == OrderStatus.REJECTED else ""}

    def matches_order_instrument(self, instrument, observation, *, known_order):
        identity = observation["instrument_match"]
        expected = SEGMENTS.get((instrument.exchange, instrument.segment))
        token = identity["token"]
        if expected != identity["segment"] or not instrument.exchange_token:
            return False
        if token and token != instrument.exchange_token:
            return False
        scrip = lookup_scrip(expected, instrument.exchange_token)
        native = identity["native_symbol"]
        if scrip and native and scrip.symbol != native:
            return False
        return bool(token or (known_order and scrip and native == scrip.symbol))

    def get_orderbook(self):
        rows = self._data(self._request("GET", ORDER + "getOrderBook", session=self.get_session()), list, empty_code="AB1013")
        return self.normalize_orderbook(rows)

    def _portfolio_routes(self, rows):
        keys = [(str(row.get("exchange") or "").upper(), as_integer(row.get("symboltoken") or 0)) for row in rows]
        grouped = defaultdict(set)
        for segment, token in keys:
            if token and segment in MARKETS:
                grouped[segment].add(token)
        lookup = Q()
        for segment, tokens in grouped.items():
            exchange, market = MARKETS[segment]
            lookup |= Q(exchange=exchange, segment=market, exchange_token__in=tokens)
        instruments = {}
        if grouped:
            values = Instrument.objects.filter(lookup, is_active=True).values_list(
                "exchange", "segment", "exchange_token", "sym_ticker", "lot_size",
            )
            for exchange, market, token, ticker, lot in values:
                key = SEGMENTS[exchange, market], token
                instruments[key] = None if key in instruments else (ticker, lot)
        # Commodity wire quantities can differ. Load once per report, never from a tick or an order dispatch.
        if any(key[0] == "MCX" and instruments.get(key) for key in keys):
            warm_catalog({"MCX"})
        for key, row in zip(keys, rows, strict=True):
            local = instruments.get(key)
            if local is None:
                yield f"ANGEL:{key[0]}:{row.get('tradingsymbol') or key[1]}", 1, 1
                continue
            ticker, lot = local
            broker_lot = lot
            if key[0] == "MCX":
                scrip = lookup_scrip(*key)
                if not scrip or scrip.symbol != str(row.get("tradingsymbol") or "").upper():
                    raise ValueError("An Angel One commodity report did not match today's instrument master.")
                broker_lot = scrip.lot_size
            yield ticker, lot, broker_lot

    def get_positions(self):
        rows = self._data(self._request("GET", ORDER + "getPosition", session=self.get_session()), list, empty_code="AB1016")
        rows = [row for row in rows if as_integer(row.get("netqty"))]
        return [BrokerPosition(symbol, LOCAL_PRODUCTS.get(row.get("producttype"), row.get("producttype") or ""),
                               convert_quantity(as_integer(row["netqty"]), broker_lot, local_lot))
                for row, (symbol, local_lot, broker_lot) in zip(rows, self._portfolio_routes(rows), strict=True)]

    def create_order_stream(self):
        from .order_stream import AngelOrderWebSocket

        return AngelOrderWebSocket(self)
