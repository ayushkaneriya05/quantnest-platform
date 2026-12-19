"""Common account, session and ledger operations over registered broker adapters."""
import logging

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from common.enums import NotificationType
from notifications.services import NotificationService
from .base import BROKER_SESSION_EXPIRED_CACHE_KEY, BaseBrokerAdapter
from .models import BrokerCredential, BrokerFundsSnapshot
from .registry import broker_catalog_metadata, get_broker_adapter_class, list_brokers

logger = logging.getLogger(__name__)


class BrokerService:
    @staticmethod
    def get_profile(credential):
        return BrokerService.get_adapter(credential).get_profile()

    @staticmethod
    def get_funds(credential):
        return BrokerService.get_adapter(credential).get_funds()

    @staticmethod
    def get_orderbook(credential):
        """Adapters return a list of normalized order dictionaries."""
        return BrokerService.get_adapter(credential).get_orderbook()

    @staticmethod
    def get_positions(credential):
        return BrokerService.get_adapter(credential).get_positions()

    @staticmethod
    def get_tradebook(credential):
        return BrokerService.get_adapter(credential).get_tradebook()

    @staticmethod
    def place_order(credential, payload, broker_session=None):
        broker_session = broker_session or BrokerService.ensure_session(credential)
        adapter = BrokerService.get_adapter(credential)
        return adapter.place_order(payload, session=broker_session)


    @staticmethod
    def cancel_order(credential, broker_order_id):
        return BrokerService.get_adapter(credential).cancel_order(broker_order_id)


    @staticmethod
    def record_funds_snapshot(credential, funds):
        """Persist the canonical funds shape returned by every broker adapter."""
        return BrokerFundsSnapshot.objects.create(
            credential=credential,
            **{field: funds[field] for field in (
                "cash_balance", "available_margin", "used_margin", "collateral",
                "withdrawable_balance", "net_equity", "realized_pnl", "unrealized_pnl")},
            raw_payload=BrokerService.as_json_safe(funds["raw_payload"]),
            snapshot_time=timezone.now(),
        )

    @staticmethod
    def as_json_safe(value):
        return BaseBrokerAdapter.json_safe(value)

    @staticmethod
    def get_broker_catalog(user):
        credentials = {
            item.broker_name: item
            for item in BrokerCredential.objects.filter(user=user).prefetch_related("sessions").order_by("updated_at", "pk")
        }
        catalog_meta = broker_catalog_metadata()
        regs = list_brokers()
        catalog = []
        now = timezone.now()
        for broker_name, config in catalog_meta.items():
            credential = credentials.get(broker_name)
            latest_session = None
            latest_session_any = None
            if credential:
                sessions = list(credential.sessions.all())
                latest_session_any = sessions[0] if sessions else None
                # Pure read-only GET: never mutate BrokerSession rows inside a GET endpoint.
                latest_session = next((s for s in sessions if s.is_valid and s.token_expiry > now), None)
            reg = regs.get(broker_name)
            adapter_cls = reg.adapter_class if reg is not None else None
            catalog.append(
                {
                    **config,
                    "configured": bool(credential and credential.client_id and credential.api_secret),
                    "client_id": credential.client_id if credential else "",
                    "connection": adapter_cls.connection_details() if adapter_cls is not None else {},
                    "credential_id": credential.id if credential else None,
                    "label": credential.label if credential else config["display_name"],
                    "account_name": (
                        (credential.permissions or {}).get("account_name")
                        if credential
                        else ""
                    ),
                    "account_reference": (
                        (credential.permissions or {}).get("account_reference")
                        if credential
                        else ""
                    ),
                    "is_verified": bool(credential.is_verified) if credential else False,
                    "is_active": bool(credential.is_active) if credential else False,
                    "last_verified_at": (
                        credential.last_verified_at.isoformat()
                        if credential and credential.last_verified_at
                        else None
                    ),
                    "session_valid": bool(latest_session and latest_session.token_expiry > now),
                    "session_expired": bool(
                        latest_session_any
                        and latest_session_any.token_expiry
                        and latest_session_any.token_expiry <= now
                    ),
                    "session_expires_at": (
                        latest_session.token_expiry.isoformat()
                        if latest_session and latest_session.token_expiry
                        else None
                    ),
                }
            )
        return catalog


    @staticmethod
    def get_adapter(credential):
        adapter_cls = get_broker_adapter_class(credential.broker_name)
        return adapter_cls(credential)

    @staticmethod
    @transaction.atomic
    def configure_connection(user, broker_name: str, client_id: str, api_secret: str, *, credential_id: int | None = None):
        """Save the owner's app. Supports multiple credentials per broker via client_id/credential_id."""
        adapter_class = get_broker_adapter_class(broker_name)
        get_user_model().objects.select_for_update().get(pk=user.pk)
        qs = BrokerCredential.objects.select_for_update().filter(user=user, broker_name=broker_name)
        credential = (
            qs.filter(pk=credential_id).first()
            if credential_id is not None
            else qs.filter(client_id=client_id).first() or qs.first()
        )
        if credential is None:
            if credential_id is not None:
                raise ValueError("The selected broker connection is unavailable.")
            if not api_secret:
                raise ValueError("Enter the App Secret for your individual broker app.")
            return BrokerCredential.objects.create(
                user=user, broker_name=broker_name, client_id=client_id, api_secret=api_secret,
                label=f"{adapter_class.display_name} Account", is_active=False, is_verified=False,
            )
        changed_app = credential.client_id != client_id
        if changed_app and not api_secret:
            raise ValueError("Enter the App Secret belonging to the new App ID.")
        changed = changed_app or (bool(api_secret) and credential.api_secret != api_secret)
        if changed:
            if credential.client_id:
                BrokerService.require_idle_connection(credential)
            credential.sessions.filter(is_valid=True).update(is_valid=False)
            credential.client_id = client_id
            credential.api_secret = api_secret
            credential.is_active = credential.is_verified = False
            credential.last_verified_at = None
            credential._audit_sensitive_fields = ("client_id", "api_secret")
            credential.save(update_fields=["client_id", "api_secret", "is_active", "is_verified", "last_verified_at", "updated_at"])
        if not credential.api_secret:
            raise ValueError("Enter the App Secret for your individual broker app.")
        return credential

    @staticmethod
    def require_idle_connection(credential):
        """Keep broker access until owned exposure and pending reports are settled."""
        from common.enums import ExecutionMode, ExecutionSessionStatus
        from execution.models import Command
        from execution.order_reports import TERMINAL
        if (credential.live_sessions.filter(status__in=[ExecutionSessionStatus.RUNNING, ExecutionSessionStatus.STOPPING]).exists()
                or credential.live_positions.filter(quantity__gt=0).exists()
                or credential.live_orders.exclude(status__in=TERMINAL).exists()
                or Command.objects.filter(mode=ExecutionMode.LIVE, account_id=credential.pk, applied_at__isnull=True).exists()):
            raise ValueError("Stop live sessions, close positions and reconcile pending orders before disconnecting or changing app credentials.")

    @staticmethod
    @transaction.atomic
    def disconnect_credential(credential):
        credential = BrokerCredential.objects.select_for_update().get(pk=credential.pk)
        BrokerService.require_idle_connection(credential)
        credential.sessions.filter(is_valid=True).update(is_valid=False)
        credential.is_active = False
        credential.is_verified = False
        credential.last_verified_at = None
        credential.save(update_fields=["is_active", "is_verified", "last_verified_at", "updated_at"])

        NotificationService.notify(
            user=credential.user,
            message=f"Broker account '{credential.label or credential.client_id}' disconnected.",
            type=NotificationType.WARNING,
            title=f"Broker disconnected: {credential.broker_name}",
            data={"broker_credential_id": str(credential.id), "broker_name": credential.broker_name, "module": "broker"},
            dedupe_key=f"broker-disconnected:{credential.id}:{credential.updated_at.isoformat()}"
        )
        return credential

    @staticmethod
    def ensure_session(credential):
        return BrokerService.get_adapter(credential).get_session()

    @staticmethod
    def create_order_stream(credential):
        return BrokerService.get_adapter(credential).create_order_stream()


    @staticmethod
    def generate_auth_url(credential, state: str):
        return BrokerService.get_adapter(credential).generate_auth_url(state)

    @staticmethod
    def exchange_auth_callback(credential, params):
        """Perform vendor HTTP token exchange & profile check outside DB row locks, then activate atomically."""
        adapter = BrokerService.get_adapter(credential)
        session = adapter.exchange_auth_callback(params)
        if session.pk is not None or session.credential_id != credential.pk:
            raise ValueError("Broker sign-in did not return a new session for this connection.")
        profile = adapter.get_profile(session=session)
        reference = profile.get("account_reference")
        if not reference:
            raise ValueError("The broker did not confirm an account identity.")
        with transaction.atomic():
            current = BrokerCredential.objects.select_for_update(of=("self",)).get(
                pk=credential.pk, user_id=credential.user_id, user__is_active=True,
            )
            if current.updated_at != credential.updated_at:
                raise ValueError("The connection changed during sign-in. Start Connect again.")
            previous = current.permissions.get("account_reference")
            if previous and previous != reference:
                raise ValueError(f"Sign in with the {current.broker_name} account already linked to this connection.")
            now = timezone.now()
            if not session.access_token or session.token_expiry <= now:
                raise ValueError("The broker session is already expired. Start Connect again.")
            # Rotate only this connection. Other accounts may still have unresolved orders.
            current.sessions.filter(is_valid=True).update(is_valid=False)
            session.is_valid = True
            session.save(force_insert=True)
            current.is_verified = current.is_active = True
            current.last_verified_at = now
            current.label = profile["name"]
            current.permissions = {
                "account_name": current.label, "account_reference": reference,
                "email": profile.get("email", ""), "mobile": profile.get("mobile", ""),
            }
            current.save(update_fields=["is_verified", "is_active", "last_verified_at", "label", "permissions", "updated_at"])
            cache_key = BROKER_SESSION_EXPIRED_CACHE_KEY.format(credential_id=current.pk)
            transaction.on_commit(lambda: cache.delete(cache_key), robust=True)
            transaction.on_commit(lambda: NotificationService.notify(
                user=current.user,
                type=NotificationType.INFO,
                title=f"Broker connected: {current.broker_name}",
                message=f"{current.label or current.client_id} authenticated successfully and is ready for live trading.",
                data={"broker_credential_id": str(current.id), "broker_name": current.broker_name, "module": "broker"},
                dedupe_key=f"broker-connected:{current.id}:{session.pk}",
            ), robust=True)
        return session
