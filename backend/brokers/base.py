"""Broker-neutral adapter contract, session lifecycle and API logging."""
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from django.core.cache import cache
from django.utils import timezone

from common.enums import NotificationType, OrderType, Side
from notifications.services import NotificationService
from .dto import BrokerCapabilities, BrokerPosition, BrokerTrade
from .models import BrokerSession

if TYPE_CHECKING:
    from .base_websocket import BaseBrokerWebSocket


BROKER_SESSION_EXPIRED_CACHE_KEY = "broker_session_expired_notification_{credential_id}"
_SESSION_TOUCH_INTERVAL = timedelta(minutes=5)


def notify_broker_session_expired(credential):
    cache_key = BROKER_SESSION_EXPIRED_CACHE_KEY.format(credential_id=credential.pk)
    if cache.get(cache_key):
        return
    NotificationService.notify(
        user=credential.user,
        message=f"Reconnect {credential.label} to continue live trading.",
        type=NotificationType.CRITICAL,
        title=f"{credential.broker_name} session expired: {credential.label}",
        data={"broker_credential_id": str(credential.pk), "broker_name": credential.broker_name, "module": "broker"},
        dedupe_key=f"broker-session-expired:{credential.pk}",
    )
    cache.set(cache_key, True, 3600)


class BaseBrokerAdapter(ABC):
    """Implement vendor payloads in a subclass; return canonical QuantNest dictionaries/DTOs."""

    broker_name: str
    display_name: str
    configuration_serializer: type
    otp_serializer: type
    capabilities: BrokerCapabilities = BrokerCapabilities()

    def __init__(self, credential):
        self.credential = credential

    @staticmethod
    def json_safe(value):
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, dict):
            return {key: BaseBrokerAdapter.json_safe(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [BaseBrokerAdapter.json_safe(item) for item in value]
        return value

    def _log(self, endpoint, request_data, response_data, *, started_at, status_code=200, error_message=""):
        from .audit_writer import enqueue_broker_api_log

        enqueue_broker_api_log(
            credential_id=self.credential.pk if self.credential else None,
            endpoint=endpoint,
            request_data=self.json_safe(request_data),
            response_data=self.json_safe(response_data),
            latency_ms=max(int((time.perf_counter() - started_at) * 1000), 0),
            status_code=status_code,
            error_message=error_message,
        )

    def invalidate_session(self, session):
        if session.pk and BrokerSession.objects.filter(pk=session.pk, is_valid=True).update(is_valid=False):
            session.is_valid = False
            notify_broker_session_expired(self.credential)

    def get_session(self) -> BrokerSession:
        now = timezone.now()
        session = self.credential.sessions.filter(is_valid=True).order_by("-created_at").first()
        if session and session.token_expiry > now:
            # Throttle last_used_at DB writes to avoid adding write latency on every order placement.
            if session.last_used_at is None or now - session.last_used_at >= _SESSION_TOUCH_INTERVAL:
                BrokerSession.objects.filter(pk=session.pk).update(last_used_at=now, updated_at=now)
                session.last_used_at = now
            return session
        if session:
            session.is_valid = False
            session.save(update_fields=["is_valid", "updated_at"])
            notify_broker_session_expired(self.credential)
        raise ValueError("Reconnect this broker account before using live trading.")

    def validate_order(self, payload: dict) -> None:
        supported = self.capabilities.supported_order_types
        order_type = payload.get("order_type")
        if order_type not in supported:
            raise ValueError(
                f"{self.display_name} supports order types: {', '.join(sorted(supported))} (got {order_type})."
            )
        if payload.get("side") not in {Side.BUY, Side.SELL} or int(payload.get("quantity", 0)) <= 0:
            raise ValueError("A broker order requires BUY/SELL and a positive quantity.")
        if order_type in {OrderType.LIMIT, OrderType.STOP_LIMIT} and payload.get("limit_price") is None:
            raise ValueError(f"{order_type} orders require a limit_price.")
        if order_type in {OrderType.STOP_MARKET, OrderType.STOP_LIMIT} and payload.get("trigger_price") is None:
            raise ValueError(f"{order_type} orders require a trigger_price.")

    def exchange_auth_callback(self, params: Mapping[str, str]) -> BrokerSession:
        """Default OAuth callback extractor; override for brokers with custom token params."""
        code_param = self.capabilities.callback_code_param
        auth_code = params.get(code_param)
        if not auth_code:
            raise ValueError(f"{self.display_name} sign-in did not return '{code_param}'. Start Connect again.")
        return self.exchange_auth_code(auth_code)

    def prepare_strategy(self, snapshot: dict, session: BrokerSession) -> None:
        """Prepare any provider-specific order routes before admitting live execution."""
        return None

    def validate_strategy_markets(self, markets) -> None:
        """Verify exchange and segment support without calling the broker."""
        return None

    def warm_order_routes(self, markets, session: BrokerSession) -> None:
        """Load provider routing data outside the order path when available."""
        return None

    def matches_order_instrument(self, instrument, observation, *, known_order: bool) -> bool:
        symbol = observation.get("symbol")
        return not symbol or symbol == instrument.sym_ticker

    def get_positions(self) -> list[BrokerPosition]:
        """Return current broker net positions for drift reconciliation."""
        return []

    def get_tradebook(self) -> list[BrokerTrade]:
        """Return executed broker fills for reconciliation."""
        return []

    def modify_order(self, broker_order_id: str, changes: dict) -> dict:
        raise NotImplementedError(f"{self.display_name} does not support live order modification.")

    def generate_auth_url(self, state: str) -> str:
        raise ValueError(f"{self.display_name} does not use a redirect to sign in.")

    def exchange_otp(self, params: Mapping[str, str]) -> BrokerSession:
        raise ValueError(f"{self.display_name} does not use in-app sign-in.")

    @staticmethod
    @abstractmethod
    def connection_details() -> dict: ...

    def exchange_auth_code(self, auth_code: str) -> BrokerSession:
        """Return an unsaved candidate. Only the service may activate it after verification."""
        raise ValueError(f"{self.display_name} does not use an authorization code.")

    @abstractmethod
    def get_profile(self, *, session: BrokerSession | None = None) -> dict: ...

    @abstractmethod
    def get_funds(self) -> dict: ...

    @abstractmethod
    def get_orderbook(self) -> list[dict]: ...

    @abstractmethod
    def place_order(self, payload: dict, session) -> dict: ...

    @abstractmethod
    def cancel_order(self, broker_order_id: str) -> dict: ...

    @abstractmethod
    def create_order_stream(self) -> 'BaseBrokerWebSocket': ...
