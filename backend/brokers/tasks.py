"""Scheduled broker maintenance and pre-market authentication reminders."""
import logging

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(name="brokers.remind_expired_sessions")
def remind_expired_broker_sessions():
    """Alert live traders before market open when their broker OAuth session has expired."""
    from common.enums import NotificationType
    from live_trading.models import TradingSession
    from notifications.services import NotificationService

    from brokers.models import BrokerCredential

    now = timezone.now()
    today_iso = timezone.localdate().isoformat()
    active_cred_ids = (
        TradingSession.objects.filter(status__in=["RUNNING", "PAUSED", "ERROR"])
        .values_list("broker_credential_id", flat=True)
        .distinct()
    )
    reminded = 0
    credentials = (
        BrokerCredential.objects.filter(pk__in=active_cred_ids, is_active=True)
        .select_related("user")
        .prefetch_related("sessions")
    )
    for cred in credentials:
        has_valid = cred.sessions.filter(is_valid=True, token_expiry__gt=now).exists()
        if has_valid:
            continue
        NotificationService.notify(
            user=cred.user,
            type=NotificationType.CRITICAL,
            title="Broker session expired — reconnect before market open",
            message=(
                f"Your {cred.label or cred.broker_name} session has expired and active live strategies "
                "cannot place orders until you reconnect."
            ),
            data={
                "module": "broker",
                "broker_credential_id": str(cred.pk),
                "broker_name": cred.broker_name,
            },
            dedupe_key=f"broker-morning-reauth:{cred.pk}:{today_iso}",
        )
        reminded += 1
    return {"reminded": reminded}
