from copy import copy
from decimal import Decimal

from common.channels import publish_channel_message
from common.enums import ExecutionSessionStatus, NotificationType, OrderStatus
from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .models import Notification
from .serializers import NotificationSerializer
from .services import NotificationService


def broadcast_notification(notification):
    publish_channel_message(f"user_notifications_{notification.user_id}", {
        "type": "send_notification", "notification": NotificationSerializer(notification).data})


@receiver(post_save, sender=Notification)
def broadcast_after_commit(sender, instance, created, **kwargs):
    if created:
        transaction.on_commit(lambda: broadcast_notification(instance), robust=True)


ORDER_NOTICES = {
    OrderStatus.PLACED: ("submitted", NotificationType.INFO),
    OrderStatus.PARTIAL_FILL: ("partially filled", NotificationType.INFO),
    OrderStatus.FILLED: ("filled", NotificationType.INFO),
    OrderStatus.REJECTED: ("rejected", NotificationType.WARNING),
    OrderStatus.CANCELLED: ("cancelled", NotificationType.INFO),
    OrderStatus.EXPIRED: ("expired", NotificationType.WARNING),
}


@receiver(pre_save, sender="live_trading.LiveOrder")
@receiver(pre_save, sender="paper_trading.PaperOrder")
def capture_order_status(sender, instance, update_fields, **kwargs):
    if update_fields is not None and not {"status", "filled_quantity"}.intersection(update_fields):
        instance._notification_previous_status = (instance.status, instance.filled_quantity)
    elif instance.pk and instance.status in ORDER_NOTICES:
        instance._notification_previous_status = sender.objects.filter(pk=instance.pk).values_list(
            "status", "filled_quantity"
        ).first()
    else:
        instance._notification_previous_status = None


def _order_status_notification(instance, *, user_id, module, account_name=None, broker_name=None):
    status = instance.status
    status_title, notification_type = ORDER_NOTICES[status]
    symbol = instance.instrument.symbol
    side = instance.side
    quantity = instance.quantity
    filled = instance.filled_quantity
    price = instance.avg_fill_price
    title = f"{module.title()} order {status_title}: {side} {symbol}"
    details = [f"Order {instance.pk}", f"filled {filled}/{quantity}"]
    if price is not None:
        details.append(f"average fill {price}")
    if account_name:
        details.append(f"account {account_name}")
    if broker_name:
        details.append(f"broker {broker_name}")
    strategy_id = getattr(instance, "strategy_id", None)
    strategy = instance.strategy if strategy_id else None
    if strategy:
        details.append(f"strategy {strategy.name}")
    reason = getattr(instance, "rejection_reason", "") or getattr(instance, "reason", "")
    if status in {OrderStatus.REJECTED, OrderStatus.EXPIRED} and reason:
        details.append(f"reason: {reason}")

    allocation_id = getattr(instance, "allocation_id", None)
    broker_credential_id = getattr(instance, "broker_credential_id", None)
    data = {
        "module": module,
        "order_id": str(instance.pk),
        "status": status,
        "symbol": symbol,
        "side": side,
        "quantity": quantity,
        "filled_quantity": filled,
        "average_fill_price": str(price) if price is not None else None,
        "strategy_id": str(strategy_id) if strategy_id else None,
        "strategy_name": strategy.name if strategy else None,
        "allocation_id": str(allocation_id) if allocation_id else None,
        "broker_credential_id": str(broker_credential_id) if broker_credential_id else None,
        "account_id": str(instance.account_id) if module == "paper" else None,
        "session_id": str(instance.session_id) if getattr(instance, "session_id", None) else None,
    }
    NotificationService.notify(
        user_id=user_id,
        type=notification_type,
        title=title,
        message=" · ".join(details),
        data=data,
        dedupe_key=f"order:{module}:{instance.pk}:{status}:{filled}",
    )


