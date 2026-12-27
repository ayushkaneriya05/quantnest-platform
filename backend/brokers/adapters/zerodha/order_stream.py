"""Kite order updates on the authenticated account stream."""
from urllib.parse import urlencode

from ...base_websocket import ThreadedOrderWebSocket


class ZerodhaOrderWebSocket(ThreadedOrderWebSocket):
    def connection(self, session):
        query = urlencode({"api_key": self.credential.client_id, "access_token": session.access_token})
        return f"wss://ws.kite.trade?{query}", {}

    def order_event(self, message, session):
        row = message.get("data")
        if message.get("type") != "order" or not isinstance(row, dict):
            return None
        if row.get("user_id") and row["user_id"] != session.connection_state["user_id"]:
            return None
        return self.adapter.normalize_order(row)
