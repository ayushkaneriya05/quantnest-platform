"""Minimal contract for broker order streams."""
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from threading import Thread, current_thread

from django.views.decorators.debug import sensitive_variables
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

logger = logging.getLogger(__name__)


class BaseBrokerWebSocket(ABC):
    def __init__(self, adapter):
        self.adapter = adapter
        self.credential = adapter.credential
        self.auth_session_id = None
        self.order_callbacks = []

    @abstractmethod
    def connect(self) -> None:
        pass

    @abstractmethod
    def disconnect(self) -> None:
        pass

    @property
    @abstractmethod
    def is_healthy(self) -> bool: ...

    def on_order_update(self, callback: Callable[[dict], None]) -> None:
        self.order_callbacks.append(callback)

    def _emit_order_update(self, order: dict) -> None:
        for callback in self.order_callbacks:
            try:
                callback(order)
            except Exception:
                logger.exception("Broker order callback failed")


class ThreadedOrderWebSocket(BaseBrokerWebSocket):
    """Own the lifecycle for brokers with a native JSON order stream."""

    ping_interval = 20
    ping_timeout = 15

    def __init__(self, adapter):
        super().__init__(adapter)
        self._socket = None
        self._reader = None
        self._transport_logger = logging.getLogger(f"quantnest.broker.transport.{adapter.broker_name.lower()}")
        # Transport debug logs can expose authorization headers or URL query tokens.
        self._transport_logger.disabled = True

    @property
    def is_healthy(self):
        return self._socket is not None and self._reader is not None and self._reader.is_alive()

    @abstractmethod
    def connection(self, session) -> tuple[str, dict]: ...

    def authenticate(self, socket, session) -> None:
        """Check the handshake when the broker requires an application acknowledgement."""

    @abstractmethod
    def order_event(self, message, session) -> dict | None: ...

    @sensitive_variables()
    def connect(self):
        self.disconnect()
        session = self.adapter.get_session()
        try:
            url, headers = self.connection(session)
            socket = self._socket = connect(
                url, additional_headers=headers, open_timeout=5, close_timeout=1,
                ping_interval=self.ping_interval, ping_timeout=self.ping_timeout,
                max_size=1024 * 1024, logger=self._transport_logger,
            )
            self.authenticate(socket, session)
            self.auth_session_id = session.pk
            self._reader = Thread(target=self._read, args=(socket, session), daemon=True,
                                  name=f"{self.adapter.broker_name.lower()}-order-stream-{session.credential_id}")
            self._reader.start()
        except (OSError, KeyError, TypeError, ValueError, WebSocketException):
            self.disconnect()
            # A stream rejection can be independent of the account's REST permissions.
            raise ValueError(f"Could not connect to the {self.adapter.display_name} order stream. REST reconciliation remains available.") from None

    def _read(self, socket, session):
        try:
            for frame in socket:
                try:
                    message = json.loads(frame)
                    if isinstance(message, dict) and (order := self.order_event(message, session)) is not None:
                        self._emit_order_update(order)
                except (KeyError, TypeError, ValueError, ArithmeticError, OSError):
                    logger.debug("Skipping invalid order stream message broker=%s credential=%s",
                                 self.adapter.broker_name, self.credential.pk)
        except (OSError, WebSocketException):
            logger.info("Order stream disconnected broker=%s credential=%s", self.adapter.broker_name, self.credential.pk)
        finally:
            if socket is self._socket:
                self.auth_session_id = None

    def disconnect(self):
        self.auth_session_id = None
        socket, self._socket = self._socket, None
        if socket is not None:
            try:
                socket.close()
            except (OSError, WebSocketException):
                pass
        reader, self._reader = self._reader, None
        if reader is not None and reader != current_thread() and reader.is_alive():
            reader.join(timeout=1)
