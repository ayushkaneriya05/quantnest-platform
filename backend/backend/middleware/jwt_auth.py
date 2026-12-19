from http.cookies import CookieError, SimpleCookie

from channels.db import database_sync_to_async
from django.contrib.auth.models import AnonymousUser
from users.configuration import auth_settings
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import TokenError

from users.authentication import SafeJWTAuthentication


class JWTAuthMiddleware:
    """WebSockets enforce the same user, password and session checks as REST."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        scope = dict(scope)
        scope["user"] = AnonymousUser()
        # HTTP/2 can deliver multiple cookie header entries; join all of them safely.
        raw_cookies = b"; ".join(
            value for key, value in scope.get("headers", []) if key.lower() == b"cookie"
        )
        cookies = SimpleCookie()
        if raw_cookies:
            try:
                cookies.load(raw_cookies.decode("latin-1"))
            except (CookieError, UnicodeDecodeError):
                cookies = SimpleCookie()
        cookie = cookies.get(auth_settings.JWT_AUTH_COOKIE)
        if cookie:
            try:
                token = SafeJWTAuthentication().get_validated_token(cookie.value.encode("utf-8"))
                scope["user"] = await database_sync_to_async(
                    SafeJWTAuthentication().get_user, thread_sensitive=False
                )(token)
                scope["auth_session_id"] = token["session_id"]
                scope["auth_expires_at"] = token["exp"]
                scope["auth_token"] = token
            except (TokenError, AuthenticationFailed, KeyError, UnicodeEncodeError):
                pass
        return await self.inner(scope, receive, send)
