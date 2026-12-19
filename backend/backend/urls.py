"""QuantNest API, administrator and health routes."""
from django.contrib import admin
from django.urls import path, include
from .health import health_check, liveness_check, metrics_view, readiness_check
from common.openapi import openapi_schema_view
from commercial.views import get_public_catalog
from customer_support.views import EnquiryView


urlpatterns = [
    path("api/v1/public/catalog/", get_public_catalog),
    path("api/v1/public/enquiries/", EnquiryView.as_view()),
    path("api/v1/billing/", include("commercial.urls")),
    path("api/v1/support/", include("customer_support.urls")),
    path("admin/", admin.site.urls),
    path("api/v1/users/", include("users.urls")),
    path("health/", health_check, name="health_check"),
    path("health/live/", liveness_check, name="liveness_check"),
    path("health/ready/", readiness_check, name="readiness_check"),
    path("livez", liveness_check, name="livez"),
    path("readyz", readiness_check, name="readyz"),
    path("metrics/", metrics_view, name="prometheus_metrics"),
    path("api/schema/", openapi_schema_view, name="openapi_schema"),
    path("api/v1/market/", include("marketdata.urls")), 
    path("api/v1/trading/", include("trading.urls")),
    path("api/v1/common/", include("common.urls")),
    path("api/v1/strategies/", include("strategies.urls")),
    path("api/v1/instruments/", include("instruments.urls")),
    path("api/v1/backtest/", include("backtesting.urls")),
    path("api/v1/paper/", include("paper_trading.urls")),
    path("api/v1/brokers/", include("brokers.urls")),
    path("api/v1/live/", include("live_trading.urls")),
    path("api/v1/analytics/", include("analytics.urls")),
    path("api/v1/journal/", include("trade_journal.urls")),
    path("api/v1/notifications/", include("notifications.urls")),
    path("api/v1/research/", include("research.urls")),
    path("api/v1/audit/", include("audit.urls")),
]

from django.conf import settings
from django.conf.urls.static import static

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
