"""Session revocation and token expiry apply to every authenticated stream."""
import asyncio
import json
import logging
import time
from typing import Any, TypedDict, cast

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from common.observability import METRICS
from django.core.cache import cache
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import Token

from .authentication import SafeJWTAuthentication

logger = logging.getLogger(__name__)


WS_SESSION_CACHE_PREFIX = "ws:session:valid:"
WS_SESSION_CACHE_TTL_SECONDS = 30


def invalidate_ws_session_cache(session_ids) -> None:
    keys = [f"{WS_SESSION_CACHE_PREFIX}{sid}" for sid in session_ids if sid]
    if not keys:
        return
    try:
        cache.delete_many(keys)
    except Exception:
        logger.warning("Session cache invalidation failed", exc_info=True)


class SessionScope(TypedDict):
    auth_token: Token
    auth_expires_at: int
    auth_session_id: str


class AuthSessionConsumerMixin(AsyncWebsocketConsumer):
    async def __call__(self, *args, **kwargs):
        self.auth_group = None
        self.auth_expiry_task = None
        self._auth_accepted = False
        try:
            return await super().__call__(*args, **kwargs)
        finally:
            if self._auth_accepted:
                METRICS.gauge_inc("quantnest_ws_active_connections", -1.0)
            if self.auth_expiry_task:
                self.auth_expiry_task.cancel()
            if self.auth_group:
                await self.channel_layer.group_discard(self.auth_group, self.channel_name)

    async def accept(self, subprotocol=None, headers=None) -> Any:
        session_id = self.scope.get("auth_session_id")
        if not session_id:
            await self.close(code=4401)
            return False
        self.session_scope = cast(SessionScope, self.scope)
        self.auth_group = f"auth_session_{session_id}"
        await self.channel_layer.group_add(self.auth_group, self.channel_name)
        # Cover a revocation between middleware validation and joining the group.
        if not await self._session_is_valid():
            await self.close(code=4401)
            return False
        await super().accept(subprotocol=subprotocol, headers=headers)
        self._auth_accepted = True
        METRICS.gauge_inc("quantnest_ws_active_connections", 1.0)
        self.auth_expiry_task = asyncio.create_task(self._close_on_expiry())
        return True

    async def _session_is_valid(self) -> bool:
        return await database_sync_to_async(self._session_is_valid_sync, thread_sensitive=False)()

    def _session_is_valid_sync(self) -> bool:
        session_id = self.session_scope["auth_session_id"]
        token = self.session_scope["auth_token"]
        try:
            token.check_exp()
        except TokenError:
            return False
        cache_key = f"{WS_SESSION_CACHE_PREFIX}{session_id}"
        try:
            cached = cache.get(cache_key)
        except Exception:
            cached = None
        if cached is True:
            return True
        if cached is False:
            return False
        try:
            SafeJWTAuthentication().get_user(token)
        except (AuthenticationFailed, TokenError):
            valid = False
        else:
            valid = True
        remaining = max(1, int(self.session_scope["auth_expires_at"] - time.time()))
        try:
            cache.set(cache_key, valid, timeout=min(WS_SESSION_CACHE_TTL_SECONDS, remaining))
        except Exception:
            logger.debug("Session cache write failed", exc_info=True)
        return valid

    async def _close_on_expiry(self):
        await asyncio.sleep(max(0, self.session_scope["auth_expires_at"] - time.time()))
        await self.close(code=4001)

    async def auth_session_revoked(self, event):
        await self.send(text_data=json.dumps({"type": "auth.revoked", "session_id": self.session_scope["auth_session_id"]}))
        await self.close(code=4401)

    async def auth_credentials_changed(self, event):
        await self.close(code=4001)
