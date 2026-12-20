"""Kotak Neo interactive order stream, supervised by the live connection manager."""
import json
import logging
from decimal import InvalidOperation
from threading import Thread, current_thread

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from ..base_websocket import BaseBrokerWebSocket
from .kotak_instruments import vendor_url

logger = logging.getLogger(__name__)
transport_logger = logging.getLogger("quantnest.kotak_websocket.transport")
transport_logger.setLevel(logging.WARNING)


class KotakOrderWebSocket(BaseBrokerWebSocket):
    def __init__(self, adapter):
        super().__init__(adapter)
        self._socket = None
        self._reader = None

    @property
    def is_healthy(self):
        return self.is_connected and self.is_subscribed and self._reader is not None and self._reader.is_alive()

    def connect(self):
        session = self.adapter.get_session()
        self.auth_session_id = session.pk
        state = session.connection_state
        vendor_url(state["ws_url"], schemes=("wss",))
        try:
            self._socket = connect(state["ws_url"], open_timeout=5, close_timeout=1,
                                   ping_interval=20, ping_timeout=20, max_size=1024 * 1024,
                                   logger=transport_logger)
            self._socket.send(f"{{type:cn,Authorization:{session.access_token},Sid:{state['sid']},src:WEB}}")
            reply = json.loads(self._socket.recv(timeout=5))
            if not isinstance(reply, dict) or reply.get("type") != "cn" or reply.get("ak") != "ok":
                raise ValueError("Kotak Neo order stream refused authentication.")
            self.is_connected = True
            self.subscribe()
            self._reader = Thread(target=self._read, args=(self._socket,),
                                  name=f"kotak-order-stream-{session.credential_id}", daemon=True)
            self._reader.start()
        except (OSError, TypeError, ValueError, WebSocketException):
            self.disconnect()
            raise ValueError("Could not connect to the Kotak Neo order stream.") from None

    def subscribe(self):
        # The broker automatically sends orders and positions after accepting the connection.
        self.is_subscribed = self.is_connected

    def _read(self, socket):
        try:
            for frame in socket:
                try:
                    event = json.loads(frame)
                    if isinstance(event, dict) and event.get("type") == "order" and isinstance(event.get("data"), dict):
                        self._emit_order_update(self.adapter.normalize_order(event["data"]))
                except (TypeError, ValueError, InvalidOperation):
                    logger.debug("Skipping unusable Kotak Neo order stream message.")
        except (OSError, WebSocketException):
            logger.info("Kotak Neo order stream disconnected credential=%s", self.credential.pk)
        finally:
            self.is_connected = self.is_subscribed = False

    def disconnect(self):
        self.is_connected = self.is_subscribed = False
        socket, self._socket = self._socket, None
        if socket:
            try:
                socket.close()
            except (OSError, WebSocketException):
                pass
        reader, self._reader = self._reader, None
        if reader and reader != current_thread() and reader.is_alive():
            reader.join(timeout=1)
