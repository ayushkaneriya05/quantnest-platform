"""FYERS V3 authentication and trading adapter. Vendor keys stay in this module."""
import logging
import re
import time
from hashlib import sha256
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.urls import reverse
from fyers_apiv3 import fyersModel
from rest_framework import serializers

from common.enums import BrokerName, OrderStatus, OrderType, Side
from .base import BaseBrokerAdapter
from .dto import BrokerCapabilities, BrokerPosition, BrokerTrade
from .models import BrokerSession

FYERS_API_URL = "https://api-t1.fyers.in/api/v3"
logger = logging.getLogger(__name__)


class FyersConfigurationSerializer(serializers.Serializer):
    client_id = serializers.RegexField(r"^[A-Za-z0-9-]+$", max_length=120, label="App ID")
    api_secret = serializers.CharField(
        required=False, allow_blank=True, write_only=True, trim_whitespace=True, max_length=512,
        style={"input_type": "password"}, label="App Secret",
    )


class FyersAuth:
    """Individual-app OAuth, parameterized for the source or an owner's trading app."""
    def __init__(self, client_id: str, secret: str, redirect_uri: str):
        if not client_id or not secret or not redirect_uri:
            raise ValueError("Configure the FYERS App ID, App Secret and redirect URI before connecting.")
        self.client_id = client_id
        self.secret = secret
        self.redirect_uri = redirect_uri

    def _session_model(self, state: str):
        return fyersModel.SessionModel(
            client_id=self.client_id, secret_key=self.secret, redirect_uri=self.redirect_uri,
            response_type="code", grant_type="authorization_code", state=state,
        )

    def authorization_url(self, state: str) -> str:
        return self._session_model(state).generate_authcode()

    def exchange_code(self, auth_code: str) -> dict:
        # The SDK's token exchange has no network timeout. Use its exact V3
        # request contract with bounded transport for both source and broker OAuth.
        try:
            reply = requests.post(FYERS_API_URL + "/validate-authcode", json={
                "grant_type": "authorization_code",
                "appIdHash": sha256(f"{self.client_id}:{self.secret}".encode()).hexdigest(),
                "code": auth_code,
            }, timeout=(5, 10), allow_redirects=False)
            reply.raise_for_status()
            response = reply.json()
        except (requests.RequestException, ValueError) as exc:
            raise ValueError("FYERS authorization is temporarily unavailable. Start a new sign-in and retry.") from exc
        if not isinstance(response, dict) or response.get("s") != "ok":
            raise ValueError("FYERS did not accept the authorization code. Start a new sign-in.")
        token = response.get("access_token")
        if not isinstance(token, str) or not token:
            raise ValueError("FYERS did not return an access token. Start a new sign-in.")
        # FYERS documents a daily 06:30 IST boundary, not an expires_in field.
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        expiry = now.replace(hour=6, minute=30, second=0, microsecond=0)
        if expiry <= now:
            expiry += timedelta(days=1)
        return {"access_token": token, "expires_at": expiry}


