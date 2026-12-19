from datetime import timedelta

from celery import shared_task
from django.core.management import call_command
from django.utils import timezone


@shared_task(name="common.sync_market_holidays")
def sync_market_holidays():
    """Daily sync of exchange holiday calendars."""
    call_command("sync_market_holidays")


@shared_task(name="common.prune_execution_commands", soft_time_limit=120, time_limit=150)
def prune_execution_commands():
    """Bound command history; never remove pending work, financial checkpoints, or protected settlements."""
    from execution.models import Command
    cutoff = timezone.now() - timedelta(days=7)
    ids = list(
        Command.objects.filter(applied_at__lt=cutoff, settlementposting__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)[:10000]
    )
    deleted, _ = Command.objects.filter(pk__in=ids).delete()
    return {"completed_commands_removed": deleted}


@shared_task(name="common.prune_broker_telemetry", soft_time_limit=120, time_limit=150)
def prune_broker_telemetry():
    """Prune aged BrokerAPILog (>30d) and BrokerFundsSnapshot (>90d) rows in bounded batches."""
    from brokers.models import BrokerAPILog, BrokerFundsSnapshot

    now = timezone.now()
    api_ids = list(
        BrokerAPILog.objects.filter(created_at__lt=now - timedelta(days=30))
        .order_by("pk")
        .values_list("pk", flat=True)[:20000]
    )
    api_deleted, _ = BrokerAPILog.objects.filter(pk__in=api_ids).delete()

    funds_ids = list(
        BrokerFundsSnapshot.objects.filter(snapshot_time__lt=now - timedelta(days=90))
        .order_by("pk")
        .values_list("pk", flat=True)[:20000]
    )
    funds_deleted, _ = BrokerFundsSnapshot.objects.filter(pk__in=funds_ids).delete()
    return {"broker_api_logs_removed": api_deleted, "broker_funds_snapshots_removed": funds_deleted}
