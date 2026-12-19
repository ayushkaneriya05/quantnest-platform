"""Unified WebSocket consumer for Paper and Live execution streams."""
from __future__ import annotations

import json
import logging

from channels.generic.websocket import AsyncWebsocketConsumer

from users.websocket import AuthSessionConsumerMixin

logger = logging.getLogger(__name__)


class ExecutionUpdatesConsumer(AuthSessionConsumerMixin, AsyncWebsocketConsumer):
    """Shared authenticated user-scoped stream for execution updates + heartbeat ping/pong."""

    stream_suffix: str = ""
    stream_label: str = "execution"

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            logger.warning("Rejected unauthenticated WebSocket connection for %s", self.stream_label)
            await self.close(code=4003)
            return

        self.group_name = f"user_{user.id}_{self.stream_suffix}"
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        accepted = await self.accept()
        if accepted is False:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
            return
        logger.debug("User %s connected to %s WebSocket stream", user.id, self.stream_label)

    async def disconnect(self, code):
        if hasattr(self, "group_name"):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            payload = json.loads(text_data)
        except ValueError:
            return
        if isinstance(payload, dict) and payload.get("type") == "ping":
            await self.send(text_data=json.dumps({"type": "pong"}))

    async def trading_update(self, event):
        """Forward the execution event payload without altering its contract."""
        message = event.get("message")
        if isinstance(message, dict):
            await self.send(text_data=json.dumps(message))