class FyersAdapter(BaseBrokerAdapter):
    broker_name = BrokerName.FYERS
    display_name = "Fyers"
    configuration_serializer = FyersConfigurationSerializer
    ORDER_SIDES = {1: Side.BUY, -1: Side.SELL}
    ORDER_STATUSES = {
        1: OrderStatus.CANCELLED, 2: OrderStatus.FILLED, 4: OrderStatus.PLACED,
        5: OrderStatus.REJECTED, 6: OrderStatus.PENDING, 7: OrderStatus.EXPIRED,
    }
    API_URL = FYERS_API_URL
    capabilities = BrokerCapabilities(
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT, OrderType.STOP_MARKET, OrderType.STOP_LIMIT}),
        supported_exchanges=frozenset({"NSE", "BSE", "MCX"}),
        supports_modify_order=False,
        supports_ws_order_stream=True,
        supports_positions_sync=True,
        supports_tradebook_sync=True,
        auth_type="INDIVIDUAL_APP",
        callback_code_param="auth_code",
        enabled=True,
    )
    _FYERS_ORDER_TYPE_MAP = {
        OrderType.LIMIT: 1,
        OrderType.MARKET: 2,
        OrderType.STOP_MARKET: 3,
        OrderType.STOP_LIMIT: 4,
    }
    _AUTH_ERROR_CODES = frozenset({-8, -15, -16, -17, -99})
    _RETRYABLE_CODES = frozenset({-429, 429, 500, 502, 503, 504})
    _http_session = None

    @classmethod
    def _session(cls) -> requests.Session:
        """Process-wide HTTP keep-alive connection pool eliminating TCP+TLS handshakes per order."""
        if cls._http_session is None:
            from requests.adapters import HTTPAdapter
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32, max_retries=0)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            cls._http_session = session
        return cls._http_session

    def _invalidate_session(self, session) -> None:
        if session and session.pk and BrokerSession.objects.filter(pk=session.pk, is_valid=True).update(is_valid=False):
            session.is_valid = False
            from .base import notify_broker_session_expired
            notify_broker_session_expired(self.credential)

    @staticmethod
    def connection_details() -> dict:
        uri = settings.BROKER_FYERS_REDIRECT_URI
        parts = urlsplit(uri)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or parts.path != reverse("fyers_broker_callback")
                or (not settings.DEBUG and parts.scheme != "https")):
            raise ValueError("Configure the exact FYERS trading callback URL; production requires HTTPS.")
        return {"redirect_uri": uri}

    def _auth(self):
        return FyersAuth(self.credential.client_id, self.credential.api_secret, self.connection_details()["redirect_uri"])

    def _log_response(self, endpoint, request, response, started_at):
        self._log(endpoint, request, response, started_at=started_at,
                  status_code=400 if response.get("s") == "error" else 200,
                  error_message=response.get("message", "") if response.get("s") == "error" else "")

    def _request(self, method: str, path: str, session, data=None) -> dict:
        # Use pooled keep-alive HTTP session; bound every call and invalidate revoked tokens immediately.
        try:
            response = self._session().request(
                method, self.API_URL + path, json=data,
                headers={"Authorization": f"{self.credential.client_id}:{session.access_token}", "version": "3"},
                timeout=(3, 8), allow_redirects=False,
            )
            if response.status_code in (401, 403):
                self._invalidate_session(session)
                raise ValueError("Broker session expired or revoked. Reconnect this broker account.")
            if response.status_code == 429:
                return {"s": "error", "code": 429, "message": "Broker rate limit exceeded; retry shortly."}
            if response.status_code >= 500:
                response.raise_for_status()
            if 300 <= response.status_code < 400:
                raise requests.RequestException("Unexpected broker redirect.")
            payload = response.json()
            if not isinstance(payload, dict):
                raise requests.RequestException("Invalid broker response.")
            if payload.get("s") == "error" and payload.get("code") in self._AUTH_ERROR_CODES:
                self._invalidate_session(session)
            return payload
        except requests.RequestException as exc:
            if method == "GET":
                raise ValueError("FYERS account data is temporarily unavailable. Retry after the connection recovers.") from exc
            # requests.JSONDecodeError is also a ValueError. The dispatcher treats
            # ValueError as a definite rejection, which a malformed reply cannot prove.
            raise RuntimeError("Broker response unavailable. Reconcile the order before retrying.") from exc

    def generate_auth_url(self, state: str) -> str:
        return self._auth().authorization_url(state)

    def exchange_auth_code(self, auth_code: str):
        token = self._auth().exchange_code(auth_code)
        return BrokerSession(
            credential=self.credential, access_token=token["access_token"], token_expiry=token["expires_at"],
            is_valid=False,
        )

    def get_profile(self, *, session=None) -> dict:
        started_at = time.perf_counter()
        response = self._request("GET", "/profile", session or self.get_session())
        # Do not persist masked personal/security fields in API logs.
        if response["s"] != "ok":
            raise ValueError(response["message"])
        row = response["data"]
        profile = {"name": row["name"], "account_reference": row["fy_id"],
                   "email": row["email_id"], "mobile": row["mobile_number"]}
        self._log("fyers.get_profile", {}, {"verified": True}, started_at=started_at)
        return profile

    def get_funds(self) -> dict:
        started_at = time.perf_counter()
        response = self._request("GET", "/funds", self.get_session())
        self._log_response("fyers.funds", {}, response, started_at)
        if response["s"] != "ok":
            raise ValueError(response["message"])
        # Match documented ledger headings; zero and negative balances are valid.
        ledger = {row["title"]: Decimal(str(row["equityAmount"])) for row in response["fund_limit"]}
        return {
            "cash_balance": ledger["Clear Balance"], "available_margin": ledger["Available Balance"],
            "used_margin": ledger["Utilized Amount"], "collateral": ledger["Collaterals"],
            "net_equity": ledger["Total Balance"], "realized_pnl": ledger["Realized Profit and Loss"],
            "withdrawable_balance": None, "unrealized_pnl": None, "raw_payload": response,
        }

    def normalize_order(self, row: dict) -> dict:
        """Consume the documented REST / Python SDK camel-case order schema."""
        raw_dt = str(row.get("orderDateTime") or "").strip()
        if raw_dt:
            ordered_at = datetime.strptime(raw_dt, "%d-%b-%Y %H:%M:%S").replace(
                tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(datetime_timezone.utc)
        else:
            ordered_at = datetime.now(datetime_timezone.utc)
        # This raw documented OMS clock is retained by our socket's SDK mapper.
        event_epoch = row.get("brokerUpdateTime")
        event_at = datetime.fromtimestamp(event_epoch, datetime_timezone.utc) if event_epoch else None
        raw_tag = str(row.get("orderTag") or "")
        if ":" in raw_tag and raw_tag.split(":", 1)[0].isdigit():
            clean_tag = raw_tag.split(":", 1)[1]
        else:
            clean_tag = raw_tag
        raw_status = row.get("status")
        status_code: int | None = None
        if raw_status is not None:
            try:
                status_code = int(raw_status)
            except (TypeError, ValueError):
                status_code = None
        return {
            "broker_order_id": str(row.get("id") or ""), "exchange_order_id": str(row.get("exchOrdId") or ""),
            "order_tag": clean_tag,
            "symbol": row["symbol"], "product_type": row.get("productType", ""), "side": self.ORDER_SIDES[row["side"]],
            "quantity": int(row["qty"]), "filled_quantity": int(row.get("filledQty") or 0),
            "pending_quantity": int(row.get("remainingQuantity") or 0),
            "avg_fill_price": Decimal(str(row.get("tradedPrice") or 0)),
            "status": self.ORDER_STATUSES.get(status_code, "UNKNOWN") if status_code is not None else "UNKNOWN",
            "rejection_reason": str(row.get("message") or ""), "broker_ordered_at": ordered_at.isoformat(),
            "broker_updated_at": event_at.isoformat() if event_at else None,
        }

    def get_orderbook(self) -> list[dict]:
        started_at = time.perf_counter()
        response = self._request("GET", "/orders", self.get_session())
        self._log_response("fyers.orderbook", {}, response, started_at)
        if response["s"] != "ok":
            raise ValueError(response["message"])
        normalized: list[dict] = []
        for row in response.get("orderBook") or []:
            try:
                normalized.append(self.normalize_order(row))
            except Exception:
                logger.warning("Skipping unparseable FYERS orderbook row id=%s", row.get("id") if isinstance(row, dict) else None)
        return normalized

    def get_positions(self) -> list[BrokerPosition]:
        started_at = time.perf_counter()
        response = self._request("GET", "/positions", self.get_session())
        self._log_response("fyers.positions", {}, response, started_at)
        if response.get("s") != "ok":
            raise ValueError(response.get("message", "Could not fetch FYERS positions."))
        positions: list[BrokerPosition] = []
        for row in response.get("netPositions", []):
            positions.append(BrokerPosition(
                symbol=row.get("symbol", ""),
                product_type=row.get("productType", ""),
                net_quantity=int(row.get("netQty", 0)),
                buy_avg=Decimal(str(row.get("buyAvg", 0))),
                sell_avg=Decimal(str(row.get("sellAvg", 0))),
                ltp=Decimal(str(row.get("ltp", 0))),
                realized_pnl=Decimal(str(row.get("realized_profit", 0))),
                unrealized_pnl=Decimal(str(row.get("unrealized_profit", 0))),
                raw=row,
            ))
        return positions

    def get_tradebook(self) -> list[BrokerTrade]:
        started_at = time.perf_counter()
        response = self._request("GET", "/tradebook", self.get_session())
        self._log_response("fyers.tradebook", {}, response, started_at)
        if response.get("s") != "ok":
            raise ValueError(response.get("message", "Could not fetch FYERS tradebook."))
        trades: list[BrokerTrade] = []
        for row in response.get("tradeBook", []):
            trades.append(BrokerTrade(
                broker_order_id=str(row.get("orderNumber", "")),
                trade_id=str(row.get("tradeNumber", "")),
                symbol=row.get("symbol", ""),
                side=self.ORDER_SIDES.get(row.get("side"), Side.BUY),
                quantity=int(row.get("tradedQty", 0)),
                price=Decimal(str(row.get("tradePrice", 0))),
                raw=row,
            ))
        return trades

    def place_order(self, payload: dict, session) -> dict:
        self.validate_order(payload)
        if not re.fullmatch(r"[A-Za-z0-9]{1,30}", payload["order_tag"]):
            raise ValueError("FYERS order tags must contain 1 to 30 letters or digits.")
        fyers_type = self._FYERS_ORDER_TYPE_MAP[payload["order_type"]]
        request = {
            "symbol": payload["instrument"],
            "qty": payload["quantity"],
            "type": fyers_type,
            "side": 1 if payload["side"] == Side.BUY else -1,
            "productType": payload["product_type"],
            "limitPrice": float(payload["limit_price"]) if payload.get("limit_price") is not None else 0,
            "stopPrice": float(payload["trigger_price"]) if payload.get("trigger_price") is not None else 0,
            "validity": payload.get("validity", "DAY"),
            "disclosedQty": 0,
            "offlineOrder": False,
            "orderTag": payload["order_tag"],
            "isSliceOrder": False,
        }
        started_at = time.perf_counter()
        response = self._request("POST", "/orders/sync", session, request)
        self._log_response("fyers.place_order", request, response, started_at)
        status = "UNKNOWN"
        error_kind = ""
        code = response.get("code")
        if code != 201:
            if response.get("s") == "ok" and response.get("id"):
                status = OrderStatus.PLACED
            elif response.get("s") == "error":
                status = OrderStatus.REJECTED
                if code in self._AUTH_ERROR_CODES:
                    error_kind = "AUTH_EXPIRED"
                elif code in self._RETRYABLE_CODES:
                    error_kind = "RETRYABLE"
                else:
                    error_kind = "TERMINAL"
        return {
            "broker_order_id": response.get("id", ""),
            "exchange_order_id": "",
            "status": status,
            "error_kind": error_kind,
            "message": response.get("message", ""),
            "raw_response": response,
        }

    def cancel_order(self, broker_order_id: str) -> dict:
        started_at = time.perf_counter()
        response = self._request("DELETE", "/orders/sync", self.get_session(), {"id": broker_order_id})
        self._log_response("fyers.cancel_order", {"id": broker_order_id}, response, started_at)
        return {"broker_order_id": broker_order_id, "accepted": response["s"] == "ok" and response["code"] != 201,
                "message": response["message"]}

    def create_order_stream(self):
        from .websocket.fyers_websocket import FyersOrderWebSocket
        return FyersOrderWebSocket(self)
