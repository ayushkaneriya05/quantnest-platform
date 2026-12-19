"""Development mode overrides (local workstation / Docker dev compose)."""
from .base import *  # noqa: F401, F403

SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
REST_AUTH = {**REST_AUTH, "JWT_AUTH_SECURE": False}  # noqa: F405
