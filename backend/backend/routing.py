"""WebSocket routes. Only the server chooses a user's channel group."""
from common.consumers import BacktestProgressConsumer, ExecutionUpdatesConsumer, NotificationConsumer, ResearchConsumer
from django.urls import path
from marketdata.consumers import MarketDataConsumer


def websocket_path(route: str, application):
    """Channels passes an ASGI application where Django expects an HTTP view."""
    return path(route, application)


websocket_urlpatterns = [
    websocket_path("ws/marketdata/", MarketDataConsumer.as_asgi()),
    websocket_path("ws/paper/", ExecutionUpdatesConsumer.as_asgi(group="user_{}_paper")),
    websocket_path("ws/live/", ExecutionUpdatesConsumer.as_asgi(group="user_{}_live")),
    websocket_path("ws/backtest/progress/", BacktestProgressConsumer.as_asgi(group="user_{}_backtest")),
    websocket_path("ws/notifications/", NotificationConsumer.as_asgi(group="user_notifications_{}")),
    websocket_path("ws/research/", ResearchConsumer.as_asgi(group="research_{}")),
]
