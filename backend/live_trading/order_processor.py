"""Order-only broker synchronization; owned fills drive the local trading ledger."""
import logging
import re
from decimal import Decimal

from brokers.orders import convert_quantity
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from execution.order_reports import TERMINAL, OrderState, observe_order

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
    from common.enums import ExecutionCommandType, ExecutionMode
    from execution.repository import enqueue

    order = find_owned_order(credential, data)
    if order is None:
        return None
    incoming_qty = int(data["filled_quantity"])
    if order.broker_quantity is not None:
        incoming_qty = convert_quantity(incoming_qty, order.broker_quantity, order.quantity)
    if not 0 <= incoming_qty <= order.quantity:
        raise ValueError("Broker fill quantity is outside the original order quantity.")
    if (
        order.status in TERMINAL
        and order.status == data["status"]
        and order.filled_quantity == incoming_qty
        and (not data.get("broker_order_id") or order.broker_order_id == str(data["broker_order_id"]))
    ):
        state = OrderState(order.quantity, order.filled_quantity, order.filled_value, order.status)
        evidence = observe_order(state, status=order.status, filled=incoming_qty, average=Decimal(str(data["avg_fill_price"])))
        updated_at = parse_datetime(data["broker_updated_at"]) if data.get("broker_updated_at") else None
        ordered_at = parse_datetime(data["broker_ordered_at"]) if data.get("broker_ordered_at") else None
        if (not evidence.error and (updated_at is None or order.broker_updated_at is not None and updated_at <= order.broker_updated_at)
                and (ordered_at is None or ordered_at == order.broker_ordered_at)
                and (not data.get("exchange_order_id") or data["exchange_order_id"] == order.exchange_order_id)
                and (data.get("rejection_reason") or "") == order.rejection_reason):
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

    from brokers.services import BrokerService
    from common.enums import OrderStatus
    from django.db.models import F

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
        except Exception as exc:
            logger.exception("Order reconciliation failed credential=%s", credential.pk)
            result["errors"].append(type(exc).__name__)

    if matched_order_ids:
        LiveOrder.objects.filter(pk__in=matched_order_ids).update(
            reconciliation_status="MATCHED", last_reconciliation=now,
        )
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
