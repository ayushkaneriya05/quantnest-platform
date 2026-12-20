from common.validation import validate_data, validate_value
from typing import Any, cast
from rest_framework.request import Request
import hmac
import logging
import secrets
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.db.models.deletion import ProtectedError
from django.core import signing
from django.core.cache import cache
from django.utils.crypto import salted_hmac
from django.http import HttpResponseRedirect
from django.views.decorators.http import require_GET
from django.views.decorators.debug import sensitive_variables
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from common.pagination import StandardPagination
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from common.enums import NotificationType
from notifications.services import NotificationService

from .models import BrokerAPILog, BrokerChargeProfile, BrokerCredential, BrokerSession
from .serializers import (
    BrokerAPILogSerializer,
    BrokerChargeProfileSerializer,
    BrokerCredentialSerializer,
    BrokerConfigurationSerializer,
    BrokerFundsSnapshotSerializer,
    BrokerSessionSerializer,
)
from .services import BrokerService

logger = logging.getLogger(__name__)


def notify_broker_auth_failure(credential, reason):
    if credential is None:
        return
    NotificationService.notify(
        user=credential.user,
        type=NotificationType.WARNING,
        title=f"Broker authentication failed: {credential.broker_name}",
        message=f"{credential.label or credential.client_id}: {reason}",
        data={
            "broker_credential_id": str(credential.id),
            "broker_name": credential.broker_name,
            "module": "broker",
        },
    )


def broker_error_response(exc):
    return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)


def broker_json_response(payload, status_code=status.HTTP_200_OK):
    return Response(BrokerService.as_json_safe(payload), status=status_code)


OAUTH_COOKIE = "quantnest-broker-oauth"
OAUTH_SECONDS = 900


class BrokerSignInThrottle(UserRateThrottle):
    scope = "broker-sign-in"
    rate = "12/minute"


def _connection_version(credential):
    return salted_hmac("broker-app-version", f"{credential.client_id}:{credential.api_secret}:{credential.updated_at.isoformat()}").hexdigest()


def _oauth_response(response, *, clear_cookie=False):
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    if clear_cookie:
        response.delete_cookie(OAUTH_COOKIE, path="/api/v1/brokers/", samesite="Lax")
    return response


class BrokerCredentialViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BrokerCredentialSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> Any:
        return BrokerCredential.objects.filter(user=self.request.user).prefetch_related("sessions")

    @action(detail=False, methods=["post"])
    @sensitive_variables()
    def configure(self, request):
        serializer = BrokerConfigurationSerializer(data=request.data)
        data = validate_data(serializer)
        try:
            credential = BrokerService.configure_connection(
                request.user, data["broker_name"], data["client_id"], data.get("api_secret", ""),
                encrypted_config=data.get("encrypted_config"),
            )
        except ValueError as exc:
            return _oauth_response(broker_error_response(exc))
        return broker_json_response(self.get_serializer(credential).data)

    @action(detail=True, methods=["post"])
    def disconnect(self, request, pk=None):
        try:
            credential = BrokerService.disconnect_credential(self.get_object())
        except ValueError as exc:
            return broker_error_response(exc)
        return Response(self.get_serializer(credential).data)

    @action(detail=True, methods=["get"])
    def profile(self, request, pk=None):
        try:
            return broker_json_response(BrokerService.get_profile(self.get_object()))
        except ValueError as exc:
            return broker_error_response(exc)
        except RuntimeError as exc:
            return broker_error_response(exc)

    @action(detail=True, methods=["get"])
    def funds(self, request, pk=None):
        try:
            return broker_json_response(BrokerService.get_funds(self.get_object()))
        except ValueError as exc:
            return broker_error_response(exc)
        except RuntimeError as exc:
            return broker_error_response(exc)

    @action(detail=True, methods=["get"], url_path="funds-summary")
    def funds_summary(self, request, pk=None):
        try:
            credential = self.get_object()
            payload = BrokerService.get_funds(credential)
            snapshot = BrokerService.record_funds_snapshot(credential, payload)
            return broker_json_response(BrokerFundsSnapshotSerializer(snapshot).data)
        except ValueError as exc:
            return broker_error_response(exc)
        except RuntimeError as exc:
            return broker_error_response(exc)

    @action(detail=True, methods=["get"])
    def orderbook(self, request, pk=None):
        try:
            return broker_json_response(BrokerService.get_orderbook(self.get_object()))
        except ValueError as exc:
            return broker_error_response(exc)
        except RuntimeError as exc:
            return broker_error_response(exc)

    @action(detail=False, methods=["get"])
    def active(self, request):
        credential = self.get_queryset().filter(is_active=True).first()
        if not credential:
            return broker_json_response({})
        return broker_json_response(self.get_serializer(credential).data)

    @action(detail=False, methods=["get"])
    def catalog(self, request):
        return broker_json_response(BrokerService.get_broker_catalog(request.user))

    @action(detail=True, methods=["post"], throttle_classes=[BrokerSignInThrottle])
    @sensitive_variables()
    def connect(self, request, pk=None):
        credential = self.get_object()
        try:
            adapter = BrokerService.get_adapter(credential)
            if adapter.capabilities.auth_type == "TOTP_MPIN":
                if not request.data:
                    return _oauth_response(broker_json_response({"auth_type": "TOTP_MPIN"}))
                data = validate_data(adapter.otp_serializer(data=request.data))
                session = BrokerService.connect_with_otp(credential, data)
                return _oauth_response(broker_json_response({
                    "connected": True, "session_expires_at": session.token_expiry,
                }))
            details = adapter.connection_details()
            state = signing.dumps({
                "credential_id": credential.pk, "user_id": request.user.pk,
                "nonce": secrets.token_urlsafe(24), "version": _connection_version(credential),
            }, salt="broker-oauth-state")
            response = broker_json_response({"auth_url": BrokerService.generate_auth_url(credential, state)})
            response.set_cookie(
                OAUTH_COOKIE, state, max_age=OAUTH_SECONDS,
                secure=urlsplit(details["redirect_uri"]).scheme == "https",
                httponly=True, samesite="Lax", path="/api/v1/brokers/",
            )
            return _oauth_response(response)
        except ValueError as exc:
            return _oauth_response(broker_error_response(exc))


class BrokerSessionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BrokerSessionSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        return BrokerSession.objects.filter(credential__user=self.request.user).select_related("credential")




class BrokerAPILogViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    serializer_class = BrokerAPILogSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_serializer_class(self) -> Any:
        if self.action == 'list':
            from .serializers import BrokerAPILogListSerializer
            return BrokerAPILogListSerializer
        return BrokerAPILogSerializer

    def get_queryset(self) -> Any:
        queryset = BrokerAPILog.objects.filter(credential__user=self.request.user).select_related("credential")

        status_code = self.request.query_params.get("status_code")
        if status_code:
            from rest_framework.fields import IntegerField
            status_code = cast(int, validate_value(IntegerField(min_value=0, max_value=599), status_code))
            queryset = queryset.filter(status_code=status_code)

        endpoint = self.request.query_params.get("endpoint")
        if endpoint:
            queryset = queryset.filter(endpoint__icontains=endpoint)

        broker = self.request.query_params.get("broker")
        if broker:
            queryset = queryset.filter(credential__broker_name=broker)

        if self.action == "list":
            queryset = queryset.defer("request_data", "response_data")
        return queryset.order_by("-created_at", "-pk")


@require_GET
def broker_oauth_callback(request, broker_name: str = "FYERS"):
    """Broker-neutral OAuth callback dispatching to any registered broker adapter without holding DB locks across HTTP."""
    canonical = (broker_name or "FYERS").strip().upper()
    redirect_url = f"{settings.FRONTEND_URL.rstrip('/')}/brokers"
    credential = None
    try:
        state = request.GET.get("state", "")
        cookie = request.COOKIES.get(OAUTH_COOKIE, "")
        if not state or not cookie or not hmac.compare_digest(state.encode(), cookie.encode()):
            raise ValueError("Sign-in verification is missing. Start Connect again on the configured hostname in the same browser.")
        payload = signing.loads(state, salt="broker-oauth-state", max_age=OAUTH_SECONDS)
        # Validate credential ownership and consume one-time nonce BEFORE external HTTP exchange (no select_for_update across HTTP).
        credential = BrokerCredential.objects.select_related("user").get(
            pk=payload["credential_id"], user_id=payload["user_id"], broker_name=canonical, user__is_active=True,
        )
        if not hmac.compare_digest(payload["version"], _connection_version(credential)):
            raise ValueError("The saved app credentials changed. Start Connect again.")
        if not cache.add("broker-oauth-used:" + payload["nonce"], True, timeout=OAUTH_SECONDS):
            raise ValueError("This sign-in has already been used. Start Connect again.")
        BrokerService.exchange_auth_callback(credential, request.GET)
        params = {"broker": canonical, "status": "connected"}
    except Exception as exc:
        logger.warning("%s broker authorization failed credential=%s error=%s",
                       canonical, credential.pk if credential else None, type(exc).__name__)
        message = str(exc) if isinstance(exc, ValueError) else "Broker sign-in could not complete. Start Connect again."
        try:
            notify_broker_auth_failure(credential, message)
        except Exception:
            logger.exception("Could not record broker authorization failure")
        params = {"broker": canonical, "status": "failed", "message": message}
    return _oauth_response(HttpResponseRedirect(f"{redirect_url}?{urlencode(params)}"), clear_cookie=True)


fyers_broker_callback = broker_oauth_callback


class BrokerChargeProfileViewSet(viewsets.ModelViewSet):
    """User-owned simulation charge profiles with a set-default action."""
    serializer_class = BrokerChargeProfileSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self) -> Any:
        return BrokerChargeProfile.objects.filter(user=self.request.user)

    @action(detail=False, methods=['get'], url_path='defaults')
    def defaults(self, request):
        """The editor and account provisioning use the same backend defaults."""
        from .charge_rates import MARKET_LABELS, RATE_LABELS
        return Response({
            'profile': self.get_serializer(BrokerChargeProfile(name='')).data,
            'labels': RATE_LABELS,
            'markets': MARKET_LABELS,
            'basis': 'FYERS Standard · verified 25 November 2026',
        })

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError as exc:
            raise ValidationError({'detail': exc.args[0]}) from exc

    @action(detail=True, methods=['post'], url_path='set-default')
    def set_default(self, request, pk=None):
        """Set this profile as the user's default, unsetting others."""
        profile = self.get_object()
        profile.set_default()
        return Response(self.get_serializer(profile).data)