@receiver(post_save, sender="live_trading.LiveOrder")
@receiver(post_save, sender="paper_trading.PaperOrder")
def notify_order_status(sender, instance, created, **kwargs):
    previous = getattr(instance, "_notification_previous_status", None)
    if instance.status not in ORDER_NOTICES or (not created and previous == (instance.status, instance.filled_quantity)):
        return

    # Multiple saves can reuse this model instance before the transaction commits.
    instance = copy(instance)

    def dispatch():
        if sender._meta.app_label == "paper_trading":
            account = instance.account
            _order_status_notification(instance, user_id=account.user_id, module="paper", account_name=account.name)
        else:
            credential = instance.broker_credential
            _order_status_notification(
                instance, user_id=instance.user_id, module="live",
                account_name=getattr(credential, "label", None), broker_name=getattr(credential, "broker_name", None),
            )

    transaction.on_commit(dispatch, robust=True)


@receiver(pre_save, sender="live_trading.TradingSession")
@receiver(pre_save, sender="paper_trading.PaperTradingSession")
@receiver(pre_save, sender="strategies.Strategy")
def capture_status(sender, instance, update_fields, **kwargs):
    if update_fields is not None and "status" not in update_fields:
        instance._notification_previous_status = instance.status
    elif instance.pk:
        instance._notification_previous_status = sender.objects.filter(pk=instance.pk).values_list("status", flat=True).first()
    else:
        instance._notification_previous_status = None


@receiver(post_save, sender="live_trading.TradingSession")
@receiver(post_save, sender="paper_trading.PaperTradingSession")
def notify_session_error(sender, instance, created, **kwargs):
    previous = getattr(instance, "_notification_previous_status", None)
    if instance.status != ExecutionSessionStatus.ERROR or (not created and previous == instance.status):
        return
    module = "live" if sender._meta.app_label == "live_trading" else "paper"
    NotificationService.notify(
        user=instance.user,
        type=NotificationType.CRITICAL,
        title=f"{module.title()} strategy error: {instance.strategy.name}",
        message=instance.error_message or f"The {module} session entered an error state.",
        data={"session_id": str(instance.pk), "strategy_id": str(instance.strategy_id),
              "strategy_name": instance.strategy.name, "module": module},
        dedupe_key=f"{module}-session-error:{instance.pk}:{instance.updated_at.isoformat()}",
    )


@receiver(post_save, sender="paper_trading.PaperAccount")
def notify_paper_low_margin(sender, instance, created, **kwargs):
    if instance.initial_balance <= 0:
        return

    def _check_and_notify():
        available = instance.margin_available
        if available >= instance.initial_balance * Decimal("0.10"):
            return
        NotificationService.notify(
            user_id=instance.user_id,
            type=NotificationType.CRITICAL,
            title=f"Low available margin: {instance.name}",
            message=f"Paper account margin is below 10% of its initial balance ({available} remaining).",
            data={"account_id": str(instance.pk), "module": "paper"},
            dedupe_key=f"paper-account-low-margin:{instance.pk}:{instance.updated_at.date().isoformat()}",
        )

    transaction.on_commit(_check_and_notify, robust=True)


@receiver(post_save, sender="strategies.Strategy")
def notify_strategy_status(sender, instance, created, **kwargs):
    previous = getattr(instance, "_notification_previous_status", None)
    if created or previous == instance.status or instance.status not in {"ACTIVE", "PAUSED", "ARCHIVED", "DRAFT"}:
        return
    status_label = {
        "ACTIVE": "activated",
        "PAUSED": "paused",
        "ARCHIVED": "archived",
        "DRAFT": "restored to draft",
    }[instance.status]
    type = NotificationType.WARNING if instance.status == "PAUSED" else NotificationType.INFO
    NotificationService.notify(
        user=instance.user,
        type=type,
        title=f"Strategy {status_label}: {instance.name}",
        message=f"Strategy '{instance.name}' is now {instance.status.lower()}.",
        data={"module": "strategy", "strategy_id": str(instance.pk), "strategy_name": instance.name, "status": instance.status},
        dedupe_key=f"strategy-status:{instance.pk}:{instance.status}:{instance.updated_at.isoformat()}",
    )
