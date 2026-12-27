"""Authenticated, user-scoped push streams with a shared heartbeat."""
import json

from users.websocket import AuthSessionConsumerMixin

try:
    from uvicorn.protocols.utils import ClientDisconnected
except ImportError:  # pragma: no cover
    ClientDisconnected = ()

try:
    from websockets.exceptions import ConnectionClosed
except ImportError:  # pragma: no cover
    ConnectionClosed = ()

_WS_DISCONNECT_ERRORS = (ConnectionClosed, ClientDisconnected)


class UserStream(AuthSessionConsumerMixin):
    unauthorized_code = 4003

    def __init__(self, *, group: str):
        super().__init__()
        self.group = group

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=self.unauthorized_code)
            return

        self.group_name = self.group.format(user.pk)
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        try:
            await self.accept()
        finally:
            if not self._auth_accepted:
                await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def disconnect(self, code):
        if self._auth_accepted:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            payload = json.loads(text_data)
        except ValueError:
            return
        if isinstance(payload, dict) and payload.get("type") == "ping":
            await self.send_json({"type": "pong"})

    async def send_json(self, message):
        try:
            await self.send(text_data=json.dumps(message))
        except _WS_DISCONNECT_ERRORS:
            return


class ExecutionUpdatesConsumer(UserStream):
    async def trading_update(self, event):
        message = event.get("message")
        if isinstance(message, dict):
            await self.send_json(message)


class BacktestProgressConsumer(UserStream):
    async def backtest_progress(self, event):
        if message := event.get("message"):
            await self.send_json(message)

    backtest_completed = backtest_progress
    backtest_error = backtest_progress


class ResearchConsumer(UserStream):
    unauthorized_code = 4401

    async def research_update(self, event):
        await self.send_json(event["data"])


class NotificationConsumer(UserStream):
    unauthorized_code = 4001

    async def connect(self):
        await super().connect()
        if self._auth_accepted:
            await self.send_json({"type": "connection_established", "message": "Connected to notifications"})

    async def send_notification(self, event):
        await self.send_json({"type": "notification", "data": event.get("notification", {})})
