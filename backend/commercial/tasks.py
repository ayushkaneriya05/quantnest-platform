import logging
import time
from datetime import timedelta

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from .models import PaymentAttempt, Subscription
from .provider import ProviderUnavailable

logger = logging.getLogger(__name__)


@shared_task(
    name="commercial.process_refund",
    autoretry_for=(ProviderUnavailable,),
    retry_backoff=10,
    retry_backoff_max=600,
    max_retries=5,
    soft_time_limit=60,
    time_limit=90,
)
def process_refund_task(refund_id):
    from .billing import process_approved_refund
    process_approved_refund(refund_id)


@shared_task(
    name="commercial.process_webhook",
    autoretry_for=(ProviderUnavailable,),
    retry_backoff=10,
    retry_backoff_max=300,
    max_retries=5,
    soft_time_limit=60,
    time_limit=90,
)
def process_webhook_task(payload):
    from .billing import process_payment_webhook
    from .usage import CommercialRestriction
    try:
        process_payment_webhook(payload)
    except CommercialRestriction as exc:
        detail_code = exc.detail.get("code") if isinstance(exc.detail, dict) else getattr(exc, "code", "")
        if detail_code == "billing_period_pending":
            raise ProviderUnavailable("Subscription invoice period not yet finalized; retrying.") from exc
        raise


@shared_task(name="commercial.reconcile", soft_time_limit=150, time_limit=180)
def reconcile_commercial_state_task():
    from .reconciliation import reconcile_checkout_attempt

    now = timezone.now()
    deadline = time.monotonic() + 120
    stale_creation = Q(status__in=["creating", "provider_unknown"], created_at__lt=now - timedelta(minutes=2))
    # Include active and recently-expired mandates so delayed Razorpay recurring debits reconcile cleanly.
    active_sub_ids = list(
        Subscription.objects.filter(
            Q(status="active") | Q(status="expired", paid_through__gte=now - timedelta(days=7)),
            cancel_at_end=False,
        )
        .exclude(provider_id__isnull=True)
        .exclude(provider_id="")
        .values_list("provider_id", flat=True)[:200]
    )
    active_sub_renewal = (
        Q(
            status="captured",
            kind="subscription",
            provider_subscription_id__in=active_sub_ids,
            updated_at__lt=now - timedelta(hours=1),
        )
        if active_sub_ids
        else Q(pk__isnull=True)
    )
    attempts = PaymentAttempt.objects.filter(
        Q(status="pending") | stale_creation | active_sub_renewal
    ).order_by("updated_at")[:20]
    for attempt in attempts:
        if time.monotonic() > deadline:
            break
        try:
            reconcile_checkout_attempt(attempt)
        except Exception:
            logger.exception("Failed reconciling commercial PaymentAttempt id=%s", attempt.pk)
            PaymentAttempt.objects.filter(pk=attempt.pk).update(updated_at=timezone.now())
            continue
    # Allow 24h renewal settlement grace on auto-renewing mandates before marking expired.
    return Subscription.objects.filter(
        Q(cancel_at_end=True, paid_through__lte=now)
        | Q(cancel_at_end=False, paid_through__lte=now - timedelta(hours=24)),
        status="active",
    ).update(status="expired")
