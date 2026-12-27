"""SmartAPI order stream authentication and reports."""
import json

from ...base_websocket import ThreadedOrderWebSocket

URL = "wss://tns.angelone.in/smart-order-update"


class AngelOrderWebSocket(ThreadedOrderWebSocket):
    ping_interval = 10

    def connection(self, session):
        return URL, {
            "Authorization": f"Bearer {session.access_token}",
            "x-api-key": self.credential.api_secret,
            "x-client-code": self.credential.client_id,
            "x-feed-token": session.connection_state["feed_token"],
        }

    def authenticate(self, socket, session):
        event = json.loads(socket.recv(timeout=5))
        if (not isinstance(event, dict) or event.get("order-status") != "AB00" or str(event.get("status-code")) != "200"
                or str(event.get("user-id") or "").upper() != self.credential.client_id):
            raise ValueError("Angel One did not confirm the order stream account.")

    def order_event(self, message, session):
        if message.get("order-status") == "AB00":
            return None
        account = str(message.get("user-id") or "").upper()
        if account and account != self.credential.client_id:
            return None
        row = message.get("orderData")
        return self.adapter.normalize_order(row, stream_status=message.get("order-status", "")) if isinstance(row, dict) else None
