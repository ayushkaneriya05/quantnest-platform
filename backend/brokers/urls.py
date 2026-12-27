from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    BrokerAPILogViewSet,
    BrokerChargeProfileViewSet,
    BrokerCredentialViewSet,
    BrokerSessionViewSet,
    broker_oauth_callback,
)

router = DefaultRouter()
router.register(r"credentials", BrokerCredentialViewSet, basename="broker-credential")
router.register(r"sessions", BrokerSessionViewSet, basename="broker-session")
router.register(r"logs", BrokerAPILogViewSet, basename="broker-api-log")
router.register(r"charge-profiles", BrokerChargeProfileViewSet, basename="charge-profiles")

urlpatterns = [
    path("credentials/<str:broker_name>/callback/", broker_oauth_callback, name="broker_oauth_callback"),
    path("", include(router.urls)),
]
