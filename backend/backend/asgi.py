import os

from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import OriginValidator
from django.conf import settings
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backend.settings")
# Initialize the app registry before importing model-backed consumers.
django_asgi_app = get_asgi_application()

def websocket_application():
    from .middleware.ingress import TrustedWebSocketIngress
    from .middleware.jwt_auth import JWTAuthMiddleware
    from .routing import websocket_urlpatterns

    router = JWTAuthMiddleware(URLRouter(websocket_urlpatterns))
    return TrustedWebSocketIngress(OriginValidator(router, settings.CORS_ALLOWED_ORIGINS))


application = ProtocolTypeRouter({
    "http": django_asgi_app,
    "websocket": websocket_application(),
})
