"""Order-only broker synchronization; owned fills drive the local trading ledger."""
import logging
import re

from django.db import transaction
from django.utils import timezone

from live_trading.models import LiveOrder

logger = logging.getLogger(__name__)


def find_owned_order(credential, data):
    queryset = LiveOrder.objects.select_for_update(of=("self",)).filter(
        broker_credential=credential, user_id=credential.user_id
    ).select_related("instrument", "session__allocation")
    broker_id = str(data.get("broker_order_id") or "").strip()
    tag = str(data.get("order_tag") or "").strip()
    match = re.fullmatch(r"QN([1-9][0-9]{0,18})", tag)
    order = queryset.filter(broker_order_id=broker_id).first() if broker_id else None
    if match:
        # The broker ID and our client tag must never identify different orders.
        if order is not None and str(order.pk) != match[1]:
            return None
        if order is None:
            order = queryset.filter(pk=int(match[1])).first()
            if order and order.broker_order_id and order.broker_order_id != broker_id:
                return None
    if not order or not order.session_id or not order.allocation_id:
        return None
    if "instrument_match" in data:
        from brokers.services import BrokerService
        known_order = bool(broker_id and order.broker_order_id == broker_id)
        if not BrokerService.get_adapter(credential).matches_order_instrument(order.instrument, data, known_order=known_order):
            return None
    elif data.get("symbol") and data["symbol"] != order.instrument.sym_ticker:
        return None
    if data.get("side") and data["side"] != order.side:
        return None
    if data.get("product_type") and data["product_type"] != order.product_type:
        return None
    if data.get("quantity") is not None and int(data["quantity"]) != (order.broker_quantity or order.quantity):
        return None
    return order


@transaction.atomic
def apply_order_observation(credential, data):
    from common.enums import ExecutionCommandType, ExecutionMode, OrderStatus
    from execution.repository import enqueue

    order = find_owned_order(credential, data)
    if order is None:
        return None
    terminal_statuses = {OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.EXPIRED}
    incoming_qty = int(data["filled_quantity"])
    if order.broker_quantity is not None:
        incoming_qty, remainder = divmod(incoming_qty * order.quantity, order.broker_quantity)
        if remainder:
            raise ValueError("Broker fill quantity cannot be converted to whole local order units.")
    if (
        order.status in terminal_statuses
        and order.status == data["status"]
        and order.filled_quantity == incoming_qty
        and (not data.get("broker_order_id") or order.broker_order_id == str(data["broker_order_id"]))
    ):
        return order
    enqueue(ExecutionMode.LIVE, credential.pk, ExecutionCommandType.BROKER, {
        "identity": str(order.request_id), "broker_id": str(data.get("broker_order_id") or "").strip(),
        "status": data["status"], "quantity": incoming_qty,
        "average": str(data["avg_fill_price"]),
        "at": data.get("broker_updated_at") or timezone.now().isoformat(),
        "updated_at": data.get("broker_updated_at"), "ordered_at": data.get("broker_ordered_at"),
        "exchange_order_id": data.get("exchange_order_id") or "",
        "error": data.get("rejection_reason") or "",
    })
    return order


MISSING_UNKNOWN_GRACE_SECONDS = 60


def reconcile_orders(credential):
    """Apply cumulative broker reports. Missing rows are never proof of rejection."""
    from datetime import timedelta
    from django.db.models import F
    from brokers.services import BrokerService
    from common.enums import OrderStatus

    rows = sorted(BrokerService.get_orderbook(credential),
                  key=lambda row: (row.get("broker_ordered_at") or "", row["broker_order_id"]))
    result = {"total_orders": len(rows), "matched": 0, "ignored": 0, "mismatched": 0, "resolved_unknown": 0, "errors": []}
    matched_order_ids: set[int] = set()
    now = timezone.now()
    for row in rows:
        try:
            order = apply_order_observation(credential, row)
            if order is None:
                result["ignored"] += 1
            else:
                result["matched"] += 1
                if (order.pk not in matched_order_ids and order.status == OrderStatus.UNKNOWN
                        and row["status"] != OrderStatus.UNKNOWN):
                    result["resolved_unknown"] += 1
                matched_order_ids.add(order.pk)
                LiveOrder.objects.filter(pk=order.pk).update(
                    reconciliation_status="MATCHED",
                    last_reconciliation=now,
                )
        except Exception as exc:
            logger.exception("Order reconciliation failed credential=%s", credential.pk)
            result["errors"].append(type(exc).__name__)

    # A delayed, truncated or next-day order book cannot prove a submission failed.
    # Preserve the reservation and identity so a late fill can still be reconciled.
    result["mismatched"] = LiveOrder.objects.filter(
        broker_credential=credential,
        status=OrderStatus.UNKNOWN,
        created_at__lte=now - timedelta(seconds=MISSING_UNKNOWN_GRACE_SECONDS),
    ).exclude(pk__in=matched_order_ids).update(
        reconciliation_attempts=F("reconciliation_attempts") + 1,
        reconciliation_status="MISMATCH",
        last_reconciliation=now,
    )
    if result["mismatched"]:
        logger.warning("Broker confirmation pending for %d orders credential=%s", result["mismatched"], credential.pk)
    return result
