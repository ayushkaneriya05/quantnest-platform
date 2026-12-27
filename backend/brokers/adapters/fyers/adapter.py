"""FYERS V3 authentication and trading adapter. Vendor keys stay in this module."""
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import requests
from common.enums import BrokerName, OrderStatus, OrderType, Side
from django.conf import settings
from rest_framework import serializers

from ...base import BaseBrokerAdapter
from ...dto import BrokerCapabilities, BrokerPosition
from ...models import BrokerSession
from ...orders import OrderResponseUnavailable, as_decimal, as_integer, fill_state
from ...transport import http
from .auth import FYERS_API_URL, FyersAuth


class FyersConfigurationSerializer(serializers.Serializer):
    client_id = serializers.RegexField(r"^[A-Za-z0-9-]+$", max_length=120, label="App ID")
    api_secret = serializers.CharField(
        required=False, allow_blank=True, write_only=True, trim_whitespace=True, max_length=512,
        style={"input_type": "password"}, label="App Secret",
    )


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
        auth_type="INDIVIDUAL_APP",
        callback_code_param="auth_code",
    )
    _FYERS_ORDER_TYPE_MAP = {
        OrderType.LIMIT: 1,
        OrderType.MARKET: 2,
        OrderType.STOP_MARKET: 3,
        OrderType.STOP_LIMIT: 4,
    }
    AUTH_ERROR_CODES = frozenset({-8, -15, -16, -17})
    @classmethod
    def connection_details(cls):
        return cls.redirect_connection_details(settings.BROKER_FYERS_REDIRECT_URI)

    def _auth(self):
        return FyersAuth(self.credential.client_id, self.credential.api_secret, self.connection_details()["redirect_uri"])

    def _log_response(self, endpoint, request, response, started_at):
        self._log(endpoint, request, response, started_at=started_at,
                  status_code=400 if response.get("s") == "error" else 200,
                  error_message=response.get("message", "") if response.get("s") == "error" else "")

    def _request(self, method: str, path: str, session, data=None) -> dict:
        # Use pooled keep-alive HTTP session; bound every call and invalidate revoked tokens immediately.
        try:
            response = http.request(
                method, self.API_URL + path, json=data,
                headers={"Authorization": f"{self.credential.client_id}:{session.access_token}", "version": "3"},
                timeout=(3, 8), allow_redirects=False,
            )
            if response.status_code == 401:
                self.invalidate_session(session)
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
            if payload.get("s") == "error" and payload.get("code") in self.AUTH_ERROR_CODES:
                self.invalidate_session(session)
            return payload
        except requests.RequestException as exc:
            if method == "GET":
                raise ValueError("FYERS account data is temporarily unavailable. Retry after the connection recovers.") from exc
            # requests.JSONDecodeError is also a ValueError. The dispatcher treats
            # ValueError as a definite rejection, which a malformed reply cannot prove.
            raise OrderResponseUnavailable("Broker response unavailable. Reconcile the order before retrying.") from exc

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
                tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(UTC)
        else:
            ordered_at = None
        # This raw documented OMS clock is retained by our socket's SDK mapper.
        event_epoch = row.get("brokerUpdateTime")
        event_at = datetime.fromtimestamp(event_epoch, UTC) if event_epoch else None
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
        quantity = as_integer(row["qty"])
        filled = as_integer(row.get("filledQty") or 0)
        average = as_decimal(row.get("tradedPrice") or 0)
        status, pending = fill_state(self.ORDER_STATUSES.get(status_code, OrderStatus.UNKNOWN) if status_code is not None else OrderStatus.UNKNOWN, quantity, filled, average)
        if not row.get("id") or not row.get("symbol"):
            raise ValueError("FYERS order report has no order reference or symbol.")
        return {
            "broker_order_id": str(row.get("id") or ""), "exchange_order_id": str(row.get("exchOrdId") or ""),
            "order_tag": clean_tag,
            "symbol": row["symbol"], "product_type": row.get("productType", ""), "side": self.ORDER_SIDES[row["side"]],
            "quantity": quantity, "filled_quantity": filled, "pending_quantity": pending,
            "avg_fill_price": average, "status": status,
            "rejection_reason": str(row.get("message") or ""), "broker_ordered_at": ordered_at.isoformat() if ordered_at else None,
            "broker_updated_at": event_at.isoformat() if event_at else None,
        }

    def get_orderbook(self) -> list[dict]:
        started_at = time.perf_counter()
        response = self._request("GET", "/orders", self.get_session())
        self._log_response("fyers.orderbook", {}, response, started_at)
        if response["s"] != "ok":
            raise ValueError(response["message"])
        return self.normalize_orderbook(response.get("orderBook") or [])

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
                net_quantity=as_integer(row["netQty"]),
            ))
        return positions

    def place_order(self, payload: dict, session) -> dict:
        self.validate_order(payload)
        if not re.fullmatch(r"[A-Za-z0-9]{1,30}", payload["order_tag"]):
            raise ValueError("FYERS order tags must contain 1 to 30 letters or digits.")
        fyers_type = self._FYERS_ORDER_TYPE_MAP[payload["order_type"]]
        request = {
            "symbol": payload["instrument"].sym_ticker,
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
        code = response.get("code")
        order_id = str(response.get("id") or "")
        status = OrderStatus.UNKNOWN
        if str(code) != "201":
            if response.get("s") == "ok" and order_id:
                status = OrderStatus.PLACED
            elif response.get("s") == "error" and not order_id:
                status = OrderStatus.REJECTED
        return {
            "broker_order_id": order_id,
            "status": status,
            "message": response.get("message", ""),
        }

    def cancel_order(self, broker_order_id: str, *, order_type: str = OrderType.MARKET) -> dict:
        started_at = time.perf_counter()
        response = self._request("DELETE", "/orders/sync", self.get_session(), {"id": broker_order_id})
        self._log_response("fyers.cancel_order", {"id": broker_order_id}, response, started_at)
        return {"broker_order_id": broker_order_id, "accepted": response.get("s") == "ok" and str(response.get("code")) != "201",
                "message": response.get("message", "")}

    def create_order_stream(self):
        from .order_stream import FyersOrderWebSocket
        return FyersOrderWebSocket(self)
