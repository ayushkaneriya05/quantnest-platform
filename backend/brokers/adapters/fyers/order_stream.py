"""FYERS order-only stream using the same normalization as REST."""
import logging
from collections.abc import Callable
from typing import cast

from django.conf import settings
from fyers_apiv3.FyersWebsocket import order_ws

from ...base_websocket import BaseBrokerWebSocket

logger = logging.getLogger(__name__)


class FyersOrderWebSocket(BaseBrokerWebSocket):
    def __init__(self, adapter):
        super().__init__(adapter)
        self.socket = None
        self._transport_epoch = object()
        self._subscribed = False

    def _has_open_transport(self) -> bool:
        if self.socket is None:
            return False
        ws_obj = getattr(self.socket, "_FyersOrderSocket__ws_object", None)
        if ws_obj is None:
            return False
        sock = getattr(ws_obj, "sock", None)
        return bool(sock is not None and getattr(sock, "connected", True))

    @property
    def is_healthy(self) -> bool:
        return self._subscribed and self._has_open_transport()

    def connect(self) -> None:
        self.disconnect()
        epoch = self._transport_epoch = object()
        session = self.adapter.get_session()
        self.auth_session_id = session.pk
        log_dir = settings.BASE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        create_socket = cast(Callable[..., order_ws.FyersOrderSocket], order_ws.FyersOrderSocket)
        self.socket = create_socket(
            access_token=f"{self.credential.client_id}:{session.access_token}",
            log_path=str(log_dir),
            on_orders=lambda msg: self._on_order_message(msg) if self._transport_epoch is epoch else None,
            on_connect=lambda: self._on_connect() if self._transport_epoch is epoch else None,
            on_close=lambda msg: self._on_close(msg) if self._transport_epoch is epoch else None,
            on_error=lambda msg: self._on_error(msg, session) if self._transport_epoch is epoch else None,
            reconnect=False,  # The supervised manager owns retries and authentication.
        )
        # The pinned SDK drops this broker event clock from its default parsed row.
        self.socket.order_mapper["update_time_epoch_oms"] = "brokerUpdateTime"
        self.socket.connect()

    def disconnect(self) -> None:
        self._transport_epoch = object()
        self._subscribed = False
        self.auth_session_id = None
        socket, self.socket = self.socket, None
        if socket is None:
            return
        try:
            socket.close_connection()
        except AttributeError:
            logger.debug("FYERS order socket closed during startup credential=%s", self.credential.pk)
    def _on_connect(self):
        # FyersOrderSocket.connect() sleeps 2s and calls on_connect unconditionally even if handshake failed or lagged.
        if self.socket is not None and self._has_open_transport():
            self.socket.subscribe(data_type="OnOrders")
            self._subscribed = True

    def _on_close(self, message):
        self._subscribed = False

    def _on_error(self, message, session):
        self._subscribed = False
        if isinstance(message, dict) and message.get("code") in self.adapter.AUTH_ERROR_CODES:
            self.adapter.invalidate_session(session)
        else:
            logger.warning("FYERS order socket error credential=%s", self.credential.pk)

    def _on_order_message(self, message: dict) -> None:
        if message.get("s") == "ok" and message.get("orders"):
            try:
                self._emit_order_update(self.adapter.normalize_order(message["orders"]))
            except (KeyError, TypeError, ValueError, ArithmeticError, OSError):
                logger.warning("Invalid FYERS order update credential=%s", self.credential.pk)
