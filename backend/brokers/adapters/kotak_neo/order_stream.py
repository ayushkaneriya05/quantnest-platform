"""Kotak Neo order stream authentication and reports."""
import json

from ...base_websocket import ThreadedOrderWebSocket
from .instruments import vendor_url


class KotakOrderWebSocket(ThreadedOrderWebSocket):
    ping_timeout = 20

    def connection(self, session):
        url = session.connection_state["ws_url"]
        vendor_url(url, schemes=("wss",))
        return url, {}

    def authenticate(self, socket, session):
        # Kotak requires this raw text frame after the WebSocket upgrade.
        socket.send(f"{{type:cn,Authorization:{session.access_token},Sid:{session.connection_state['sid']},src:WEB}}")
        reply = json.loads(socket.recv(timeout=5))
        if not isinstance(reply, dict) or reply.get("type") != "cn" or reply.get("ak") != "ok":
            raise ValueError("Kotak Neo order stream refused authentication.")

    def order_event(self, message, session):
        row = message.get("data")
        return self.adapter.normalize_order(row) if message.get("type") == "order" and isinstance(row, dict) else None
