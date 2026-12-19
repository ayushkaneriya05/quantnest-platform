import logging
from typing import Any, cast

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from common.enums import NotificationType
from common.list_filters import day_bounds

from .models import Notification, NotificationPreference

logger = logging.getLogger(__name__)


class NotificationService:
    @staticmethod
    def ensure_preferences(user):
        existing = list(NotificationPreference.objects.filter(user=user).order_by("type"))
        existing_types = {pref.type for pref in existing}
        missing = [
            NotificationPreference(
                user=user,
                type=notification_type,
                in_app_enabled=True,
                email_enabled=(notification_type == NotificationType.CRITICAL),
            )
            for notification_type, _label in NotificationType.choices
            if notification_type not in existing_types
        ]
        if missing:
            NotificationPreference.objects.bulk_create(missing, ignore_conflicts=True)
            existing = list(NotificationPreference.objects.filter(user=user).order_by("type"))
        return existing

    @staticmethod
    def _dispatch_email(user_id: int, alert_type: str, title: str, message: str, data: dict) -> None:
        from .tasks import send_alert_email_task

        def _enqueue():
            try:
                cast(Any, send_alert_email_task).delay(user_id, alert_type, title, message, data)
            except Exception:
                logger.warning("Could not enqueue alert email user=%s title=%s", user_id, title)

        transaction.on_commit(_enqueue)

    @staticmethod
    def notify(user=None, title="", message="", type=NotificationType.INFO, user_id=None, data=None, dedupe_key=None):
        if type not in NotificationType.values:
            raise ValueError(f"Unsupported notification type: {type}")
        if user is None and user_id is None:
            raise ValueError("A user or user_id is required to create a notification")
        resolved_user_id = user_id if user_id is not None else user.pk if user is not None else None
        if resolved_user_id is None:
            raise ValueError("A persisted user or user_id is required to create a notification")
        preference = (
            NotificationPreference.objects.filter(user_id=resolved_user_id, type=type)
            .only("in_app_enabled", "email_enabled")
            .first()
        )
        in_app_enabled = preference.in_app_enabled if preference is not None else True
        email_enabled = preference.email_enabled if preference is not None else (type == NotificationType.CRITICAL)
        if not in_app_enabled and not email_enabled:
            return None

        payload = data or {}
        if not in_app_enabled:
            if email_enabled:
                NotificationService._dispatch_email(resolved_user_id, str(type), title, message, payload)
            return None

        defaults = {
            "title": title,
            "message": message,
            "data": payload,
        }
        if dedupe_key:
            notification, created = Notification.objects.get_or_create(
                dedupe_key=dedupe_key,
                defaults={"user_id": resolved_user_id, "type": type, **defaults},
            )
            if not created:
                return None
        else:
            notification = Notification.objects.create(
                user_id=resolved_user_id,
                type=type,
                **defaults,
            )

        if email_enabled:
            NotificationService._dispatch_email(resolved_user_id, str(type), title, message, payload)
        return notification

    @staticmethod
    def mark_read(notification):
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = timezone.now()
            notification.save(update_fields=["is_read", "read_at", "updated_at"])
        return notification

    @staticmethod
    def mark_all_read(user):
        now = timezone.now()
        return Notification.objects.filter(user=user, is_read=False).update(
            is_read=True, read_at=now, updated_at=now
        )

    @staticmethod
    def summary(user):
        today_start, today_end = day_bounds(timezone.localdate())
        aggregates = {
            "total": Count("id"),
            "unread": Count("id", filter=Q(is_read=False)),
            "today": Count("id", filter=Q(created_at__gte=today_start, created_at__lt=today_end)),
        }
        for notification_type, _label in NotificationType.choices:
            aggregates[f"type_{notification_type}"] = Count(
                "id", filter=Q(is_read=False, type=notification_type)
            )
        result = Notification.objects.filter(user=user).aggregate(**aggregates)
        counts = {
            notification_type: result.get(f"type_{notification_type}") or 0
            for notification_type, _label in NotificationType.choices
        }
        return {
            "total": result["total"] or 0,
            "unread": result["unread"] or 0,
            "by_type": counts,
            "today": result["today"] or 0,
        }
