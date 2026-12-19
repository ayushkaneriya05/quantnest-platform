"""Asynchronous external email delivery for user trading alerts."""
import logging

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMessage

logger = logging.getLogger(__name__)


@shared_task(
    name="notifications.send_alert_email",
    autoretry_for=(Exception,),
    retry_backoff=15,
    retry_backoff_max=300,
    max_retries=3,
    soft_time_limit=30,
    time_limit=45,
)
def send_alert_email_task(user_id: int, alert_type: str, title: str, message: str, data: dict | None = None):
    email = get_user_model().objects.filter(pk=user_id, is_active=True).values_list("email", flat=True).first()
    if not email:
        return False

    payload = data or {}
    context_lines: list[str] = []
    for label, key in (
        ("Module", "module"),
        ("Strategy", "strategy_name"),
        ("Broker", "broker_name"),
        ("Symbol", "symbol"),
    ):
        value = payload.get(key)
        if value:
            context_lines.append(f"{label}: {value}")

    origin = str(getattr(settings, "FRONTEND_URL", "") or "").rstrip("/")
    module_routes = {
        "live": "/live/portfolio",
        "paper": "/paper",
        "broker": "/brokers",
        "marketdata": "/live/strategies",
        "backtest": "/backtests",
        "strategy": "/strategies",
    }
    module = str(payload.get("module") or "")
    deep_link = f"{origin}{module_routes.get(module, '/notifications')}" if origin else ""

    lines = [
        f"QuantNest {alert_type} Alert",
        "",
        title,
        "",
        message,
    ]
    if context_lines:
        lines.extend(["", *context_lines])
    if deep_link:
        lines.extend(["", f"Open in QuantNest: {deep_link}"])
    lines.extend(["", "Manage alert email settings in Profile & Settings -> Notifications."])

    subject = " ".join(f"[QuantNest {alert_type}] {title}".splitlines())[:180]
    EmailMessage(subject, "\n".join(lines), settings.DEFAULT_FROM_EMAIL, [email]).send(fail_silently=False)
    return True
