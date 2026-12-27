"""Kotak Neo Trade API authentication, account data and execution."""
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import InvalidOperation
from time import monotonic, perf_counter
from typing import TYPE_CHECKING
from urllib.parse import urlunsplit

import jwt
import requests
from common.enums import BrokerName, OrderStatus, OrderType, ProductType, Side
from django.db.models import Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from instruments.models import Instrument
from rest_framework import serializers

from ...catalog import IST, CatalogBrokerAdapter
from ...dto import BrokerCapabilities, BrokerPosition
from ...models import BrokerSession
from ...orders import (
    OrderResponseUnavailable,
    as_decimal,
    as_integer,
    convert_quantity,
    fill_state,
)
from ...transport import http
from .instruments import (
    EXCHANGES,
    SEGMENTS,
    cached_symbol,
    master,
    order_scrip,
    order_segment,
    quantity_terms,
    vendor_url,
    warm_catalog,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

LOGIN_ROOT = "https://mis.kotaksecurities.com/login/1.0/"
FIN_KEY = "neotradeapi"
ORDER_SOURCE = "NEOTRADEAPI"
FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
ORDER_REJECTION_REASON = {
    "400": "Kotak Neo rejected the order parameters.",
    "1006": "Kotak Neo rejected the exchange segment.",
    "1007": "Kotak Neo rejected the trading symbol.",
    "1009": "Kotak Neo rejected the order quantity. Check the applicable lot size.",
}
LIMITS = {"exch": "ALL", "seg": "ALL", "prod": "ALL"}
SID_PATTERN = r"[A-Za-z0-9._~+/-]+={0,2}"
ORDER_TYPES = {OrderType.MARKET: "MKT", OrderType.LIMIT: "L",
               OrderType.STOP_MARKET: "SL-M", OrderType.STOP_LIMIT: "SL"}
STATUS = {
    "open": OrderStatus.PLACED, "modified": OrderStatus.PLACED, "complete": OrderStatus.FILLED,
    "cancelled": OrderStatus.CANCELLED, "canceled": OrderStatus.CANCELLED, "expired": OrderStatus.EXPIRED,
    "rejected": OrderStatus.REJECTED, "trigger pending": OrderStatus.PENDING,
    "put order req received": OrderStatus.PENDING, "validation pending": OrderStatus.PENDING,
    "open pending": OrderStatus.PENDING, "modify pending": OrderStatus.PENDING,
    "cancel pending": OrderStatus.PENDING, "after market order req received": OrderStatus.PENDING,
}
SIDE = {"B": Side.BUY, "S": Side.SELL}
PRODUCT = {ProductType.INTRADAY: "MIS", ProductType.CNC: "CNC", ProductType.MARGIN: "NRML", ProductType.MTF: "MTF"}
EMPTY_REPORTS = {
    "no data", "no data found", "no records found", "no orders", "no orders found",
    "no trades", "no trades found", "no positions", "no positions found",
}


class KotakConfigurationSerializer(serializers.Serializer):
    client_id = serializers.RegexField(r"^[A-Za-z0-9]{1,24}$", label="UCC")
    api_secret = serializers.RegexField(
        f"^{SID_PATTERN}$", max_length=4096,
        required=False, allow_blank=True, write_only=True, label="Trade API access token",
    )
    mobile_number = serializers.RegexField(
        r"^\+91[6-9][0-9]{9}$", required=False, write_only=True, label="Registered mobile number",
    )

    def validate(self, attrs):
        attrs["client_id"] = attrs["client_id"].upper()
        mobile = attrs.pop("mobile_number", "")
        if attrs.get("api_secret") and not mobile:
            raise serializers.ValidationError({"mobile_number": "Enter your Kotak-registered mobile number."})
        if mobile:
            attrs["encrypted_config"] = {"mobile_number": mobile}
        return attrs


class KotakOTPSerializer(serializers.Serializer):
    totp = serializers.RegexField(r"^[0-9]{6}$", write_only=True)
    mpin = serializers.RegexField(r"^[0-9]{6}$", write_only=True)


def _ok(body):
    return str(body.get("stat", "")).lower() == "ok" and str(body.get("stCode", 200)) == "200"


def _date(value):
    for fmt in ("%d-%b-%Y %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value), fmt).replace(tzinfo=IST).isoformat()
        except ValueError:
            continue
    return None


def _event_date(row):
    raw = row.get("updRecvTm")
    if raw:
        try:
            event = datetime.fromtimestamp(int(raw) // 1_000_000_000, UTC).replace(
                microsecond=(int(raw) % 1_000_000_000) // 1_000,
            )
            if event.year >= 2000:
                return event.isoformat()
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return _date(row.get("hsUpTm"))


def _product(code, segment):
    if code == "NRML":
        return ProductType.CNC if segment in {"nse_cm", "bse_cm"} else ProductType.MARGIN
    return {"CNC": ProductType.CNC, "MIS": ProductType.INTRADAY, "MTF": ProductType.MTF}.get(code, code or "")


def _trade_symbol(row):
    return str(row.get("trdSym") or "").strip().upper()


def _token(row):
    value = str(row.get("tok") or "").strip()
    return (int(value) or None) if value.isdecimal() and len(value) <= 12 else None


def _order_id(value):
    value = str(value or "").strip()
    return value if re.fullmatch(r"[0-9]{1,128}", value) else ""


def _matches_ucc(supplied, returned):
    reported = str(returned or "").strip().upper()
    if not reported or reported == supplied or re.fullmatch(r"[X*]{3,}", reported):
        return True
    return "*" in reported and re.fullmatch(re.escape(reported).replace(r"\*", "."), supplied) is not None


class KotakNeoAdapter(CatalogBrokerAdapter):
    broker_name = BrokerName.KOTAK_NEO
    display_name = "Kotak Neo"
    credential_input_label = "Trade API access token"
    configuration_serializer = KotakConfigurationSerializer
    otp_serializer = KotakOTPSerializer
    capabilities = BrokerCapabilities(
        supported_order_types=frozenset(ORDER_TYPES), auth_type="TOTP_MPIN",
    )

    @staticmethod
    @sensitive_variables()
    def _login_step(step, headers, params, error):
        try:
            reply = http.post(LOGIN_ROOT + step, headers=headers, json=params,
                                 timeout=(3, 8), allow_redirects=False)
            body = reply.json()
        except (requests.RequestException, ValueError) as exc:
            raise ValueError("Kotak Neo sign-in is temporarily unavailable.") from exc
        data = body.get("data") if isinstance(body, dict) else None
        token_type = "View" if step == "tradeApiLogin" else "Trade"
        if (not reply.ok or reply.is_redirect or not isinstance(data, dict)
                or str(data.get("status", "")).lower() != "success"
                or data.get("kType", token_type) != token_type
                or not all(isinstance(data.get(field), str) and re.fullmatch(SID_PATTERN, data[field])
                           for field in ("token", "sid"))):
            raise ValueError(error)
        return data

    @sensitive_variables()
    def exchange_otp(self, params: "Mapping[str, str]"):
        mobile = self.credential.encrypted_config.get("mobile_number")
        if not mobile or not self.credential.api_secret:
            raise ValueError("Configure your Kotak Neo account before signing in.")
        headers = {"Authorization": self.credential.api_secret, "neo-fin-key": FIN_KEY}
        ucc = self.credential.client_id
        view = self._login_step("tradeApiLogin", headers, {
            "mobileNumber": mobile, "ucc": ucc, "totp": params["totp"],
        }, "Kotak Neo rejected the account details or authenticator code.")
        if not _matches_ucc(ucc, view.get("ucc")):
            raise ValueError("Kotak Neo authenticated a different account.")
        trade = self._login_step("tradeApiValidate", {**headers, "Auth": view["token"], "Sid": view["sid"]},
                                 {"mpin": params["mpin"]}, "Kotak Neo rejected the MPIN or the sign-in expired.")
        if not _matches_ucc(ucc, trade.get("ucc")):
            raise ValueError("Kotak Neo authenticated a different account.")
        base = vendor_url(trade.get("baseUrl"))
        trade_url = urlunsplit(base._replace(path=base.path.rstrip("/")))
        ws_url = self._stream_url(trade, base)
        token = trade["token"]
        # The token is issued over TLS by Kotak. Read exp only as a local timer;
        # session validity and account identity are verified against Kotak's limits API.
        expiry = timezone.now() + timedelta(days=1)
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
            if claims.get("exp"):
                expiry = min(expiry, datetime.fromtimestamp(int(claims["exp"]), UTC))
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError, OSError):
            pass
        return BrokerSession(
            credential=self.credential, access_token=token, token_expiry=expiry, is_valid=False,
            connection_state={"sid": trade["sid"], "base_url": trade_url, "ws_url": ws_url,
                              "ucc": ucc,
                              "name": str(trade.get("greetingName") or view.get("greetingName") or "Kotak Neo")[:80]},
        )

    @staticmethod
    def _stream_url(trade, base):
        choices = [trade.get("rtUrl")]
        data_center = trade.get("dataCenter")
        if data_center:
            # The maintained Neo SDK uses the interactive endpoint published for this data center.
            try:
                reply = http.get(
                    "https://lapi.kotaksecurities.com/5config/config",
                    params={"appVersion": "3.0.13", "platform": "api", "environment": "prod"},
                    timeout=(2, 3), allow_redirects=False,
                )
                if reply.status_code == 200:
                    config = reply.json()["data"]["configs"]
                    source = config.get(f"{data_center}_broadcast_source")
                    if source:
                        choices.insert(0, config.get(f"{data_center}_{source}_interactive_endpoint"))
            except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
                pass
        for choice in choices:
            if choice:
                try:
                    url = vendor_url(choice, schemes=("wss", "https"))
                    return urlunsplit(url._replace(scheme="wss", path=url.path.rstrip("/") or "/realtime"))
                except ValueError:
                    continue
        return urlunsplit(base._replace(scheme="wss", path="/realtime"))

    @sensitive_variables()
    def _request(self, method, path, session, *, data=None, order=False, master_request=False):
        headers = {"Accept": "application/json", "Content-Type": FORM_CONTENT_TYPE}
        if master_request:
            headers["Authorization"] = self.credential.api_secret
        else:
            headers.update({"Auth": session.access_token, "Sid": session.connection_state["sid"], "neo-fin-key": FIN_KEY})
            if order:
                headers["Authorization"] = self.credential.api_secret
        url = vendor_url(session.connection_state["base_url"]).geturl().rstrip("/") + path
        started = perf_counter()
        status = 0
        body = {}
        try:
            reply = http.request(
                method, url, headers=headers,
                data={"jData": json.dumps(data, separators=(",", ":"))} if data is not None else None,
                timeout=(3, 8), allow_redirects=False,
            )
            status = reply.status_code
            if status >= 500 or 300 <= status < 400:
                raise requests.RequestException("Kotak Neo gateway unavailable.")
            try:
                body = reply.json()
            except ValueError:
                body = None
            if not master_request and not isinstance(body, dict) and (status == 401 or status == 403 and not order):
                self.invalidate_session(session)
                raise ValueError("Kotak Neo session expired. Reconnect the broker account.")
            if not isinstance(body, dict):
                raise requests.RequestException("Invalid Kotak Neo reply.")
            code = str(body.get("stCode", ""))
            if code == "100008":
                raise ValueError("Kotak Neo rejected the server IP. Add its static public IP in Trade API.")
            if code == "1037":
                raise ValueError("Kotak Neo order IP differs from the login IP. Reconnect from the execution server's egress IP.")
            if not master_request and (status == 401 or code == "1003"
                                       or status == 403 and (not order or self._expired_response(body))):
                self.invalidate_session(session)
                raise ValueError("Kotak Neo session expired. Reconnect the broker account.")
            if status == 429 or code == "429":
                if order:
                    raise OrderResponseUnavailable("Kotak Neo rate-limited the order request. Await reconciliation.")
                raise ValueError("Kotak Neo rate limit reached. Retry the account request shortly.")
            if not 200 <= status < 300 and not (order and status in {400, 422} and not _ok(body)):
                raise requests.RequestException("Kotak Neo request unavailable.")
            return body
        except requests.RequestException as exc:
            if order:
                raise OrderResponseUnavailable("Kotak Neo order response unavailable. Reconcile it before retrying.") from exc
            raise ValueError("Kotak Neo account data is temporarily unavailable.") from exc
        finally:
            # Whitelist metadata so a vendor error can never echo tokens or PII into API logs.
            response = {}
            if isinstance(body, dict):
                code = str(body.get("stCode") or "")
                if code.isdecimal() and len(code) <= 9:
                    response["stCode"] = code
                order_id = _order_id(body.get("nOrdNo"))
                if order_id:
                    response["nOrdNo"] = order_id
            self._log(f"kotak_neo{path}", data if order else {}, response, started_at=started,
                      status_code=status or 503)

    @staticmethod
    def _expired_response(body):
        message = " ".join(str(body.get(key) or "") for key in ("emsg", "errMsg", "message")).lower()
        return any(reason in message for reason in ("invalid session", "session expired", "session is expired"))

    def _limits(self, session):
        body = self._request("POST", "/quick/user/limits", session, data=LIMITS)
        if not _ok(body):
            raise ValueError("Kotak Neo limits are unavailable.")
        return body

    def get_profile(self, *, session=None):
        session = session or self.get_session()
        if session.pk is None:
            # Confirm that the new Trade session can read account-level limits.
            # Kotak permits a blank EntityId in this report. The UCC comes from sign-in.
            self._limits(session)
        reference = session.connection_state["ucc"]
        return {"name": session.connection_state["name"], "account_reference": reference}

    def get_funds(self):
        body = self._limits(self.get_session())
        fields = {
            "available_margin": "Net", "used_margin": "MarginUsed", "cash_balance": "NotionalCash",
            "collateral": "CollateralValue", "realized_pnl": "RealizedMtomPrsnt",
        }
        try:
            funds = {field: as_decimal(body[wire]) for field, wire in fields.items()}
            unrealized = body.get("UnrealizedMtomPrsnt")
            unrealized_pnl = as_decimal(unrealized) if unrealized not in (None, "") else None
        except (KeyError, InvalidOperation, ValueError) as exc:
            raise ValueError("Kotak Neo returned incomplete funds data.") from exc
        return {**funds, "unrealized_pnl": unrealized_pnl, "withdrawable_balance": None,
                "net_equity": funds["available_margin"] + funds["used_margin"],
                "raw_payload": {key: body[key] for key in (*fields.values(), "UnrealizedMtomPrsnt") if key in body}}

    def _report(self, path, session):
        body = self._request("GET", path, session)
        rows = body.get("data")
        if _ok(body) and isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
            return rows
        reason = str(body.get("emsg") or body.get("errMsg") or "").strip().lower().rstrip(".")
        if str(body.get("stCode")) == "5203" and reason in EMPTY_REPORTS and not body.get("data"):
            return []
        raise ValueError("Kotak Neo did not return a usable account report.")

    def normalize_order(self, row):
        order_id = _order_id(row.get("nOrdNo"))
        if not order_id:
            raise ValueError("Missing Kotak Neo order reference.")
        segment = str(row.get("exSeg") or "").lower()
        status = STATUS.get(str(row.get("ordSt") or row.get("stat") or "").strip().lower(), OrderStatus.UNKNOWN)
        quantity = as_integer(row["qty"]) if row.get("qty") not in (None, "") else None
        filled = as_integer(row.get("fldQty") or 0)
        pending = as_integer(row.get("unFldSz") or 0)
        average = as_decimal(row.get("avgPrc") or 0)
        status, pending = fill_state(status, quantity, filled, average, pending)
        side = str(row.get("trnsTp") or "").upper()
        if side and side not in SIDE:
            raise ValueError("Unrecognized Kotak Neo order side.")
        native_symbol = _trade_symbol(row)
        return {
            "broker_order_id": order_id, "exchange_order_id": str(row.get("exOrdId") or ""),
            "order_tag": str(row.get("GuiOrdId") or row.get("ig") or "").strip(),
            "symbol": native_symbol or str(row.get("sym") or ""),
            "instrument_match": {"segment": segment, "token": _token(row), "native_symbol": native_symbol},
            "product_type": _product(row.get("prod"), segment), "side": SIDE.get(side),
            "quantity": quantity, "filled_quantity": filled, "pending_quantity": pending,
            "avg_fill_price": average, "status": status,
            "broker_ordered_at": _date(row.get("ordDtTm")), "broker_updated_at": _event_date(row),
            "rejection_reason": str(row.get("rejRsn") or "")[:250] if status == OrderStatus.REJECTED else "",
        }

    def get_orderbook(self):
        session = self.get_session()
        orders = []
        native_symbols = {}
        for order in self.normalize_orderbook(self._report("/quick/user/orders", session)):
            identity = order["instrument_match"]
            market = identity["segment"]
            native = identity["native_symbol"]
            if order["order_tag"].startswith("QN") and identity["token"] is None and native and market in EXCHANGES:
                if market not in native_symbols:
                    try:
                        _, native_symbols[market] = master(self, session, market)
                    except ValueError:
                        native_symbols[market] = {}
                identity["token"] = native_symbols[market].get(native)
            orders.append(order)
        return orders

    def matches_order_instrument(self, instrument, observation, *, known_order):
        identity = observation["instrument_match"]
        segment = identity["segment"]
        token = identity["token"]
        if not segment or segment != SEGMENTS.get((instrument.exchange, instrument.segment)):
            return False
        if token is not None and token != instrument.exchange_token:
            return False
        native = cached_symbol(segment, instrument.exchange_token)
        reported = identity["native_symbol"]
        if native and reported:
            return reported == native
        if token is not None:
            return True
        # The order feed can omit both token and trading symbol. Only accept a
        # matching display symbol for an already-confirmed broker order ID.
        symbol = str(observation["symbol"]).strip().upper()
        canonical = instrument.sym_ticker.partition(":")[2].upper()
        if reported:
            return known_order or reported == canonical
        return known_order and (not symbol or symbol in {canonical, instrument.symbol.upper()})

    def _portfolio_contracts(self, rows, session):
        """Resolve the reports in bulk using exchange tokens, including manual broker positions."""
        identities = []
        tokens = {}
        catalogs = {}
        for row in rows:
            segment = str(row.get("exSeg") or "").lower()
            token = _token(row)
            if not token and segment in EXCHANGES and _trade_symbol(row):
                if segment not in catalogs:
                    catalogs[segment] = master(self, session, segment)
                _, native = catalogs[segment]
                token = native.get(_trade_symbol(row))
            identities.append((segment, token))
            if token and segment in EXCHANGES:
                tokens.setdefault(segment, set()).add(token)
        lookup = Q()
        for segment, ids in tokens.items():
            exchange, market = EXCHANGES[segment]
            lookup |= Q(exchange=exchange, segment=market, exchange_token__in=ids)
        names = {}
        if tokens:
            for exchange, market, token, symbol, lot, multiplier in Instrument.objects.filter(lookup, is_active=True).values_list(
                "exchange", "segment", "exchange_token", "sym_ticker", "lot_size", "qty_multiplier",
            ):
                key = SEGMENTS[exchange, market], token
                names[key] = None if key in names else (symbol, lot, multiplier)
        for key, row in zip(identities, rows, strict=True):
            segment, token = key
            local = names.get(key)
            if not local:
                yield f"{segment.upper()}:{_trade_symbol(row) or row.get('sym') or token}", 1, 1
                continue
            symbol, lot, multiplier = local
            if segment != "mcx_fo":
                yield symbol, 1, 1
                continue
            if segment not in catalogs:
                catalogs[segment] = master(self, session, segment)
            scrip = catalogs[segment][0].get(token)
            if scrip is None:
                raise ValueError("Kotak Neo MCX position or trade is missing from the instrument master.")
            local_lot, broker_lot = quantity_terms(lot, multiplier, scrip)
            yield symbol, local_lot, broker_lot

    def get_positions(self):
        session = self.get_session()
        rows = self._report("/quick/user/positions", session)
        positions = []
        for row, (symbol, local_lot, broker_lot) in zip(
            rows, self._portfolio_contracts(rows, session), strict=True,
        ):
            try:
                net = row.get("qty")
                if net in (None, ""):
                    fields = ("flBuyQty", "flSellQty", "cfBuyQty", "cfSellQty")
                    if not any(row.get(field) not in (None, "") for field in fields):
                        raise ValueError("Missing position quantity.")
                    buy, sell, carried_buy, carried_sell = (as_integer(row.get(field) or 0) for field in fields)
                    net = buy + carried_buy - sell - carried_sell
                positions.append(BrokerPosition(
                    symbol=symbol, product_type=_product(row.get("prod"), row.get("exSeg")),
                    net_quantity=convert_quantity(as_integer(net), broker_lot, local_lot),
                ))
            except (ArithmeticError, ValueError) as exc:
                raise ValueError("Kotak Neo returned incomplete position data.") from exc
        return positions

    def scrip_paths(self, session):
        body = self._request("GET", "/script-details/1.0/masterscrip/file-paths", session, master_request=True)
        urls = (body.get("data") or {}).get("filesPaths") if isinstance(body.get("data"), dict) else None
        if not isinstance(urls, list):
            raise ValueError("Kotak Neo instrument master is unavailable.")
        return urls

    @staticmethod
    def scrip_lines(url):
        deadline = monotonic() + 20
        size = 0
        try:
            with http.get(url, stream=True, timeout=(3, 6), allow_redirects=False) as reply:
                if reply.status_code != 200:
                    raise ValueError("Kotak Neo instrument master download failed.")
                for raw in reply.iter_lines(chunk_size=65536):
                    size += len(raw) + 1
                    if size > 64 * 1024 * 1024 or monotonic() > deadline:
                        raise ValueError("Kotak Neo instrument master exceeded the download limit.")
                    yield raw.decode("utf-8-sig")
        except (requests.RequestException, UnicodeDecodeError) as exc:
            raise ValueError("Kotak Neo instrument master download failed.") from exc

    catalog_segment = staticmethod(order_segment)

    def warm_catalog(self, segments, session):
        warm_catalog(self, session, segments)

    def resolve_order_instrument(self, instrument, session):
        return order_scrip(self, session, instrument)

    def place_order(self, payload, session):
        self.validate_order(payload)
        instrument = payload["instrument"]
        segment, scrip = self.resolve_order_instrument(instrument, session)
        product = PRODUCT.get(payload["product_type"])
        order_type = payload["order_type"]
        try:
            quantity = as_integer(payload["quantity"])
        except (ArithmeticError, ValueError) as exc:
            raise ValueError("Kotak Neo requires a whole order quantity.") from exc
        local_lot = instrument.lot_size
        if not product or quantity <= 0 or quantity % local_lot:
            raise ValueError("Invalid Kotak Neo product or order quantity for the selected contract.")
        if segment == "nse_com" and (product not in {"MIS", "NRML"} or order_type == OrderType.STOP_MARKET):
            raise ValueError("Kotak Neo NSE Commodity supports MIS/NRML with Market, Limit or Stop Limit orders.")
        validity = payload.get("validity", "DAY")
        if validity != "DAY" and (validity != "IOC" or segment == "mcx_fo"):
            raise ValueError("Kotak Neo requires DAY validity for MCX and DAY or IOC for other supported segments.")
        pricing = {"pr": "0", "tp": "0"}
        for key, field in (("pr", "limit_price"), ("tp", "trigger_price")):
            applies = order_type in ({OrderType.LIMIT, OrderType.STOP_LIMIT} if key == "pr"
                                     else {OrderType.STOP_LIMIT, OrderType.STOP_MARKET})
            if applies:
                try:
                    price = as_decimal(payload[field])
                    if price <= 0:
                        raise ValueError("Price must be positive.")
                except (ArithmeticError, ValueError) as exc:
                    raise ValueError(f"Kotak Neo requires a positive {field.replace('_', ' ')}.") from exc
                pricing[key] = format(price, "f")
        broker_quantity = convert_quantity(quantity, local_lot, scrip.lot_size)
        data = {
            "am": "NO", "dq": "0", "es": segment, "mp": "0", "pc": product, "os": ORDER_SOURCE,
            **pricing, "pt": ORDER_TYPES[order_type], "qt": str(broker_quantity), "rt": validity,
            "ts": scrip.symbol,
            "tt": "B" if payload["side"] == Side.BUY else "S", "ig": payload["order_tag"],
        }
        self.record_broker_quantity(payload, broker_quantity)
        body = self._request("POST", "/quick/order/rule/ms/place", session, data=data, order=True)
        order_id = _order_id(body.get("nOrdNo"))
        if _ok(body) and order_id:
            return {"broker_order_id": order_id, "status": OrderStatus.PLACED}
        code = str(body.get("stCode") or "")
        if not order_id and str(body.get("stat", "")).lower() == "not_ok" and code in ORDER_REJECTION_REASON:
            return {"status": OrderStatus.REJECTED, "message": ORDER_REJECTION_REASON[code]}
        return {"broker_order_id": order_id, "status": OrderStatus.UNKNOWN,
                "message": "Kotak Neo did not confirm submission. Await reconciliation."}

    def cancel_order(self, broker_order_id, *, order_type=OrderType.MARKET):
        if not _order_id(broker_order_id):
            raise ValueError("Kotak Neo requires a valid order reference for cancellation.")
        body = self._request("POST", "/quick/order/cancel", self.get_session(),
                             data={"on": broker_order_id, "am": "NO"}, order=True)
        reported = body.get("nOrdNo")
        accepted = _ok(body) and (reported in (None, "") or _order_id(reported) == broker_order_id)
        message = "" if accepted else "Kotak Neo did not confirm cancellation. Await reconciliation."
        if str(body.get("stCode")) == "1021":
            message = "Kotak Neo reports that this order is already complete. Await fill reconciliation."
        return {"broker_order_id": broker_order_id, "accepted": accepted,
                "message": message}

    def create_order_stream(self):
        from .order_stream import KotakOrderWebSocket

        return KotakOrderWebSocket(self)
