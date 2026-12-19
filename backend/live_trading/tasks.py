import logging
from hashlib import sha256

from celery import shared_task

from brokers.models import BrokerCredential
from execution.order_reports import ACTIVE
from .models import TradingSession

logger = logging.getLogger(__name__)


def _check_broker_position_drift(credential):
    """Detect and persist out-of-band manual/RMS position drift between QuantNest and broker."""
    from collections import defaultdict
    from django.utils import timezone
    from brokers.services import BrokerService
    from common.enums import NotificationType, Side
    from notifications.services import NotificationService
    from .models import LivePosition, LivePositionDrift

    adapter = BrokerService.get_adapter(credential)
    if not adapter.capabilities.supports_positions_sync:
        return None
    broker_positions = adapter.get_positions()
    broker_net: dict[tuple[str, str], int] = defaultdict(int)
    for bp in broker_positions:
        broker_net[bp.symbol, bp.product_type] += int(bp.net_quantity)

    local_net: dict[tuple[str, str], int] = defaultdict(int)
    open_local = LivePosition.objects.filter(broker_credential=credential, quantity__gt=0).select_related("instrument")
    for lp in open_local:
        signed_qty = int(lp.quantity) if lp.side == Side.BUY else -int(lp.quantity)
        local_net[lp.instrument.sym_ticker, lp.product_type] += signed_qty

    all_keys = sorted(set(local_net.keys()) | {k for k, qty in broker_net.items() if qty != 0})
    drift_items: list[dict] = []
    mismatches: list[str] = []
    for sym, product in all_keys:
        local_qty = local_net.get((sym, product), 0)
        broker_qty = broker_net.get((sym, product), 0)
        if local_qty != broker_qty:
            drift_items.append({
                "symbol": sym,
                "product_type": product,
                "local_qty": local_qty,
                "broker_qty": broker_qty,
                "delta": broker_qty - local_qty,
            })
            mismatches.append(f"{sym} {product} (QuantNest={local_qty}, Broker={broker_qty})")

    now = timezone.now()
    existing = LivePositionDrift.objects.filter(broker_credential=credential).first()
    acknowledged_at = existing.acknowledged_at if (existing and existing.items == drift_items) else None
    drift_record, _ = LivePositionDrift.objects.update_or_create(
        broker_credential=credential,
        defaults={
            "has_drift": bool(drift_items),
            "items": drift_items,
            "checked_at": now,
            "acknowledged_at": acknowledged_at if drift_items else None,
        },
    )

    if mismatches:
        summary = ", ".join(mismatches[:5])
        logger.warning("Live position drift detected credential=%s: %s", credential.pk, summary)
        NotificationService.notify(
            user=credential.user,
            type=NotificationType.CRITICAL,
            title="Broker position drift detected",
            message=f"Live positions on {credential.label or credential.broker_name} differ from broker net positions: {summary}. Review before next exit.",
            data={"broker_credential_id": str(credential.pk), "mismatches": mismatches[:10], "module": "live"},
            dedupe_key=f"live-position-drift:{credential.pk}:{sha256(summary.encode()).hexdigest()}",
        )
    return drift_record


@shared_task(name="live_trading.reconcile_all_active_accounts")
def reconcile_all_active_accounts(credential_id=None):
    """
    Reconcile owned orders, check broker position drift, and refresh broker funds for active live sessions.

    When ``credential_id`` is provided, reconcile only sessions using that
    broker credential. The periodic Celery Beat invocation omits it and keeps
    reconciling all active accounts.
    """
    from live_trading.order_processor import reconcile_orders
    from django.db.models import Q

    active_sessions = TradingSession.objects.filter(
        Q(status__in=["RUNNING", "PAUSED", "STOPPING", "ERROR"])
        | Q(orders__status__in=ACTIVE)
        | Q(allocation__positions__quantity__gt=0)
    ).distinct()

    if credential_id is not None:
        active_sessions = active_sessions.filter(broker_credential_id=credential_id)
    from live_trading.services import LiveExecutionService

    credentials = BrokerCredential.objects.filter(is_active=True, pk__in=active_sessions.values("broker_credential_id"))
    for credential in credentials:
        try:
            reconcile_orders(credential)
        except Exception:
            logger.exception("Account reconciliation failed credential=%s", credential.pk)

        try:
            _check_broker_position_drift(credential)
        except Exception:
            logger.debug("Broker position drift check skipped/failed credential=%s", credential.pk)

        # Refresh after reconciliation using this account's latest durable fills.
        try:
            LiveExecutionService.sync_funds(credential)
            LiveExecutionService._refresh_broker_allocation_health(credential)
        except Exception:
            logger.exception("Funds/allocation refresh failed for credential %s", credential.id)
